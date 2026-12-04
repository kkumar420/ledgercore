from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from apps.ledger.models import LedgerAccount
from apps.payments.models import IdempotencyRecord, Payment
from apps.payments.services import (
    process_deposit,
    process_transfer,
    process_withdrawal,
)
from apps.wallets.services import get_wallet_balance, provision_wallet


@pytest.fixture
def idempotency_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-idempotency@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-idempotency@example.com",
        password="test-password",
    )

    bob = User.objects.create_user(
        email="bob-idempotency@example.com",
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

    # Give both users funds for the tests.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="idempotency-funding-alice",
    )

    process_deposit(
        initiated_by=admin,
        destination_wallet=bob_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="idempotency-funding-bob",
    )

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
    }


# ---------------------------------------------------------------------
# Transfer idempotency
# ---------------------------------------------------------------------


def test_transfer_retry_returns_original_payment(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    alice_wallet = idempotency_environment["alice_wallet"]
    bob_wallet = idempotency_environment["bob_wallet"]

    first_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="transfer-retry-001",
    )

    second_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="transfer-retry-001",
    )

    assert first_payment.pk == second_payment.pk

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("700.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("1300.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1

    record = IdempotencyRecord.objects.get(
        initiated_by=alice,
        key="transfer-retry-001",
    )

    assert record.payment_id == first_payment.pk


def test_transfer_reusing_key_with_different_amount_is_rejected(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    alice_wallet = idempotency_environment["alice_wallet"]
    bob_wallet = idempotency_environment["bob_wallet"]

    process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="transfer-mismatch-001",
    )

    with pytest.raises(ValueError, match="different request"):
        process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("400.00"),
            idempotency_key="transfer-mismatch-001",
        )

    # Only the original transfer should have taken place.
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("700.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("1300.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1


def test_same_transfer_with_different_keys_creates_two_payments(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    alice_wallet = idempotency_environment["alice_wallet"]
    bob_wallet = idempotency_environment["bob_wallet"]

    first_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("100.00"),
        idempotency_key="transfer-new-key-001",
    )

    second_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("100.00"),
        idempotency_key="transfer-new-key-002",
    )

    assert first_payment.pk != second_payment.pk

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("800.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("1200.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 2


# ---------------------------------------------------------------------
# Deposit idempotency
# ---------------------------------------------------------------------


def test_deposit_retry_returns_original_payment(
    idempotency_environment,
):
    admin = idempotency_environment["admin"]
    wallet = idempotency_environment["alice_wallet"]

    first_payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("250.00"),
        idempotency_key="deposit-retry-001",
    )

    second_payment = process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("250.00"),
        idempotency_key="deposit-retry-001",
    )

    assert first_payment.pk == second_payment.pk
    assert get_wallet_balance(wallet=wallet) == Decimal("1250.00")

    record = IdempotencyRecord.objects.get(
        initiated_by=admin,
        key="deposit-retry-001",
    )

    assert record.payment_id == first_payment.pk


def test_deposit_reusing_key_with_different_amount_is_rejected(
    idempotency_environment,
):
    admin = idempotency_environment["admin"]
    wallet = idempotency_environment["alice_wallet"]

    process_deposit(
        initiated_by=admin,
        destination_wallet=wallet,
        amount=Decimal("200.00"),
        idempotency_key="deposit-mismatch-001",
    )

    with pytest.raises(ValueError, match="different request"):
        process_deposit(
            initiated_by=admin,
            destination_wallet=wallet,
            amount=Decimal("250.00"),
            idempotency_key="deposit-mismatch-001",
        )

    assert get_wallet_balance(wallet=wallet) == Decimal("1200.00")


# ---------------------------------------------------------------------
# Withdrawal idempotency
# ---------------------------------------------------------------------


def test_withdrawal_retry_returns_original_payment(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    wallet = idempotency_environment["alice_wallet"]

    first_payment = process_withdrawal(
        initiated_by=alice,
        source_wallet=wallet,
        amount=Decimal("200.00"),
        idempotency_key="withdrawal-retry-001",
    )

    second_payment = process_withdrawal(
        initiated_by=alice,
        source_wallet=wallet,
        amount=Decimal("200.00"),
        idempotency_key="withdrawal-retry-001",
    )

    assert first_payment.pk == second_payment.pk
    assert get_wallet_balance(wallet=wallet) == Decimal("800.00")

    record = IdempotencyRecord.objects.get(
        initiated_by=alice,
        key="withdrawal-retry-001",
    )

    assert record.payment_id == first_payment.pk

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.WITHDRAWAL,
    ).count() == 1


def test_withdrawal_reusing_key_with_different_amount_is_rejected(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    wallet = idempotency_environment["alice_wallet"]

    process_withdrawal(
        initiated_by=alice,
        source_wallet=wallet,
        amount=Decimal("100.00"),
        idempotency_key="withdrawal-mismatch-001",
    )

    with pytest.raises(ValueError, match="different request"):
        process_withdrawal(
            initiated_by=alice,
            source_wallet=wallet,
            amount=Decimal("120.00"),
            idempotency_key="withdrawal-mismatch-001",
        )

    assert get_wallet_balance(wallet=wallet) == Decimal("900.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.WITHDRAWAL,
    ).count() == 1


# ---------------------------------------------------------------------
# Idempotency key scope
# ---------------------------------------------------------------------


def test_same_key_can_be_used_by_different_users(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    bob = idempotency_environment["bob"]
    alice_wallet = idempotency_environment["alice_wallet"]
    bob_wallet = idempotency_environment["bob_wallet"]

    alice_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("100.00"),
        idempotency_key="shared-idempotency-key",
    )

    # Bob can independently use the same key for his own request.
    bob_payment = process_transfer(
        initiated_by=bob,
        source_wallet=bob_wallet,
        destination_wallet=alice_wallet,
        amount=Decimal("50.00"),
        idempotency_key="shared-idempotency-key",
    )

    assert alice_payment.pk != bob_payment.pk

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("950.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("1050.00")

    assert IdempotencyRecord.objects.filter(
        key="shared-idempotency-key",
    ).count() == 2


def test_same_key_cannot_be_reused_for_a_different_operation(
    idempotency_environment,
):
    alice = idempotency_environment["alice"]
    alice_wallet = idempotency_environment["alice_wallet"]
    bob_wallet = idempotency_environment["bob_wallet"]

    process_withdrawal(
        initiated_by=alice,
        source_wallet=alice_wallet,
        amount=Decimal("50.00"),
        idempotency_key="cross-operation-key",
    )

    # Same user and key, but this is now a transfer rather than a withdrawal.
    with pytest.raises(ValueError, match="different request"):
        process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("50.00"),
            idempotency_key="cross-operation-key",
        )

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("950.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("1000.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.WITHDRAWAL,
    ).count() == 1

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0