from decimal import Decimal

import pytest

from apps.users.models import User
from apps.ledger.models import LedgerAccount
from apps.ledger.services import get_account_balance
from apps.payments.models import Payment
from apps.payments.services import process_deposit, process_withdrawal
from apps.wallets.services import get_wallet_balance, provision_wallet


@pytest.fixture
def operations_setup(db):
    admin = User.objects.create_user(
        email="admin@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice@example.com",
        password="TestPassword123!",
    )

    wallet = provision_wallet(user=alice)

    clearing_account = LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency=LedgerAccount.Currency.INR,
        is_system=True,
    )

    return admin, alice, wallet, clearing_account


@pytest.mark.django_db
def test_successful_deposit(operations_setup):
    admin, alice, wallet, clearing = operations_setup

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("1000.00"),
    )

    assert payment.status == Payment.Status.COMPLETED
    assert payment.payment_type == Payment.PaymentType.DEPOSIT

    assert get_wallet_balance(wallet=wallet) == Decimal("1000.00")
    assert get_account_balance(account=clearing) == Decimal("1000.00")


@pytest.mark.django_db
def test_non_staff_cannot_initiate_deposit(operations_setup):
    admin, alice, wallet, clearing = operations_setup

    with pytest.raises(PermissionError, match="staff members"):
        process_deposit(
            initiated_by=alice,
            destination_wallet=wallet,
            amount=Decimal("1000.00"),
        )

    assert Payment.objects.count() == 0


@pytest.mark.django_db
def test_successful_withdrawal(operations_setup):
    admin, alice, wallet, clearing = operations_setup

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("1000.00"),
    )

    payment = process_withdrawal(
        initiated_by=alice,
        source_wallet=wallet,
        amount=Decimal("300.00"),
    )

    assert payment.status == Payment.Status.COMPLETED
    assert payment.payment_type == Payment.PaymentType.WITHDRAWAL

    assert get_wallet_balance(wallet=wallet) == Decimal("700.00")
    assert get_account_balance(account=clearing) == Decimal("700.00")


@pytest.mark.django_db
def test_withdrawal_rejected_for_insufficient_balance(operations_setup):
    admin, alice, wallet, clearing = operations_setup

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("100.00"),
    )

    with pytest.raises(ValueError, match="Insufficient wallet balance"):
        process_withdrawal(
            initiated_by=alice,
            source_wallet=wallet,
            amount=Decimal("150.00"),
        )

    assert Payment.objects.count() == 1

    assert get_wallet_balance(wallet=wallet) == Decimal("100.00")