from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from apps.ledger.models import (
    JournalEntry,
    JournalTransaction,
    LedgerAccount,
)
from apps.ledger.services import get_account_balance
from apps.payments.models import Payment
from apps.payments.services import (
    process_deposit,
    process_transfer,
    process_withdrawal,
    reverse_payment,
)
from apps.wallets.services import get_wallet_balance, provision_wallet


@pytest.fixture
def reversal_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-reversal@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-reversal@example.com",
        password="test-password",
    )

    bob = User.objects.create_user(
        email="bob-reversal@example.com",
        password="test-password",
    )

    charlie = User.objects.create_user(
        email="charlie-reversal@example.com",
        password="test-password",
    )

    alice_wallet = provision_wallet(user=alice)
    bob_wallet = provision_wallet(user=bob)
    charlie_wallet = provision_wallet(user=charlie)

    clearing_account = LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency=LedgerAccount.Currency.INR,
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "charlie": charlie,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
        "charlie_wallet": charlie_wallet,
        "clearing_account": clearing_account,
    }


# ---------------------------------------------------------------------
# Transfer reversal
# ---------------------------------------------------------------------


def test_successful_transfer_reversal(reversal_environment):
    admin = reversal_environment["admin"]
    alice = reversal_environment["alice"]
    alice_wallet = reversal_environment["alice_wallet"]
    bob_wallet = reversal_environment["bob_wallet"]

    # Fund Alice.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="reversal-transfer-funding-001",
    )

    # Alice transfers ₹300 to Bob.
    payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="reversal-transfer-001",
    )

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("700.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("300.00")

    # Capture the original journal and its entries.
    original_journal = JournalTransaction.objects.get(
        payment=payment,
        kind=JournalTransaction.Kind.ORIGINAL,
    )

    original_entries_before = list(
        original_journal.entries.order_by(
            "ledger_account_id", "entry_type", "amount"
        ).values_list(
            "ledger_account_id", "entry_type", "amount"
        )
    )

    # Reverse the transfer.
    reversed_payment = reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="Transfer made in error.",
    )

    assert reversed_payment.status == Payment.Status.REVERSED
    assert reversed_payment.reversed_by_id == admin.pk
    assert reversed_payment.reversal_reason == "Transfer made in error."
    assert reversed_payment.reversed_at is not None

    # The financial effect of the transfer should be undone.
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("1000.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("0.00")

    # The original journal must remain unchanged and posted.
    original_journal.refresh_from_db()

    original_entries_after = list(
        original_journal.entries.order_by(
            "ledger_account_id", "entry_type", "amount"
        ).values_list(
            "ledger_account_id", "entry_type", "amount"
        )
    )

    assert original_journal.status == JournalTransaction.Status.POSTED
    assert original_entries_after == original_entries_before

    # A separate reversal journal must exist.
    reversal_journal = JournalTransaction.objects.get(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    )

    assert reversal_journal.status == JournalTransaction.Status.POSTED
    assert reversal_journal.reverses_id == original_journal.pk

    # Every reversal entry must have the opposite debit/credit type.
    opposite_type = {
        JournalEntry.EntryType.DEBIT: JournalEntry.EntryType.CREDIT,
        JournalEntry.EntryType.CREDIT: JournalEntry.EntryType.DEBIT,
    }

    expected_entries = sorted(
        (
            account_id,
            opposite_type[entry_type],
            amount,
        )
        for account_id, entry_type, amount in original_entries_before
    )

    actual_entries = sorted(
        (
            entry.ledger_account_id,
            entry.entry_type,
            entry.amount,
        )
        for entry in reversal_journal.entries.all()
    )

    assert actual_entries == expected_entries


# ---------------------------------------------------------------------
# Deposit reversal
# ---------------------------------------------------------------------


def test_successful_deposit_reversal(reversal_environment):
    admin = reversal_environment["admin"]
    wallet = reversal_environment["alice_wallet"]
    clearing_account = reversal_environment["clearing_account"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-deposit-001",
    )

    assert get_wallet_balance(wallet=wallet) == Decimal("500.00")
    assert get_account_balance(account=clearing_account) == Decimal("500.00")

    reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="Incorrect deposit.",
    )

    payment.refresh_from_db()

    assert payment.status == Payment.Status.REVERSED
    assert get_wallet_balance(wallet=wallet) == Decimal("0.00")
    assert get_account_balance(account=clearing_account) == Decimal("0.00")


