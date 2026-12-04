from decimal import Decimal

import pytest

from apps.users.models import User
from apps.ledger.models import (
    JournalEntry,
    JournalTransaction,
    LedgerAccount,
)
from apps.wallets.models import Wallet
from apps.payments.models import Payment

from apps.wallets.services import (
    get_wallet_balance,
    provision_wallet,
)

from apps.ledger.services import (
    get_account_balance,
    post_journal_transaction,
)


@pytest.fixture
def wallet_setup(db):
    user = User.objects.create_user(
        email="alice@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=user)

    clearing_account = LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        is_system=True,
    )

    return user, wallet, clearing_account


def post_deposit(user, wallet, clearing_account, amount):
    payment = Payment.objects.create(
        initiated_by=user,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=amount,
    )

    return post_journal_transaction(
        payment_id=payment.pk,
        entries=[
            {
                "ledger_account_id": clearing_account.pk,
                "entry_type": JournalEntry.EntryType.DEBIT,
                "amount": amount,
            },
            {
                "ledger_account_id": wallet.ledger_account.pk,
                "entry_type": JournalEntry.EntryType.CREDIT,
                "amount": amount,
            },
        ],
    )


@pytest.mark.django_db
def test_empty_wallet_has_zero_balance(wallet_setup):
    user, wallet, clearing_account = wallet_setup

    balance = get_wallet_balance(wallet=wallet)

    assert balance == Decimal("0.00")


@pytest.mark.django_db
def test_deposit_increases_wallet_balance(wallet_setup):
    user, wallet, clearing_account = wallet_setup

    post_deposit(
        user,
        wallet,
        clearing_account,
        Decimal("1000.00"),
    )

    assert get_wallet_balance(wallet=wallet) == Decimal("1000.00")

    assert get_account_balance(
        account=clearing_account
    ) == Decimal("1000.00")


@pytest.mark.django_db
def test_unposted_entries_are_excluded_from_balance(wallet_setup):
    user, wallet, clearing_account = wallet_setup

    payment = Payment.objects.create(
        initiated_by=user,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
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
        amount=Decimal("500.00"),
    )

    JournalEntry.objects.create(
        journal_transaction=journal,
        ledger_account=wallet.ledger_account,
        entry_type=JournalEntry.EntryType.CREDIT,
        amount=Decimal("500.00"),
    )

    assert get_wallet_balance(wallet=wallet) == Decimal("0.00")


@pytest.mark.django_db
def test_transfer_updates_both_wallet_balances(wallet_setup):
    alice, alice_wallet, clearing_account = wallet_setup

    bob = User.objects.create_user(
        email="bob@example.com",
        password="TestPassword123!",
    )

    bob_wallet = provision_wallet(user=bob)

    # First, Alice deposits ₹500.
    post_deposit(
        alice,
        alice_wallet,
        clearing_account,
        Decimal("500.00"),
    )

    # Alice transfers ₹150 to Bob.
    payment = Payment.objects.create(
        initiated_by=alice,
        payment_type=Payment.PaymentType.TRANSFER,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("150.00"),
    )

    post_journal_transaction(
        payment_id=payment.pk,
        entries=[
            {
                "ledger_account_id": alice_wallet.ledger_account.pk,
                "entry_type": JournalEntry.EntryType.DEBIT,
                "amount": Decimal("150.00"),
            },
            {
                "ledger_account_id": bob_wallet.ledger_account.pk,
                "entry_type": JournalEntry.EntryType.CREDIT,
                "amount": Decimal("150.00"),
            },
        ],
    )

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("350.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("150.00")