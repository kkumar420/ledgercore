import pytest
from unittest.mock import patch

from apps.users.models import User
from apps.ledger.models import LedgerAccount
from apps.wallets.models import Wallet
from apps.wallets.services import provision_wallet


@pytest.fixture
def user(db):
    return User.objects.create_user(
        email="alice@example.com",
        password="TestPassword123!",
    )


@pytest.mark.django_db
def test_provision_wallet_successfully(user):
    wallet = provision_wallet(user=user)

    assert Wallet.objects.filter(user=user).exists()
    assert LedgerAccount.objects.filter(
        id=wallet.ledger_account_id
    ).exists()

    assert wallet.ledger_account.account_type == LedgerAccount.AccountType.LIABILITY
    assert wallet.ledger_account.is_system is False
    assert wallet.currency == "INR"

    assert wallet.ledger_account.wallet == wallet


@pytest.mark.django_db
def test_provision_wallet_rejects_duplicate(user):
    provision_wallet(user=user)

    with pytest.raises(ValueError, match="already has a wallet"):
        provision_wallet(user=user)

    assert Wallet.objects.filter(user=user).count() == 1
    assert LedgerAccount.objects.count() == 1


@pytest.mark.django_db
def test_provision_wallet_rolls_back_on_failure(user):
    with patch(
        "apps.wallets.services.Wallet.objects.create",
        side_effect=RuntimeError("Simulated wallet creation failure"),
    ):
        with pytest.raises(RuntimeError):
            provision_wallet(user=user)

    assert Wallet.objects.count() == 0
    assert LedgerAccount.objects.count() == 0