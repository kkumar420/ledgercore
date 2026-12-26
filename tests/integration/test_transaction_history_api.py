from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.ledger.models import LedgerAccount
from apps.payments.models import Payment
from apps.payments.services import process_deposit, process_transfer
from apps.wallets.services import provision_wallet


PASSWORD = "TestPassword123!"


@pytest.fixture
def api_history_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-api@example.com",
        password=PASSWORD,
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-api@example.com",
        password=PASSWORD,
    )

    bob = User.objects.create_user(
        email="bob-api@example.com",
        password=PASSWORD,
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

    # Alice receives ₹1,000.
    alice_deposit = process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="api-alice-deposit-001",
    )

    # Bob receives ₹500.
    bob_deposit = process_deposit(
        initiated_by=admin,
        destination_wallet=bob_wallet,
        amount=Decimal("500.00"),
        idempotency_key="api-bob-deposit-001",
    )

    # Alice transfers ₹200 to Bob.
    alice_transfer = process_transfer(
        initiated_by=alice,
        source_wallet=alice_wallet,
        destination_wallet=bob_wallet,
        amount=Decimal("200.00"),
        idempotency_key="api-alice-transfer-001",
    )

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
        "alice_deposit": alice_deposit,
        "bob_deposit": bob_deposit,
        "alice_transfer": alice_transfer,
    }


def authenticate_client(client, email):
    """
    Obtain a JWT access token and authenticate the API client.
    """

    response = client.post(
        "/api/token/",
        {
            "email": email,
            "password": PASSWORD,
        },
        format="json",
    )

    assert response.status_code == status.HTTP_200_OK

    access_token = response.data["access"]

    client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {access_token}"
    )

    return response.data


# ---------------------------------------------------------------------
# Test 1: JWT login
# ---------------------------------------------------------------------


def test_login_returns_jwt_tokens(api_history_environment):
    client = APIClient()
    alice = api_history_environment["alice"]

    response = client.post(
        "/api/token/",
        {
            "email": alice.email,
            "password": PASSWORD,
        },
        format="json",
    )

    assert response.status_code == status.HTTP_200_OK
    assert "access" in response.data
    assert "refresh" in response.data
    assert response.data["access"]
    assert response.data["refresh"]


def test_login_rejects_invalid_credentials(api_history_environment):
    client = APIClient()
    alice = api_history_environment["alice"]

    response = client.post(
        "/api/token/",
        {
            "email": alice.email,
            "password": "WrongPassword123!",
        },
        format="json",
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------
# Test 2: Authentication required
# ---------------------------------------------------------------------


def test_transaction_history_requires_authentication(
    api_history_environment,
):
    client = APIClient()

    response = client.get("/api/payments/history/")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------
# Test 3: Authenticated transaction history
# ---------------------------------------------------------------------


def test_authenticated_user_can_access_transaction_history(
    api_history_environment,
):
    client = APIClient()
    alice = api_history_environment["alice"]

    authenticate_client(client, alice.email)

    response = client.get("/api/payments/history/")

    assert response.status_code == status.HTTP_200_OK

    assert response.data["count"] == 2
    assert len(response.data["results"]) == 2

    payment_ids = {
        item["id"] for item in response.data["results"]
    }

    expected_ids = {
        str(api_history_environment["alice_deposit"].pk),
        str(api_history_environment["alice_transfer"].pk),
    }

    assert payment_ids == expected_ids


# ---------------------------------------------------------------------
# Test 4: Users cannot access another user's transaction history
# ---------------------------------------------------------------------


def test_user_only_receives_their_own_wallet_transactions(
    api_history_environment,
):
    client = APIClient()
    alice = api_history_environment["alice"]
    bob = api_history_environment["bob"]

    # Authenticate as Alice.
    authenticate_client(client, alice.email)

    response = client.get("/api/payments/history/")

    alice_payment_ids = {
        item["id"] for item in response.data["results"]
    }

    assert str(api_history_environment["alice_deposit"].pk) in (
        alice_payment_ids
    )

    assert str(api_history_environment["alice_transfer"].pk) in (
        alice_payment_ids
    )

    assert str(api_history_environment["bob_deposit"].pk) not in (
        alice_payment_ids
    )

    # Switch the same client to Bob's credentials.
    client.credentials()

    authenticate_client(client, bob.email)

    response = client.get("/api/payments/history/")

    bob_payment_ids = {
        item["id"] for item in response.data["results"]
    }

    assert str(api_history_environment["bob_deposit"].pk) in (
        bob_payment_ids
    )

    # Bob also sees Alice's incoming transfer.
    assert str(api_history_environment["alice_transfer"].pk) in (
        bob_payment_ids
    )

    assert str(api_history_environment["alice_deposit"].pk) not in (
        bob_payment_ids
    )


# ---------------------------------------------------------------------
# Test 5: Pagination
# ---------------------------------------------------------------------


def test_transaction_history_pagination(api_history_environment):
    client = APIClient()
    alice = api_history_environment["alice"]

    authenticate_client(client, alice.email)

    response = client.get(
        "/api/payments/history/?page=1&page_size=1"
    )

    assert response.status_code == status.HTTP_200_OK

    assert response.data["count"] == 2
    assert len(response.data["results"]) == 1
    assert response.data["next"] is not None
    assert response.data["previous"] is None

    second_response = client.get(
        response.data["next"]
    )

    assert second_response.status_code == status.HTTP_200_OK

    assert len(second_response.data["results"]) == 1
    assert second_response.data["next"] is None
    assert second_response.data["previous"] is not None