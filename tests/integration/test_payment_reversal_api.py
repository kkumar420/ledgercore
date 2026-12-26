from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.ledger.services import get_account_balance
from apps.ledger.models import JournalTransaction, LedgerAccount
from apps.payments.models import Payment
from apps.payments.services import (
    process_deposit,
    process_transfer,
    process_withdrawal,
)
from apps.wallets.services import get_wallet_balance, provision_wallet


PASSWORD = "TestPassword123!"


@pytest.fixture
def reversal_api_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-reversal-api@example.com",
        password=PASSWORD,
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-reversal-api@example.com",
        password=PASSWORD,
    )

    bob = User.objects.create_user(
        email="bob-reversal-api@example.com",
        password=PASSWORD,
    )

    charlie = User.objects.create_user(
        email="charlie-reversal-api@example.com",
        password=PASSWORD,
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


def authenticate_client(client, user):
    response = client.post(
        "/api/token/",
        {
            "email": user.email,
            "password": PASSWORD,
        },
        format="json",
    )

    assert response.status_code == status.HTTP_200_OK

    client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {response.data['access']}"
    )


def reverse_payment_request(client, payment, reason):
    return client.post(
        f"/api/payments/{payment.pk}/reverse/",
        {"reason": reason},
        format="json",
    )


# ---------------------------------------------------------------------
# Test 1: Successful transfer reversal through the API
# ---------------------------------------------------------------------


