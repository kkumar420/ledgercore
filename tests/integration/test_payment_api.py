from decimal import Decimal
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.ledger.models import LedgerAccount
from apps.ledger.services import get_account_balance
from apps.payments.models import IdempotencyRecord, Payment
from apps.payments.services import process_deposit
from apps.wallets.services import get_wallet_balance, provision_wallet


PASSWORD = "TestPassword123!"


@pytest.fixture
def payment_api_environment(db):
    User = get_user_model()

    admin = User.objects.create_user(
        email="admin-payment-api@example.com",
        password=PASSWORD,
        is_staff=True,
    )

    alice = User.objects.create_user(
        email="alice-payment-api@example.com",
        password=PASSWORD,
    )

    bob = User.objects.create_user(
        email="bob-payment-api@example.com",
        password=PASSWORD,
    )

    alice_wallet = provision_wallet(user=alice)
    bob_wallet = provision_wallet(user=bob)

    clearing_account = LedgerAccount.objects.create(
        account_code="SYS-CLR-INR",
        name="Settlement Clearing",
        account_type=LedgerAccount.AccountType.ASSET,
        currency=LedgerAccount.Currency.INR,
        is_system=True,
        status=LedgerAccount.Status.ACTIVE,
    )

    # Give Alice ₹1000 for transfer and withdrawal tests.
    process_deposit(
        initiated_by=admin,
        destination_wallet=alice_wallet,
        amount=Decimal("1000.00"),
        idempotency_key="payment-api-funding-001",
    )

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "alice_wallet": alice_wallet,
        "bob_wallet": bob_wallet,
        "clearing_account": clearing_account,
    }


def authenticate_client(client, user):
    """
    Authenticate an APIClient using SimpleJWT.
    """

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
# Test 1: Successful transfer
# ---------------------------------------------------------------------


