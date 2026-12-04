from decimal import Decimal

from django.db import transaction

from apps.ledger.models import JournalEntry, LedgerAccount
from apps.ledger.services import post_journal_transaction, get_account_balance
from apps.wallets.models import Wallet
from apps.wallets.services import get_wallet_balance
from apps.payments.models import Payment


@transaction.atomic
def process_transfer(
    *,
    initiated_by,
    source_wallet,
    destination_wallet,
    amount,
):
    """
    Process a peer-to-peer wallet transfer.

    The sender and recipient wallets are locked before checking
    the sender's balance.

    Payment creation and journal posting happen atomically.
    """

    # 1. Validate the request amount.
    if not isinstance(amount, Decimal):
        raise TypeError("Transfer amount must be a Decimal.")

    if not amount.is_finite() or amount <= 0:
        raise ValueError("Transfer amount must be positive and finite.")

    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Transfer amount cannot exceed two decimal places.")

    # 2. Prevent self-transfers.
    if source_wallet.pk == destination_wallet.pk:
        raise ValueError("Cannot transfer money to the same wallet.")

    # 3. Lock both wallets in a consistent order.
    wallet_ids = {source_wallet.pk, destination_wallet.pk}

    locked_wallets = {
        wallet.pk: wallet
        for wallet in Wallet.objects.select_for_update()
        .filter(pk__in=wallet_ids)
        .order_by("pk")
    }

    if len(locked_wallets) != 2:
        raise ValueError("One or both wallets do not exist.")

    source_wallet = locked_wallets[source_wallet.pk]
    destination_wallet = locked_wallets[destination_wallet.pk]

    # 4. Validate the initiating user.
    if not initiated_by.is_active:
        raise ValueError("Inactive users cannot initiate transfers.")

    if source_wallet.user_id != initiated_by.pk:
        raise PermissionError("You do not own the source wallet.")

    # 5. Check wallet statuses.
    if source_wallet.status != Wallet.Status.ACTIVE:
        raise ValueError("Source wallet is not active.")

    if destination_wallet.status != Wallet.Status.ACTIVE:
        raise ValueError("Destination wallet is not active.")

    # 6. Validate the associated ledger accounts.
    source_account = source_wallet.ledger_account
    destination_account = destination_wallet.ledger_account

    for account in (source_account, destination_account):
        if (
            account.is_system
            or account.account_type != LedgerAccount.AccountType.LIABILITY
        ):
            raise ValueError(
                "Transfers must involve customer liability accounts."
            )

    if source_wallet.currency != destination_wallet.currency:
        raise ValueError("Wallet currencies do not match.")

    # 7. Check the sender's available balance.
    available_balance = get_wallet_balance(wallet=source_wallet)

    if available_balance < amount:
        raise ValueError("Insufficient wallet balance.")

    # 8. Create the Payment record.
    payment = Payment.objects.create(
        initiated_by=initiated_by,
        payment_type=Payment.PaymentType.TRANSFER,
        source_wallet=source_wallet,
        destination_wallet=destination_wallet,
        amount=amount,
        currency=source_wallet.currency,
        status=Payment.Status.PENDING,
    )

    # 9. Construct the corresponding journal entries.
    entries = [
        {
            "ledger_account_id": source_account.pk,
            "entry_type": JournalEntry.EntryType.DEBIT,
            "amount": amount,
        },
        {
            "ledger_account_id": destination_account.pk,
            "entry_type": JournalEntry.EntryType.CREDIT,
            "amount": amount,
        },
    ]

    # 10. Post the journal and complete the Payment.
    post_journal_transaction(
        payment_id=payment.pk,
        entries=entries,
    )

    payment.refresh_from_db()

    return payment



SETTLEMENT_CLEARING_ACCOUNT_CODE = "SYS-CLR-INR"

def _validate_amount(amount):
    if not isinstance(amount, Decimal):
        raise TypeError("Amount must be a Decimal.")

    if not amount.is_finite() or amount <= 0:
        raise ValueError("Amount must be positive and finite.")

    if amount > Decimal("9999999999.99"):
        raise ValueError("Amount exceeds the supported limit.")

    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Amount cannot exceed two decimal places.")


def _get_locked_wallet(wallet_id):
    try:
        return Wallet.objects.select_for_update().get(pk=wallet_id)
    except Wallet.DoesNotExist:
        raise ValueError("Wallet does not exist.")


def _get_locked_accounts(*account_ids):
    account_ids = set(account_ids)

    accounts = {
        account.pk: account
        for account in LedgerAccount.objects.select_for_update()
        .filter(pk__in=account_ids)
        .order_by("pk")
    }

    if len(accounts) != len(account_ids):
        raise ValueError("One or more ledger accounts do not exist.")

    return accounts


def _get_settlement_clearing_account():
    try:
        return LedgerAccount.objects.get(
            account_code=SETTLEMENT_CLEARING_ACCOUNT_CODE
        )
    except LedgerAccount.DoesNotExist:
        raise ValueError("Settlement clearing account is not configured.")


