from decimal import Decimal
from unittest.mock import patch

import pytest

from apps.users.models import User
from apps.ledger.models import (
    JournalEntry,
    JournalTransaction,
    LedgerAccount,
)
from apps.wallets.models import Wallet
from apps.payments.models import Payment

from apps.ledger.services import post_journal_transaction


@pytest.fixture
def deposit_case(db):
    user = User.objects.create_user(
        email="alice@example.com",
        password="TestPassword123!",
    )

    clearing_account = LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        is_system=True,
    )

    customer_account = LedgerAccount.objects.create(
        account_code="WAL-ALICE",
        name="Alice's Wallet",
        account_type=LedgerAccount.AccountType.LIABILITY,
    )

    wallet = Wallet.objects.create(
        user=user,
        ledger_account=customer_account,
    )

    payment = Payment.objects.create(
        initiated_by=user,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=Decimal("1000.00"),
    )

    entries = [
        {
            "ledger_account_id": clearing_account.pk,
            "entry_type": JournalEntry.EntryType.DEBIT,
            "amount": Decimal("1000.00"),
        },
        {
            "ledger_account_id": customer_account.pk,
            "entry_type": JournalEntry.EntryType.CREDIT,
            "amount": Decimal("1000.00"),
        },
    ]

    return payment, entries


@pytest.mark.django_db
def test_successful_journal_posting(deposit_case):
    payment, entries = deposit_case

    journal = post_journal_transaction(
        payment_id=payment.pk,
        entries=entries,
    )

    payment.refresh_from_db()

    assert journal.status == JournalTransaction.Status.POSTED
    assert journal.entries.count() == 2

    assert payment.status == Payment.Status.COMPLETED
    assert payment.completed_at is not None

    debit_total = sum(
        entry.amount
        for entry in journal.entries.all()
        if entry.entry_type == JournalEntry.EntryType.DEBIT
    )

    credit_total = sum(
        entry.amount
        for entry in journal.entries.all()
        if entry.entry_type == JournalEntry.EntryType.CREDIT
    )

    assert debit_total == credit_total == Decimal("1000.00")


@pytest.mark.django_db
def test_unbalanced_journal_is_rejected(deposit_case):
    payment, entries = deposit_case

    entries[1]["amount"] = Decimal("900.00")

    with pytest.raises(ValueError, match="Unbalanced journal"):
        post_journal_transaction(
            payment_id=payment.pk,
            entries=entries,
        )

    payment.refresh_from_db()

    assert payment.status == Payment.Status.PENDING
    assert JournalTransaction.objects.count() == 0
    assert JournalEntry.objects.count() == 0


@pytest.mark.django_db
def test_journal_creation_rolls_back_on_failure(deposit_case):
    payment, entries = deposit_case

    with patch(
        "apps.ledger.services.JournalEntry.objects.bulk_create",
        side_effect=RuntimeError("Simulated database failure"),
    ):
        with pytest.raises(RuntimeError):
            post_journal_transaction(
                payment_id=payment.pk,
                entries=entries,
            )

    payment.refresh_from_db()

    assert payment.status == Payment.Status.PENDING
    assert JournalTransaction.objects.count() == 0
    assert JournalEntry.objects.count() == 0