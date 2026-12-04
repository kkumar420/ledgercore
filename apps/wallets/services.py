import uuid

from django.db import transaction

from apps.ledger.models import LedgerAccount
from apps.wallets.models import Wallet
from apps.ledger.services import get_account_balance
from decimal import Decimal


@transaction.atomic
def provision_wallet(*, user):
    """
    Create a customer's ledger account and wallet atomically.
    """

    if Wallet.objects.filter(user=user).exists():
        raise ValueError("User already has a wallet.")

    account_id = uuid.uuid4()

    ledger_account = LedgerAccount.objects.create(
        id=account_id,
        account_code=f"WAL-{account_id.hex[:28].upper()}",
        name="Customer Wallet",
        account_type=LedgerAccount.AccountType.LIABILITY,
        currency=LedgerAccount.Currency.INR,
        is_system=False,
    )

    wallet = Wallet.objects.create(
        user=user,
        ledger_account=ledger_account,
    )

    return wallet


def get_wallet_balance(*, wallet: Wallet) -> Decimal:
    """
    Calculate a customer's wallet balance using its ledger account.
    """

    account = wallet.ledger_account

    if account.is_system or account.account_type != LedgerAccount.AccountType.LIABILITY:
        raise ValueError("Wallet must be backed by a customer liability account.")

    return get_account_balance(account=account)