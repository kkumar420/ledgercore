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
from apps.payments.services import process_deposit, process_transfer
from apps.wallets.services import get_wallet_balance, provision_wallet


@pytest.fixture
def balance_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-balance@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-balance@example.com",
        password="test-password",
    )

    bob = User.objects.create_user(
        email="bob-balance@example.com",
        password="test-password",
    )

    alice_wallet = provision_wallet(user=alice)
    bob_wallet = provision_wallet(user=bob)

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
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
        "clearing_account": clearing_account,
    }


def test_empty_wallet_has_zero_balance(balance_environment):
    wallet = balance_environment["alice_wallet"]

    assert get_wallet_balance(wallet=wallet) == Decimal("0.00")


def test_deposit_increases_wallet_and_clearing_balances(
    balance_environment,
):
    admin = balance_environment["admin"]
    wallet = balance_environment["alice_wallet"]
    clearing_account = balance_environment["clearing_account"]

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("250.00"),
        idempotency_key="balance-test-deposit-001",
    )

    assert get_wallet_balance(wallet=wallet) == Decimal("250.00")

    assert (
        get_account_balance(account=clearing_account)
        == Decimal("250.00")
    )


def test_draft_journal_entries_are_excluded_from_balance(
    balance_environment,
):
    admin = balance_environment["admin"]
    wallet = balance_environment["alice_wallet"]
    clearing_account = balance_environment["clearing_account"]

    payment = Payment.objects.create(
        initiated_by=admin,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=Decimal("100.00"),
        currency=Payment.Currency.INR,
        status=Payment.Status.PENDING,
    )

    journal = JournalTransaction.objects.create(
        payment=payment,
        kind=JournalTransaction.Kind.ORIGINAL,
        status=JournalTransaction.Status.DRAFT,
    )

    JournalEntry.objects.create(
        journal_transaction=journal,
        ledger_account=clearing_account,
        entry_type=JournalEntry.EntryType.DEBIT,
        amount=Decimal("100.00"),
    )

    JournalEntry.objects.create(
        journal_transaction=journal,
        ledger_account=wallet.ledger_account,
        entry_type=JournalEntry.EntryType.CREDIT,
        amount=Decimal("100.00"),
    )

    # Neither account balance should include unposted entries.
    assert get_wallet_balance(wallet=wallet) == Decimal("0.00")

    assert (
        get_account_balance(account=clearing_account)
        == Decimal("0.00")
    )


def test_transfer_changes_both_wallet_balances(balance_environment):
    admin = balance_environment["admin"]
    alice = balance_environment["alice"]
    alice_wallet = balance_environment["alice_wallet"]
    bob_wallet = balance_environment["bob_wallet"]

    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("500.00"),
        idempotency_key="balance-test-funding-001",
    )

    process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("200.00"),
        idempotency_key="balance-test-transfer-001",
    )

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("300.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("200.00")