def test_transfer_api_success(payment_api_environment):
    client = APIClient()

    alice = payment_api_environment["alice"]
    alice_wallet = payment_api_environment["alice_wallet"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "300.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-transfer-001",
    )

    assert response.status_code == status.HTTP_201_CREATED

    assert response.data["payment_type"] == Payment.PaymentType.TRANSFER
    assert response.data["status"] == Payment.Status.COMPLETED
    assert response.data["amount"] == "300.00"

    assert response.data["source_wallet"] == alice_wallet.pk
    assert response.data["destination_wallet"] == bob_wallet.pk

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("700.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("300.00")


# ---------------------------------------------------------------------
# Test 2: Successful withdrawal
# ---------------------------------------------------------------------


def test_withdrawal_api_success(payment_api_environment):
    client = APIClient()

    alice = payment_api_environment["alice"]
    alice_wallet = payment_api_environment["alice_wallet"]
    clearing_account = payment_api_environment["clearing_account"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/withdrawals/",
        {
            "amount": "200.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-withdrawal-001",
    )

    assert response.status_code == status.HTTP_201_CREATED

    assert response.data["payment_type"] == Payment.PaymentType.WITHDRAWAL
    assert response.data["status"] == Payment.Status.COMPLETED
    assert response.data["amount"] == "200.00"

    assert response.data["source_wallet"] == alice_wallet.pk
    assert response.data["destination_wallet"] is None

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("800.00")

    assert (
        get_account_balance(account=clearing_account)
        == Decimal("800.00")
    )


# ---------------------------------------------------------------------
# Test 3: Successful deposit by staff
# ---------------------------------------------------------------------


def test_deposit_api_success(payment_api_environment):
    client = APIClient()

    admin = payment_api_environment["admin"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, admin)

    response = client.post(
        "/api/payments/deposits/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "500.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-deposit-001",
    )

    assert response.status_code == status.HTTP_201_CREATED

    assert response.data["payment_type"] == Payment.PaymentType.DEPOSIT
    assert response.data["status"] == Payment.Status.COMPLETED
    assert response.data["amount"] == "500.00"

    assert response.data["source_wallet"] is None
    assert response.data["destination_wallet"] == bob_wallet.pk

    assert get_wallet_balance(wallet=bob_wallet) == Decimal("500.00")


# ---------------------------------------------------------------------
# Test 4: Ordinary users cannot make deposits
# ---------------------------------------------------------------------


def test_non_staff_cannot_make_deposit(payment_api_environment):
    client = APIClient()

    alice = payment_api_environment["alice"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/deposits/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "500.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-unauthorized-deposit-001",
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN

    assert get_wallet_balance(wallet=bob_wallet) == Decimal("0.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.DEPOSIT,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 5: Authentication is required for all payment endpoints
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,payload",
    [
        (
            "/api/payments/transfers/",
            {
                "destination_wallet_id": str(uuid4()),
                "amount": "100.00",
            },
        ),
        (
            "/api/payments/withdrawals/",
            {"amount": "100.00"},
        ),
        (
            "/api/payments/deposits/",
            {
                "destination_wallet_id": str(uuid4()),
                "amount": "100.00",
            },
        ),
    ],
)
def test_payment_endpoints_require_authentication(url, payload):
    client = APIClient()

    response = client.post(
        url,
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="unauthenticated-request",
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------
# Test 6: Idempotency key is mandatory
# ---------------------------------------------------------------------


def test_transfer_requires_idempotency_key(payment_api_environment):
    client = APIClient()

    alice = payment_api_environment["alice"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "100.00",
        },
        format="json",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0


# ---------------------------------------------------------------------
# Test 7: Invalid amounts are rejected by the request serializer
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "amount",
    [
        "0",
        "-100.00",
        "100.555",
    ],
)
def test_invalid_transfer_amount_is_rejected(
    payment_api_environment,
    amount,
):
    client = APIClient()

    alice = payment_api_environment["alice"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": amount,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"invalid-amount-{amount}",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0


# ---------------------------------------------------------------------
# Test 8: Insufficient funds are rejected
# ---------------------------------------------------------------------


def test_insufficient_balance_rejected_by_transfer_api(
    payment_api_environment,
):
    client = APIClient()

    alice = payment_api_environment["alice"]
    alice_wallet = payment_api_environment["alice_wallet"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "1500.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-insufficient-transfer-001",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("1000.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("0.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 0

    assert not IdempotencyRecord.objects.filter(
        initiated_by=alice,
        key="api-insufficient-transfer-001",
    ).exists()


# ---------------------------------------------------------------------
# Test 9: Unknown recipient wallet returns 404
# ---------------------------------------------------------------------


def test_transfer_to_nonexistent_wallet_returns_404(
    payment_api_environment,
):
    client = APIClient()

    alice = payment_api_environment["alice"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(uuid4()),
            "amount": "100.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-invalid-wallet-001",
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


# ---------------------------------------------------------------------
# Test 10: Retrying the same request does not create another payment
# ---------------------------------------------------------------------


def test_duplicate_transfer_request_returns_original_payment(
    payment_api_environment,
):
    client = APIClient()

    alice = payment_api_environment["alice"]
    alice_wallet = payment_api_environment["alice_wallet"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    request_data = {
        "destination_wallet_id": str(bob_wallet.pk),
        "amount": "200.00",
    }

    first_response = client.post(
        "/api/payments/transfers/",
        request_data,
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-duplicate-transfer-001",
    )

    second_response = client.post(
        "/api/payments/transfers/",
        request_data,
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-duplicate-transfer-001",
    )

    assert first_response.status_code == status.HTTP_201_CREATED
    assert second_response.status_code == status.HTTP_201_CREATED

    assert first_response.data["id"] == second_response.data["id"]

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("800.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("200.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 11: Reusing a key with a different payload is rejected
# ---------------------------------------------------------------------


def test_same_idempotency_key_with_different_amount_is_rejected(
    payment_api_environment,
):
    client = APIClient()

    alice = payment_api_environment["alice"]
    alice_wallet = payment_api_environment["alice_wallet"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    first_response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "200.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-mismatched-transfer-001",
    )

    second_response = client.post(
        "/api/payments/transfers/",
        {
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "300.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-mismatched-transfer-001",
    )

    assert first_response.status_code == status.HTTP_201_CREATED
    assert second_response.status_code == status.HTTP_400_BAD_REQUEST

    assert get_wallet_balance(wallet=alice_wallet) == Decimal("800.00")
    assert get_wallet_balance(wallet=bob_wallet) == Decimal("200.00")

    assert Payment.objects.filter(
        payment_type=Payment.PaymentType.TRANSFER,
    ).count() == 1


# ---------------------------------------------------------------------
# Test 12: Source wallet cannot be selected by the client
# ---------------------------------------------------------------------


def test_transfer_always_uses_authenticated_users_wallet(
    payment_api_environment,
):
    client = APIClient()

    alice = payment_api_environment["alice"]
    alice_wallet = payment_api_environment["alice_wallet"]
    bob_wallet = payment_api_environment["bob_wallet"]

    authenticate_client(client, alice)

    response = client.post(
        "/api/payments/transfers/",
        {
            # This extra field must not override the source wallet.
            "source_wallet_id": str(bob_wallet.pk),
            "destination_wallet_id": str(bob_wallet.pk),
            "amount": "100.00",
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-source-wallet-check-001",
    )

    assert response.status_code == status.HTTP_201_CREATED

    assert response.data["source_wallet"] == alice_wallet.pk
    assert response.data["destination_wallet"] == bob_wallet.pk