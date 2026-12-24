from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections

from apps.payments.models import Payment
from apps.payments.services import (
    process_deposit,
    process_transfer,
    process_withdrawal,
)
from apps.ledger.models import LedgerAccount
from apps.wallets.models import Wallet
from apps.wallets.services import get_wallet_balance, provision_wallet


# ---------------------------------------------------------------------
# Helper: execute operations concurrently on separate DB connections
# ---------------------------------------------------------------------


def _run_concurrently(*operations):
    barrier = Barrier(len(operations))

    def worker(operation):
        close_old_connections()

        try:
            # Make all worker threads start their operations together.
            barrier.wait(timeout=15)

            payment = operation()

            return {
                "status": "success",
                "payment_id": payment.pk,
            }

        except Exception as exc:
            return {
                "status": "error",
                "exception": exc,
            }

        finally:
            # Each worker closes its own database connections.
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        futures = [
            executor.submit(worker, operation)
            for operation in operations
        ]

        return [future.result(timeout=30) for future in futures]


# ---------------------------------------------------------------------
# Fixture: create users, wallets, clearing account and initial funds
# ---------------------------------------------------------------------


@pytest.fixture
def concurrency_environment(transactional_db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-concurrency@example.com",
        password="test-password",
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-concurrency@example.com",
        password="test-password",
    )

    bob = User.objects.create_user(
        email="bob-concurrency@example.com",
        password="test-password",
    )

    charlie = User.objects.create_user(
        email="charlie-concurrency@example.com",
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

    # Alice starts with exactly ₹100.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("100.00"),
        idempotency_key="concurrency-funding-001",
    )

    return {
        "alice_id": alice.pk,
        "bob_id": bob.pk,
        "charlie_id": charlie.pk,
        "alice_wallet_id": alice_wallet.pk,
        "bob_wallet_id": bob_wallet.pk,
        "charlie_wallet_id": charlie_wallet.pk,
    }


# ---------------------------------------------------------------------
# Test 1: concurrent withdrawals must not overspend
# ---------------------------------------------------------------------


def test_concurrent_withdrawals_prevent_overspending(
    concurrency_environment,
):
    User = get_user_model()

    alice_id = concurrency_environment["alice_id"]
    wallet_id = concurrency_environment["alice_wallet_id"]

    def withdraw(key):
        def operation():
            alice = User.objects.get(pk=alice_id)
            wallet = Wallet.objects.get(pk=wallet_id)

            return process_withdrawal(
                initiated_by=alice,
                source_wallet=wallet,
                amount=Decimal("80.00"),
                idempotency_key=key,
            )

        return operation

    results = _run_concurrently(
        withdraw("concurrent-withdrawal-001"),
        withdraw("concurrent-withdrawal-002"),
    )

    successes = [r for r in results if r["status"] == "success"]
    failures = [r for r in results if r["status"] == "error"]

    # Exactly one withdrawal should succeed.
    assert len(successes) == 1
    assert len(failures) == 1

    # The other withdrawal must fail because only ₹20 remains.
    assert isinstance(failures[0]["exception"], ValueError)
    assert "Insufficient wallet balance" in str(
        failures[0]["exception"]
    )

    wallet = Wallet.objects.get(pk=wallet_id)

    assert get_wallet_balance(wallet=wallet) == Decimal("20.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.WITHDRAWAL,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 2: concurrent transfers must not overspend
# ---------------------------------------------------------------------


def test_concurrent_transfers_prevent_overspending(
    concurrency_environment,
):
    User = get_user_model()

    alice_id = concurrency_environment["alice_id"]
    bob_id = concurrency_environment["bob_id"]
    charlie_id = concurrency_environment["charlie_id"]

    alice_wallet_id = concurrency_environment["alice_wallet_id"]
    bob_wallet_id = concurrency_environment["bob_wallet_id"]
    charlie_wallet_id = concurrency_environment["charlie_wallet_id"]

    def transfer(destination_user_id, destination_wallet_id, key):
        def operation():
            alice = User.objects.get(pk=alice_id)
            destination_wallet = Wallet.objects.get(
                pk=destination_wallet_id
            )

            return process_transfer(
                initiated_by=alice,
                source_wallet=Wallet.objects.get(pk=alice_wallet_id),
                destination_wallet=destination_wallet,
                amount=Decimal("80.00"),
                idempotency_key=key,
            )

        return operation

    results = _run_concurrently(
        transfer(
            bob_id,
            bob_wallet_id,
            "concurrent-transfer-bob-001",
        ),
        transfer(
            charlie_id,
            charlie_wallet_id,
            "concurrent-transfer-charlie-001",
        ),
    )

    successes = [r for r in results if r["status"] == "success"]
    failures = [r for r in results if r["status"] == "error"]

    assert len(successes) == 1
    assert len(failures) == 1

    assert isinstance(failures[0]["exception"], ValueError)
    assert "Insufficient wallet balance" in str(
        failures[0]["exception"]
    )

    alice_wallet = Wallet.objects.get(pk=alice_wallet_id)
    bob_wallet = Wallet.objects.get(pk=bob_wallet_id)
    charlie_wallet = Wallet.objects.get(pk=charlie_wallet_id)

    # Alice should have ₹20 remaining.
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("20.00")

    # Exactly one recipient should have received ₹80.
    recipient_balances = [
        get_wallet_balance(wallet=bob_wallet),
        get_wallet_balance(wallet=charlie_wallet),
    ]

    assert sorted(recipient_balances) == [
        Decimal("0.00"),
        Decimal("80.00"),
    ]

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 3: concurrent duplicate requests must create one payment
# ---------------------------------------------------------------------


def test_concurrent_duplicate_requests_create_one_payment(
    concurrency_environment,
):
    User = get_user_model()

    alice_id = concurrency_environment["alice_id"]
    alice_wallet_id = concurrency_environment["alice_wallet_id"]
    bob_wallet_id = concurrency_environment["bob_wallet_id"]

    def transfer():
        alice = User.objects.get(pk=alice_id)
        alice_wallet = Wallet.objects.get(pk=alice_wallet_id)
        bob_wallet = Wallet.objects.get(pk=bob_wallet_id)

        return process_transfer(
            initiated_by=alice,
            source_wallet=alice_wallet,
            destination_wallet=bob_wallet,
            amount=Decimal("40.00"),
            idempotency_key="concurrent-duplicate-transfer-001",
        )

    results = _run_concurrently(
        transfer,
        transfer,
    )

    successes = [r for r in results if r["status"] == "success"]

    # Both callers should receive a successful response.
    assert len(successes) == 2

    # Both responses must refer to the exact same payment.
    assert successes[0]["payment_id"] == successes[1]["payment_id"]

    alice_wallet = Wallet.objects.get(pk=alice_wallet_id)
    bob_wallet = Wallet.objects.get(pk=bob_wallet_id)

    # The transfer must have happened only once.
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("60.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("40.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1