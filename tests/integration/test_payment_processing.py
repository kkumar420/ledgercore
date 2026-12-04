from decimal import Decimal

import pytest

from apps.users.models import User
from apps.ledger.models import JournalEntry, LedgerAccount
from apps.payments.models import Payment
from apps.payments.services import process_transfer
from apps.ledger.services import (
    get_account_balance,
    post_journal_transaction,
)
from apps.wallets.models import Wallet
from apps.wallets.services import (
    get_wallet_balance,
    provision_wallet,
)


@pytest.fixture
def transfer_setup(db):
    alice = User.objects.create_user(
        email="alice@example.com",
        password="TestPassword123!",
    )

    bob = User.objects.create_user(
        email="bob@example.com",
        password="TestPassword123!",
    )

    alice_wallet = provision_wallet(user=alice)
    bob_wallet = provision_wallet(user=bob)

    return alice, bob, alice_wallet, bob_wallet


def fund_wallet(*, user, wallet, amount):
    clearing_account = LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        is_system=True,
    )

    payment = Payment.objects.create(
        initiated_by=user,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=amount,
    )

    post_journal_transaction(
        payment_id=payment.pk,
        entries=[
            {
                "ledger_account_id": clearing_account.pk,
                "entry_type": JournalEntry.EntryType.DEBIT,
                "amount": amount,
            },
            {
                "ledger_account_id": wallet.ledger_account_id,
                "entry_type": JournalEntry.EntryType.CREDIT,
                "amount": amount,
            },
        ],
    )

    return clearing_account


@pytest.mark.django_db
def test_successful_transfer(transfer_setup):
    alice, bob, alice_wallet, bob_wallet = transfer_setup

    fund_wallet(
        user=alice,
        wallet=alice_wallet,
        amount=Decimal("1000.00"),
    )

    payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("400.00"),
    )

    assert payment.status == Payment.Status.COMPLETED

    assert get_wallet_balance(
        wallet=alice_wallet
    ) == Decimal("600.00")

    assert get_wallet_balance(
        wallet=bob_wallet
    ) == Decimal("400.00")


@pytest.mark.django_db
def test_insufficient_balance_rejects_transfer(transfer_setup):
    alice, bob, alice_wallet, bob_wallet = transfer_setup

    with pytest.raises(ValueError, match="Insufficient"):
        process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("500.00"),
        )

    assert Payment.objects.count() == 0


@pytest.mark.django_db
def test_user_cannot_transfer_from_another_users_wallet(transfer_setup):
    alice, bob, alice_wallet, bob_wallet = transfer_setup

    with pytest.raises(PermissionError, match="do not own"):
        process_transfer(
            initiated_by=bob,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("100.00"),
        )

    assert Payment.objects.count() == 0


@pytest.mark.django_db
def test_self_transfer_is_rejected(transfer_setup):
    alice, bob, alice_wallet, bob_wallet = transfer_setup

    with pytest.raises(ValueError, match="same wallet"):
        process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=alice_wallet,
            amount=Decimal("100.00"),
        )

    assert Payment.objects.count() == 0