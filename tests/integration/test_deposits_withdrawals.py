from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from apps.ledger.models import LedgerAccount
from apps.ledger.services import get_account_balance
from apps.payments.models import Payment
from apps.payments.services import process_deposit, process_withdrawal
from apps.wallets.services import get_wallet_balance, provision_wallet


@pytest.fixture
def operations_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-operations@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-operations@example.com",
        password="test-password",
    )

    alice_wallet = provision_wallet(user=alice)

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
        "alice_wallet": alice_wallet,
        "clearing_account": clearing_account,
    }


def test_successful_deposit(operations_environment):
    admin = operations_environment["admin"]
    wallet = operations_environment["alice_wallet"]
    clearing_account = operations_environment["clearing_account"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("500.00"),
        idempotency_key="deposit-success-001",
    )

    assert payment.status == Payment.Status.COMPLETED
    assert payment.payment_type == Payment.PaymentType.DEPOSIT
    assert payment.destination_wallet_id == wallet.pk
    assert payment.source_wallet_id is None

    assert get_wallet_balance(wallet=wallet) == Decimal("500.00")

    assert (
        get_account_balance(account=clearing_account)
        == Decimal("500.00")
    )


def test_non_staff_cannot_initiate_deposit(operations_environment):
    alice = operations_environment["alice"]
    wallet = operations_environment["alice_wallet"]

    with pytest.raises(PermissionError):
        process_deposit(
            initiated_by=alice,
            destination_wallet=wallet,
            amount=Decimal("500.00"),
            idempotency_key="deposit-unauthorized-001",
        )

    assert get_wallet_balance(wallet=wallet) == Decimal("0.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.DEPOSIT,
    ).count() == 0


def test_successful_withdrawal(operations_environment):
    admin = operations_environment["admin"]
    alice = operations_environment["alice"]
    wallet = operations_environment["alice_wallet"]
    clearing_account = operations_environment["clearing_account"]

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("1000.00"),
        idempotency_key="withdrawal-test-funding-001",
    )

    payment = process_withdrawal(
        initiated_by=alice,
        source_wallet=wallet,
        amount=Decimal("300.00"),
        idempotency_key="withdrawal-success-001",
    )

    assert payment.status == Payment.Status.COMPLETED
    assert payment.payment_type == Payment.PaymentType.WITHDRAWAL
    assert payment.source_wallet_id == wallet.pk
    assert payment.destination_wallet_id is None

    assert get_wallet_balance(wallet=wallet) == Decimal("700.00")

    assert (
        get_account_balance(account=clearing_account)
        == Decimal("700.00")
    )


def test_withdrawal_rejected_for_insufficient_balance(
    operations_environment,
):
    admin = operations_environment["admin"]
    alice = operations_environment["alice"]
    wallet = operations_environment["alice_wallet"]

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("100.00"),
        idempotency_key="withdrawal-insufficient-funding-001",
    )

    with pytest.raises(ValueError, match="Insufficient wallet balance"):
        process_withdrawal(
            initiated_by=alice,
            source_wallet=wallet,
            amount=Decimal("150.00"),
            idempotency_key="withdrawal-insufficient-001",
        )

    assert get_wallet_balance(wallet=wallet) == Decimal("100.00")

    # Only the initial deposit should exist.
    assert Payment.objects.count() == 1

    # A failed withdrawal must not leave an idempotency record behind.
    from apps.payments.models import IdempotencyRecord

    assert not IdempotencyRecord.objects.filter(
        initiated_by=alice,
        key="withdrawal-insufficient-001",
    ).exists()