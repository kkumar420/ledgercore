from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.ledger.models import LedgerAccount
from apps.payments.services import process_deposit
from apps.wallets.services import provision_wallet


PASSWORD = "TestPassword123!"


@pytest.fixture
def wallet_api_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-wallet-api@example.com",
        password=PASSWORD,
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-wallet-api@example.com",
        password=PASSWORD,
    )

    bob = User.objects.create_user(
        email="bob-wallet-api@example.com",
        password=PASSWORD,
    )

    user_without_wallet = User.objects.create_user(
        email="no-wallet-api@example.com",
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

    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("750.00"),
        idempotency_key="wallet-api-alice-deposit-001",
    )

    process_deposit(
        initiated_by=admin,
        destination_wallet=bob_wallet,
        amount=Decimal("300.00"),
        idempotency_key="wallet-api-bob-deposit-001",
    )

    return {
        "alice": alice,
        "bob": bob,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
        "user_without_wallet": user_without_wallet,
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

    access_token = response.data["access"]

    client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {access_token}"
    )


# ---------------------------------------------------------------------
# Test 1: Authenticated user can retrieve their wallet.
# ---------------------------------------------------------------------


def test_authenticated_user_can_retrieve_wallet(
    wallet_api_environment,
):
    client = APIClient()
    alice = wallet_api_environment["alice"]
    alice_wallet = wallet_api_environment["alice_wallet"]

    authenticate_client(client, alice)

    response = client.get("/api/wallets/me/")

    assert response.status_code == status.HTTP_200_OK

    assert response.data["id"] == str(alice_wallet.pk)
    assert response.data["currency"] == "INR"
    assert response.data["status"] == "ACTIVE"

    assert "created_at" in response.data
    assert "updated_at" in response.data


# ---------------------------------------------------------------------
# Test 2: API returns the correct wallet balance.
# ---------------------------------------------------------------------


def test_wallet_api_returns_correct_balance(
    wallet_api_environment,
):
    client = APIClient()
    alice = wallet_api_environment["alice"]

    authenticate_client(client, alice)

    response = client.get("/api/wallets/me/")

    assert response.status_code == status.HTTP_200_OK
    assert response.data["balance"] == "750.00"


# ---------------------------------------------------------------------
# Test 3: Unauthenticated users cannot retrieve wallets.
# ---------------------------------------------------------------------


def test_wallet_api_requires_authentication(
    wallet_api_environment,
):
    client = APIClient()

    response = client.get("/api/wallets/me/")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------
# Test 4: User without a wallet receives HTTP 404.
# ---------------------------------------------------------------------


def test_user_without_wallet_receives_404(
    wallet_api_environment,
):
    client = APIClient()
    user = wallet_api_environment["user_without_wallet"]

    authenticate_client(client, user)

    response = client.get("/api/wallets/me/")

    assert response.status_code == status.HTTP_404_NOT_FOUND


# ---------------------------------------------------------------------
# Test 5: Each user receives their own wallet.
# ---------------------------------------------------------------------


def test_user_receives_only_their_own_wallet(
    wallet_api_environment,
):
    client = APIClient()

    alice = wallet_api_environment["alice"]
    bob = wallet_api_environment["bob"]

    alice_wallet = wallet_api_environment["alice_wallet"]
    bob_wallet = wallet_api_environment["bob_wallet"]

    # Authenticate as Alice.
    authenticate_client(client, alice)

    alice_response = client.get("/api/wallets/me/")

    assert alice_response.status_code == status.HTTP_200_OK
    assert alice_response.data["id"] == str(alice_wallet.pk)
    assert alice_response.data["id"] != str(bob_wallet.pk)
    assert alice_response.data["balance"] == "750.00"

    # Switch authentication to Bob.
    client.credentials()

    authenticate_client(client, bob)

    bob_response = client.get("/api/wallets/me/")

    assert bob_response.status_code == status.HTTP_200_OK
    assert bob_response.data["id"] == str(bob_wallet.pk)
    assert bob_response.data["id"] != str(alice_wallet.pk)
    assert bob_response.data["balance"] == "300.00"