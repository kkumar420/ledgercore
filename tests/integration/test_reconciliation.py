from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.ledger.models import LedgerAccount, JournalEntry, JournalTransaction
from apps.ledger.reconciliation import reconcile_ledger
from apps.payments.models import Payment, IdempotencyRecord
from apps.wallets.models import Wallet
from apps.payments.services import process_deposit, reverse_payment
from apps.wallets.services import provision_wallet


@pytest.mark.django_db
def test_reconciliation_passes_for_empty_ledger():
    result = reconcile_ledger()

    assert result["ok"] is True
    assert result["issue_count"] == 0
    assert result["issues"] == []

    assert result["summary"]["posted_journals_checked"] == 0
    assert result["summary"]["draft_journals_found"] == 0
    assert result["summary"]["payments_checked"] == 0
    assert result["summary"]["idempotency_records_checked"] == 0


@pytest.mark.django_db
def test_reconciliation_detects_unbalanced_posted_journal():
    user = get_user_model().objects.create_user(
        email="reconciliation@example.com",
        password="test-password",
    )

    # Create the customer's liability ledger account.
    wallet_account = LedgerAccount.objects.create(
        account_code="TEST-WALLET-001",
        name="Test Wallet Account",
        account_type=LedgerAccount.AccountType.LIABILITY,
        currency="INR",
    )

    # Create a wallet associated with that ledger account.
    wallet = Wallet.objects.create(
        user=user,
        ledger_account=wallet_account,
    )

    # Create the clearing account.
    clearing_account = LedgerAccount.objects.create(
        account_code="TEST-CLR-001",
        name="Test Clearing Account",
        account_type=LedgerAccount.AccountType.ASSET,
        currency="INR",
    )

    # Create a valid deposit payment.
    payment = Payment.objects.create(
        reference="PAY-RECON-001",
        initiated_by=user,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=Decimal("100.00"),
        currency="INR",
        status=Payment.Status.COMPLETED,
    )

    # Create a posted original journal.
    journal = JournalTransaction.objects.create(
        payment=payment,
        reference="JRN-RECON-001",
        kind=JournalTransaction.Kind.ORIGINAL,
        status=JournalTransaction.Status.POSTED,
        posted_at=timezone.now(),
    )

    # Debit ₹100 from clearing.
    JournalEntry.objects.create(
        journal_transaction=journal,
        ledger_account=clearing_account,
        entry_type=JournalEntry.EntryType.DEBIT,
        amount=Decimal("100.00"),
    )

    # Credit only ₹99 to the customer's wallet.
    JournalEntry.objects.create(
        journal_transaction=journal,
        ledger_account=wallet_account,
        entry_type=JournalEntry.EntryType.CREDIT,
        amount=Decimal("99.00"),
    )

    result = reconcile_ledger()

    assert result["ok"] is False
    assert result["issue_count"] > 0
    assert result["issues"]
    assert result["summary"]["posted_journals_checked"] == 1


@pytest.mark.django_db
def test_reconciliation_passes_for_valid_deposit():
    User = get_user_model()

    admin = User.objects.create_user(
        email="reconciliation-admin@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    customer = User.objects.create_user(
        email="reconciliation-customer@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=customer)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency="INR",
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reconciliation-valid-001",
    )

    result = reconcile_ledger()

    assert result["ok"] is True
    assert result["issue_count"] == 0
    assert result["issues"] == []

    assert result["summary"]["posted_journals_checked"] == 1
    assert result["summary"]["payments_checked"] == 1
    assert result["summary"]["idempotency_records_checked"] == 1


@pytest.mark.django_db
def test_reconciliation_detects_posted_journal_for_failed_payment():
    admin = get_user_model().objects.create_user(
        email="reconciliation-failed-admin@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    customer = get_user_model().objects.create_user(
        email="reconciliation-failed-customer@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=customer)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency="INR",
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    # First create a completely valid deposit.
    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reconciliation-failed-001",
    )

    # Deliberately corrupt the payment status.
    Payment.objects.filter(pk=payment.pk).update(
        status=Payment.Status.FAILED
    )

    result = reconcile_ledger()

    assert result["ok"] is False
    assert result["issue_count"] > 0
    assert result["summary"]["posted_journals_checked"] == 1


@pytest.mark.django_db
def test_reconciliation_detects_draft_journal():
    user = get_user_model().objects.create_user(
        email="reconciliation-draft@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=user)

    payment = Payment.objects.create(
        reference="PAY-RECON-DRAFT-001",
        initiated_by=user,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=Decimal("100.00"),
        currency="INR",
        status=Payment.Status.PENDING,
    )

    JournalTransaction.objects.create(
        payment=payment,
        reference="JRN-RECON-DRAFT-001",
        kind=JournalTransaction.Kind.ORIGINAL,
        status=JournalTransaction.Status.DRAFT,
    )

    result = reconcile_ledger()

    assert result["ok"] is False
    assert result["issue_count"] > 0
    assert result["summary"]["draft_journals_found"] == 1


@pytest.mark.django_db
def test_reconciliation_passes_for_valid_reversal():
    admin = get_user_model().objects.create_user(
        email="reconciliation-reversal-admin@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    customer = get_user_model().objects.create_user(
        email="reconciliation-reversal-customer@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=customer)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency="INR",
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    # Create a valid deposit.
    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reconciliation-reversal-001",
    )

    # Reverse the deposit.
    reversed_payment = reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="Reconciliation reversal test",
    )

    assert reversed_payment.status == Payment.Status.REVERSED

    # Verify the ledger remains consistent.
    result = reconcile_ledger()

    assert result["ok"] is True
    assert result["issue_count"] == 0
    assert result["issues"] == []

    assert result["summary"]["posted_journals_checked"] == 2
    assert result["summary"]["payments_checked"] == 1


@pytest.mark.django_db
def test_reconciliation_detects_corrupted_reversal_journal():
    admin = get_user_model().objects.create_user(
        email="reconciliation-corrupt-admin@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    customer = get_user_model().objects.create_user(
        email="reconciliation-corrupt-customer@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=customer)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency="INR",
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reconciliation-corrupt-001",
    )

    reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="Testing corrupted reversal",
    )

    # Retrieve the reversal journal.
    reversal = JournalTransaction.objects.get(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    )

    # Deliberately corrupt one reversal entry.
    reversal_entry = reversal.entries.first()
    reversal_entry.amount = Decimal("501.00")
    reversal_entry.save(update_fields=["amount"])

    result = reconcile_ledger()

    assert result["ok"] is False
    assert result["issue_count"] > 0
    assert result["issues"]


@pytest.mark.django_db
def test_reconciliation_detects_idempotency_user_mismatch():
    admin = get_user_model().objects.create_user(
        email="reconciliation-idem-admin@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    customer = get_user_model().objects.create_user(
        email="reconciliation-idem-customer@example.com",
        password="TestPassword123!",
    )

    another_user = get_user_model().objects.create_user(
        email="reconciliation-idem-another@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=customer)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency="INR",
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    # Create a legitimate deposit and its idempotency record.
    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reconciliation-idem-001",
    )

    record = IdempotencyRecord.objects.get(
        initiated_by=admin,
        key="reconciliation-idem-001",
    )

    assert record.payment_id == payment.pk

    # Deliberately associate the record with another user.
    IdempotencyRecord.objects.filter(pk=record.pk).update(
        initiated_by=another_user,
    )

    result = reconcile_ledger()

    assert result["ok"] is False
    assert result["issue_count"] > 0
    assert result["issues"]