# ---------------------------------------------------------------------
# Withdrawal reversal
# ---------------------------------------------------------------------


def test_successful_withdrawal_reversal(reversal_environment):
    admin = reversal_environment["admin"]
    alice = reversal_environment["alice"]
    wallet = reversal_environment["alice_wallet"]
    clearing_account = reversal_environment["clearing_account"]

    # Fund Alice's wallet.
    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("1000.00"),
        idempotency_key="reversal-withdrawal-funding-001",
    )

    # Alice withdraws ₹300.
    payment = process_withdrawal(
        initiated_by=alice,
        source_wallet=wallet,
        amount=Decimal("300.00"),
        idempotency_key="reversal-withdrawal-001",
    )

    assert get_wallet_balance(wallet=wallet) == Decimal("700.00")
    assert get_account_balance(account=clearing_account) == Decimal("700.00")

    # Reverse the withdrawal.
    reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="Withdrawal processed incorrectly.",
    )

    payment.refresh_from_db()

    assert payment.status == Payment.Status.REVERSED

    assert get_wallet_balance(wallet=wallet) == Decimal("1000.00")
    assert get_account_balance(account=clearing_account) == Decimal("1000.00")


# ---------------------------------------------------------------------
# Insufficient balance
# ---------------------------------------------------------------------


def test_transfer_reversal_rejected_when_recipient_spent_the_money(
    reversal_environment,
):
    admin = reversal_environment["admin"]
    alice = reversal_environment["alice"]
    bob = reversal_environment["bob"]
    alice_wallet = reversal_environment["alice_wallet"]
    bob_wallet = reversal_environment["bob_wallet"]
    charlie_wallet = reversal_environment["charlie_wallet"]

    # Alice receives ₹1000.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="reversal-insufficient-funding-001",
    )

    # Alice sends ₹500 to Bob.
    original_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-insufficient-transfer-001",
    )

    # Bob spends ₹400 by transferring it to Charlie.
    process_transfer(
        initiated_by=bob,
        source_wallet=bob_wallet,
        destination_wallet=charlie_wallet,
        amount=Decimal("400.00"),
        idempotency_key="reversal-insufficient-transfer-002",
    )

    # Bob now has only ₹100.
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("100.00")

    # Reversing Alice's original ₹500 transfer would make Bob's
    # liability account balance negative.
    with pytest.raises(ValueError, match="negative"):
        reverse_payment(
            initiated_by=admin,
            payment_id=original_payment.pk,
            reason="Attempted reversal.",
        )

    # The failed reversal must not alter any financial records.
    original_payment.refresh_from_db()

    assert original_payment.status == Payment.Status.COMPLETED

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("500.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("100.00")
    assert get_wallet_balance(wallet=charlie_wallet) == Decimal("400.00")

    assert not JournalTransaction.objects.filter(
        payment=original_payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).exists()


# ---------------------------------------------------------------------
# Authorisation
# ---------------------------------------------------------------------


def test_non_staff_cannot_reverse_payment(reversal_environment):
    admin = reversal_environment["admin"]
    alice = reversal_environment["alice"]
    wallet = reversal_environment["alice_wallet"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-auth-001",
    )

    with pytest.raises(PermissionError):
        reverse_payment(
            initiated_by=alice,
            payment_id=payment.pk,
            reason="Unauthorised reversal.",
        )

    payment.refresh_from_db()

    assert payment.status == Payment.Status.COMPLETED
    assert get_wallet_balance(wallet=wallet) == Decimal("500.00")

    assert not JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).exists()


# ---------------------------------------------------------------------
# Duplicate reversal
# ---------------------------------------------------------------------


def test_payment_cannot_be_reversed_twice(reversal_environment):
    admin = reversal_environment["admin"]
    wallet = reversal_environment["alice_wallet"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-duplicate-001",
    )

    reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="First reversal.",
    )

    # The payment is now REVERSED, so another reversal must fail.
    with pytest.raises(ValueError):
        reverse_payment(
            initiated_by=admin,
            payment_id=payment.pk,
            reason="Second reversal attempt.",
        )

    assert JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).count() == 1

    assert get_wallet_balance(wallet=wallet) == Decimal("0.00")