def test_transfer_reversal_api_success(reversal_api_environment):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice = reversal_api_environment["alice"]
    alice_wallet = reversal_api_environment["alice_wallet"]
    bob_wallet = reversal_api_environment["bob_wallet"]

    # Fund Alice with ₹1000.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="reversal-api-transfer-funding-001",
    )

    # Alice transfers ₹300 to Bob.
    payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="reversal-api-transfer-001",
    )

    authenticate_client(client, admin)

    response = reverse_payment_request(
        client,
        payment,
        "Transfer initiated in error.",
    )

    assert response.status_code == status.HTTP_200_OK

    assert response.data["id"] == str(payment.pk)
    assert response.data["payment_type"] == Payment.PaymentType.TRANSFER
    assert response.data["status"] == Payment.Status.REVERSED
    assert response.data["reversed_at"] is not None

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("1000.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("0.00")

    payment.refresh_from_db()

    assert payment.reversed_by_id == admin.pk
    assert payment.reversal_reason == "Transfer initiated in error."
    assert payment.reversed_at is not None

    assert JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 2: Successful deposit reversal through the API
# ---------------------------------------------------------------------


def test_deposit_reversal_api_success(reversal_api_environment):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice_wallet = reversal_api_environment["alice_wallet"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-api-deposit-001",
    )

    authenticate_client(client, admin)

    response = reverse_payment_request(
        client,
        payment,
        "Incorrect deposit.",
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.data["status"] == Payment.Status.REVERSED

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("0.00")

    assert JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 3: Successful withdrawal reversal through the API
# ---------------------------------------------------------------------


def test_withdrawal_reversal_api_success(reversal_api_environment):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice = reversal_api_environment["alice"]
    alice_wallet = reversal_api_environment["alice_wallet"]
    clearing_account = reversal_api_environment["clearing_account"]

    # Fund Alice.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-api-withdrawal-funding-001",
    )

    # Alice withdraws ₹200.
    payment = process_withdrawal(
        initiated_by=alice,
        source_wallet=alice_wallet,
        amount=Decimal("200.00"),
        idempotency_key="reversal-api-withdrawal-001",
    )

    authenticate_client(client, admin)

    response = reverse_payment_request(
        client,
        payment,
        "Withdrawal processed incorrectly.",
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.data["status"] == Payment.Status.REVERSED

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("500.00")

    assert (
        get_account_balance(account=clearing_account)
        == Decimal("500.00")
    )


# ---------------------------------------------------------------------
# Test 4: Non-staff users cannot reverse payments
# ---------------------------------------------------------------------


def test_non_staff_cannot_reverse_payment(reversal_api_environment):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice = reversal_api_environment["alice"]
    alice_wallet = reversal_api_environment["alice_wallet"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-api-auth-001",
    )

    authenticate_client(client, alice)

    response = reverse_payment_request(
        client,
        payment,
        "Unauthorised reversal.",
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN

    payment.refresh_from_db()

    assert payment.status == Payment.Status.COMPLETED
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("500.00")

    assert not JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).exists()


# ---------------------------------------------------------------------
# Test 5: Authentication is required
# ---------------------------------------------------------------------


def test_reversal_api_requires_authentication(
    reversal_api_environment,
):
    client = APIClient()

    payment = process_deposit(
        initiated_by=reversal_api_environment["admin"],
        destination_wallet=reversal_api_environment["alice_wallet"],
        amount=Decimal("100.00"),
        idempotency_key="reversal-api-unauth-001",
    )

    response = reverse_payment_request(
        client,
        payment,
        "Unauthenticated reversal.",
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------
# Test 6: Reversal reason is mandatory
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "",
        "   ",
    ],
)
def test_reversal_requires_a_valid_reason(
    reversal_api_environment,
    reason,
):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice_wallet = reversal_api_environment["alice_wallet"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("100.00"),
        idempotency_key="reversal-api-reason-001",
    )

    authenticate_client(client, admin)

    response = reverse_payment_request(
        client,
        payment,
        reason,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST

    payment.refresh_from_db()

    assert payment.status == Payment.Status.COMPLETED
    assert get_wallet_balance(wallet=alice_wallet) == Decimal("100.00")


# ---------------------------------------------------------------------
# Test 7: Reversal rejected if recipient spent the money
# ---------------------------------------------------------------------


def test_reversal_rejected_when_recipient_has_insufficient_balance(
    reversal_api_environment,
):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice = reversal_api_environment["alice"]
    bob = reversal_api_environment["bob"]

    alice_wallet = reversal_api_environment["alice_wallet"]
    bob_wallet = reversal_api_environment["bob_wallet"]
    charlie_wallet = reversal_api_environment["charlie_wallet"]

    # Fund Alice.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="reversal-api-insufficient-funding-001",
    )

    # Alice transfers ₹500 to Bob.
    original_payment = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("500.00"),
        idempotency_key="reversal-api-insufficient-transfer-001",
    )

    # Bob spends ₹400.
    process_transfer(
        initiated_by=bob,
        source_wallet=bob_wallet,
        destination_wallet=charlie_wallet,
        amount=Decimal("400.00"),
        idempotency_key="reversal-api-insufficient-transfer-002",
    )

    authenticate_client(client, admin)

    response = reverse_payment_request(
        client,
        original_payment,
        "Attempted reversal after funds were spent.",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "negative" in response.data["detail"].lower()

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
# Test 8: A payment cannot be reversed twice
# ---------------------------------------------------------------------


def test_payment_cannot_be_reversed_twice_through_api(
    reversal_api_environment,
):
    client = APIClient()

    admin = reversal_api_environment["admin"]
    alice_wallet = reversal_api_environment["alice_wallet"]

    payment = process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("100.00"),
        idempotency_key="reversal-api-duplicate-001",
    )

    authenticate_client(client, admin)

    first_response = reverse_payment_request(
        client,
        payment,
        "First reversal.",
    )

    second_response = reverse_payment_request(
        client,
        payment,
        "Second reversal attempt.",
    )

    assert first_response.status_code == status.HTTP_200_OK
    assert second_response.status_code == status.HTTP_400_BAD_REQUEST

    assert JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).count() == 1

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("0.00")


# ---------------------------------------------------------------------
# Test 9: Nonexistent payment is rejected
# ---------------------------------------------------------------------


def test_reversal_of_nonexistent_payment_is_rejected(
    reversal_api_environment,
):
    client = APIClient()
    admin = reversal_api_environment["admin"]

    authenticate_client(client, admin)

    from uuid import uuid4

    response = client.post(
        f"/api/payments/{uuid4()}/reverse/",
        {"reason": "Testing nonexistent payment."},
        format="json",
    )

    # The current view maps the service's ValueError to HTTP 400.
    assert response.status_code == status.HTTP_400_BAD_REQUEST