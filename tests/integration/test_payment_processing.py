from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from apps.ledger.models import LedgerAccount
from apps.payments.models import Payment
from apps.payments.services import process_deposit, process_transfer
from apps.wallets.services import get_wallet_balance, provision_wallet


@pytest.fixture
def transfer_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-transfer@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-transfer@example.com",
        password="test-password",
    )

    bob = User.objects.create_user(
        email="bob-transfer@example.com",
        password="test-password",
    )

    alice_wallet = provision_wallet(user=alice)
    bob_wallet = provision_wallet(user=bob)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency=LedgerAccount.Currency.INR,
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="transfer-test-funding-001",
    )

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
    }


def test_successful_transfer(transfer_environment):
    alice = transfer_environment["alice"]
    alice_wallet = transfer_environment["alice_wallet"]
    bob_wallet = transfer_environment["bob_wallet"]

    payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="transfer-success-001",
    )

    assert payment.status == Payment.Status.COMPLETED
    assert payment.payment_type == Payment.PaymentType.TRANSFER
    assert payment.source_wallet_id == alice_wallet.pk
    assert payment.destination_wallet_id == bob_wallet.pk

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("700.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("300.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1


def test_insufficient_balance_rejected(transfer_environment):
    alice = transfer_environment["alice"]
    alice_wallet = transfer_environment["alice_wallet"]
    bob_wallet = transfer_environment["bob_wallet"]

    with pytest.raises(ValueError, match="Insufficient wallet balance"):
        process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("1500.00"),
            idempotency_key="transfer-insufficient-001",
        )

    # The failed transfer must not alter either wallet.
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("1000.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("0.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0


def test_user_cannot_transfer_from_another_users_wallet(
    transfer_environment,
):
    bob = transfer_environment["bob"]
    alice_wallet = transfer_environment["alice_wallet"]
    bob_wallet = transfer_environment["bob_wallet"]

    with pytest.raises(PermissionError):
        process_transfer(
            initiated_by=bob,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("100.00"),
            idempotency_key="transfer-unauthorized-001",
        )

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0


def test_self_transfer_rejected(transfer_environment):
    alice = transfer_environment["alice"]
    alice_wallet = transfer_environment["alice_wallet"]

    with pytest.raises(ValueError):
        process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=alice_wallet,
            amount=Decimal("100.00"),
            idempotency_key="transfer-self-001",
        )

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("1000.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0