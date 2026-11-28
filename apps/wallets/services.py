import uuid

from django.db import transaction

from apps.ledger.models import LedgerAccount
from apps.wallets.models import Wallet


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