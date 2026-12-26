from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser

from apps.ledger.models import LedgerAccount
from apps.payments.models import Payment
from apps.payments.services import (
    get_user_transaction_history,
    process_deposit,
    process_transfer,
    process_withdrawal,
    reverse_payment,
)
from apps.wallets.services import provision_wallet


@pytest.fixture
def history_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-history@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-history@example.com",
        password="test-password",
    )

    bob = User.objects.create_user(
        email="bob-history@example.com",
        password="test-password",
    )

    charlie = User.objects.create_user(
        email="charlie-history@example.com",
        password="test-password",
    )

    alice_wallet = provision_wallet(user=alice)
    bob_wallet = provision_wallet(user=bob)
    charlie_wallet = provision_wallet(user=charlie)

    LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency=LedgerAccount.Currency.INR,
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    # Deposit ₹1000 into Alice's wallet.
    alice_deposit = process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="history-alice-deposit-001",
    )

    # Deposit ₹500 into Bob's wallet.
    bob_deposit = process_deposit(
        initiated_by=admin,
        destination_wallet=bob_wallet,
        amount=Decimal("500.00"),
        idempotency_key="history-bob-deposit-001",
    )

    # Alice transfers ₹200 to Bob.
    alice_transfer = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("200.00"),
        idempotency_key="history-alice-transfer-001",
    )

    # Bob transfers ₹100 to Charlie.
    bob_transfer = process_transfer(
        initiated_by=bob,
        source_wallet=bob_wallet,
        destination_wallet=charlie_wallet,
        amount=Decimal("100.00"),
        idempotency_key="history-bob-transfer-001",
    )

    # Alice withdraws ₹50.
    alice_withdrawal = process_withdrawal(
        initiated_by=alice,
        source_wallet=alice_wallet,
        amount=Decimal("50.00"),
        idempotency_key="history-alice-withdrawal-001",
    )

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "charlie": charlie,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
        "charlie_wallet": charlie_wallet,
        "alice_deposit": alice_deposit,
        "bob_deposit": bob_deposit,
        "alice_transfer": alice_transfer,
        "bob_transfer": bob_transfer,
        "alice_withdrawal": alice_withdrawal,
    }


# ---------------------------------------------------------------------
# Test 1: Alice sees all payments involving her wallet.
# ---------------------------------------------------------------------


def test_user_sees_all_transactions_involving_their_wallet(
    history_environment,
):
    alice = history_environment["alice"]

    history = get_user_transaction_history(user=alice)

    payment_ids = set(history.values_list("pk", flat=True))

    expected_ids = {
        history_environment["alice_deposit"].pk,
        history_environment["alice_transfer"].pk,
        history_environment["alice_withdrawal"].pk,
    }

    assert payment_ids == expected_ids
    assert history.count() == 3


# ---------------------------------------------------------------------
# Test 2: Incoming transfers appear in recipient's history.
# ---------------------------------------------------------------------


def test_recipient_sees_incoming_transfers(history_environment):
    bob = history_environment["bob"]

    history = get_user_transaction_history(user=bob)

    payment_ids = set(history.values_list("pk", flat=True))

    expected_ids = {
        history_environment["bob_deposit"].pk,
        history_environment["alice_transfer"].pk,
        history_environment["bob_transfer"].pk,
    }

    assert payment_ids == expected_ids


def test_recipient_sees_incoming_transfer_details(history_environment):
    bob = history_environment["bob"]

    history = get_user_transaction_history(user=bob)

    incoming_transfer = history.get(
        pk=history_environment["alice_transfer"].pk
    )

    assert incoming_transfer.payment_type == Payment.PaymentType.TRANSFER

    assert incoming_transfer.source_wallet_id == (
        history_environment["alice_wallet"].pk
    )

    assert incoming_transfer.destination_wallet_id == (
        history_environment["bob_wallet"].pk
    )


# ---------------------------------------------------------------------
# Test 3: Users cannot see unrelated transactions.
# ---------------------------------------------------------------------


def test_user_cannot_see_other_users_transactions(history_environment):
    alice = history_environment["alice"]

    history = get_user_transaction_history(user=alice)

    payment_ids = set(history.values_list("pk", flat=True))

    # Bob's deposit and Bob's transfer to Charlie must not appear.
    assert history_environment["bob_deposit"].pk not in payment_ids
    assert history_environment["bob_transfer"].pk not in payment_ids


# ---------------------------------------------------------------------
# Test 4: Admin does not see payments just because they initiated them.
# ---------------------------------------------------------------------


def test_admin_does_not_see_payments_without_an_associated_wallet(
    history_environment,
):
    admin = history_environment["admin"]

    history = get_user_transaction_history(user=admin)

    # Admin initiated the deposits but owns none of the wallets.
    assert history.count() == 0


# ---------------------------------------------------------------------
# Test 5: Charlie sees only his incoming transfer.
# ---------------------------------------------------------------------


def test_user_sees_only_their_own_wallet_activity(history_environment):
    charlie = history_environment["charlie"]

    history = get_user_transaction_history(user=charlie)

    payment_ids = set(history.values_list("pk", flat=True))

    assert payment_ids == {
        history_environment["bob_transfer"].pk,
    }


# ---------------------------------------------------------------------
# Test 6: Transactions are ordered newest first.
# ---------------------------------------------------------------------


def test_transaction_history_is_ordered_newest_first(
    history_environment,
):
    alice = history_environment["alice"]

    history = list(get_user_transaction_history(user=alice))

    expected_order = sorted(
        history,
        key=lambda payment: (payment.created_at, payment.pk),
        reverse=True,
    )

    assert history == expected_order


# ---------------------------------------------------------------------
# Test 7: Unauthenticated users cannot access transaction history.
# ---------------------------------------------------------------------


def test_unauthenticated_user_cannot_access_transaction_history():
    with pytest.raises(PermissionError):
        get_user_transaction_history(user=AnonymousUser())


def test_none_user_cannot_access_transaction_history():
    with pytest.raises(PermissionError):
        get_user_transaction_history(user=None)


# ---------------------------------------------------------------------
# Test 8: Reversed payments remain in transaction history.
# ---------------------------------------------------------------------


def test_reversed_payment_remains_in_transaction_history(
    history_environment,
):
    admin = history_environment["admin"]
    alice = history_environment["alice"]

    # Reverse Alice's withdrawal instead of her initial deposit.
    payment = history_environment["alice_withdrawal"]

    reverse_payment(
        initiated_by=admin,
        payment_id=payment.pk,
        reason="Testing transaction history after reversal.",
    )

    history = get_user_transaction_history(user=alice)

    reversed_payment = history.get(pk=payment.pk)

    assert reversed_payment.status == Payment.Status.REVERSED

    # The original payment must remain in transaction history.
    assert history.count() == 3