def _validate_customer_account(account):
    if account.is_system:
        raise ValueError("Customer wallet cannot use a system account.")

    if account.account_type != LedgerAccount.AccountType.LIABILITY:
        raise ValueError("Customer wallet must use a liability account.")

    if account.status != LedgerAccount.Status.ACTIVE:
        raise ValueError("Customer ledger account is disabled.")

    if account.currency != Payment.Currency.INR:
        raise ValueError("Unsupported wallet currency.")


def _validate_clearing_account(account):
    if not account.is_system:
        raise ValueError("Settlement clearing must be a system account.")

    if account.account_type != LedgerAccount.AccountType.ASSET:
        raise ValueError("Settlement clearing must be an asset account.")

    if account.currency != Payment.Currency.INR:
        raise ValueError("Settlement clearing must use INR.")

    if account.status != LedgerAccount.Status.ACTIVE:
        raise ValueError("Settlement clearing account is disabled.")


@transaction.atomic
def process_deposit(*, initiated_by, destination_wallet, amount):
    """
    Process an administratively initiated simulated deposit.
    """

    _validate_amount(amount)

    if not initiated_by.is_active or not initiated_by.is_staff:
        raise PermissionError("Only active staff members can initiate deposits.")

    # Lock the destination wallet.
    wallet = _get_locked_wallet(destination_wallet.pk)

    if wallet.status != Wallet.Status.ACTIVE:
        raise ValueError("Destination wallet is not active.")

    # Retrieve and lock both accounting accounts.
    clearing = _get_settlement_clearing_account()

    accounts = _get_locked_accounts(
        wallet.ledger_account_id,
        clearing.pk,
    )

    customer_account = accounts[wallet.ledger_account_id]
    clearing_account = accounts[clearing.pk]

    _validate_customer_account(customer_account)
    _validate_clearing_account(clearing_account)

    # Create the payment.
    payment = Payment.objects.create(
        initiated_by=initiated_by,
        payment_type=Payment.PaymentType.DEPOSIT,
        destination_wallet=wallet,
        amount=amount,
        currency=customer_account.currency,
        status=Payment.Status.PENDING,
    )

    # Debit clearing, credit customer's wallet.
    entries = [
        {
            "ledger_account_id": clearing_account.pk,
            "entry_type": JournalEntry.EntryType.DEBIT,
            "amount": amount,
        },
        {
            "ledger_account_id": customer_account.pk,
            "entry_type": JournalEntry.EntryType.CREDIT,
            "amount": amount,
        },
    ]

    post_journal_transaction(
        payment_id=payment.pk,
        entries=entries,
    )

    payment.refresh_from_db()

    return payment


@transaction.atomic
def process_withdrawal(*, initiated_by, source_wallet, amount):
    """
    Process a simulated withdrawal from a customer's wallet.
    """

    _validate_amount(amount)

    if not initiated_by.is_active:
        raise PermissionError("Inactive users cannot withdraw money.")

    # Lock the source wallet.
    wallet = _get_locked_wallet(source_wallet.pk)

    if wallet.user_id != initiated_by.pk:
        raise PermissionError("You do not own this wallet.")

    if wallet.status != Wallet.Status.ACTIVE:
        raise ValueError("Source wallet is not active.")

    # Retrieve and lock both accounting accounts.
    clearing = _get_settlement_clearing_account()

    accounts = _get_locked_accounts(
        wallet.ledger_account_id,
        clearing.pk,
    )

    customer_account = accounts[wallet.ledger_account_id]
    clearing_account = accounts[clearing.pk]

    _validate_customer_account(customer_account)
    _validate_clearing_account(clearing_account)

    # Check the customer's available balance.
    wallet_balance = get_account_balance(
        account=customer_account
    )

    if wallet_balance < amount:
        raise ValueError("Insufficient wallet balance.")

    # Ensure the simulated settlement account has sufficient funds.
    clearing_balance = get_account_balance(
        account=clearing_account
    )

    if clearing_balance < amount:
        raise ValueError("Insufficient settlement funds.")

    # Create the payment.
    payment = Payment.objects.create(
        initiated_by=initiated_by,
        payment_type=Payment.PaymentType.WITHDRAWAL,
        source_wallet=wallet,
        amount=amount,
        currency=customer_account.currency,
        status=Payment.Status.PENDING,
    )

    # Debit customer's wallet, credit clearing.
    entries = [
        {
            "ledger_account_id": customer_account.pk,
            "entry_type": JournalEntry.EntryType.DEBIT,
            "amount": amount,
        },
        {
            "ledger_account_id": clearing_account.pk,
            "entry_type": JournalEntry.EntryType.CREDIT,
            "amount": amount,
        },
    ]

    post_journal_transaction(
        payment_id=payment.pk,
        entries=entries,
    )

    payment.refresh_from_db()

    return payment


