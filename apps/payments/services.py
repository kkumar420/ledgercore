from decimal import Decimal
import hashlib
import json

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.ledger.models import JournalEntry, JournalTransaction, LedgerAccount
from apps.ledger.services import post_journal_transaction, get_account_balance
from apps.wallets.models import Wallet
from apps.wallets.services import get_wallet_balance
from apps.payments.models import Payment, IdempotencyRecord


def _validate_idempotency_key(key):
    if not isinstance(key, str):
        raise TypeError("Idempotency key must be a string.")

    key = key.strip()

    if not key:
        raise ValueError("Idempotency key cannot be empty.")

    if len(key) > 128:
        raise ValueError("Idempotency key cannot exceed 128 characters.")

    return key


def _generate_request_hash(
    *,
    operation,
    amount,
    currency,
    source_wallet_id=None,
    destination_wallet_id=None,
):
    payload = {
        "operation": operation,
        "amount": format(amount, ".2f"),
        "currency": currency,
        "source_wallet_id": (
            str(source_wallet_id) if source_wallet_id else None
        ),
        "destination_wallet_id": (
            str(destination_wallet_id) if destination_wallet_id else None
        ),
    }

    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
    )

    return hashlib.sha256(serialized.encode()).hexdigest()


def _reserve_idempotency_record(
    *,
    initiated_by,
    idempotency_key,
    operation,
    amount,
    currency,
    source_wallet_id=None,
    destination_wallet_id=None,
):
    key = _validate_idempotency_key(idempotency_key)

    request_hash = _generate_request_hash(
        operation=operation,
        amount=amount,
        currency=currency,
        source_wallet_id=source_wallet_id,
        destination_wallet_id=destination_wallet_id,
    )

    record, created = IdempotencyRecord.objects.get_or_create(
        initiated_by=initiated_by,
        key=key,
        defaults={
            "request_hash": request_hash,
        },
    )

    if not created:
        if record.request_hash != request_hash:
            raise ValueError(
                "This idempotency key has already been used "
                "for a different request."
            )

        if record.payment_id is None:
            raise RuntimeError(
                "Idempotency record exists without an associated payment."
            )

        return record, record.payment

    return record, None

@transaction.atomic
def process_transfer(
    *,
    initiated_by,
    source_wallet,
    destination_wallet,
    amount,
    idempotency_key,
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


    record, existing_payment = _reserve_idempotency_record(
        initiated_by=initiated_by,
        idempotency_key=idempotency_key,
        operation=Payment.PaymentType.TRANSFER,
        amount=amount,
        currency=source_account.currency,
        source_wallet_id=source_wallet.pk,
        destination_wallet_id=destination_wallet.pk,
    )

    if existing_payment is not None:
        return existing_payment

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

    record.payment = payment
    record.save(update_fields=["payment"])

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
def process_deposit(*, initiated_by, destination_wallet, amount, idempotency_key):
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

    record, existing_payment = _reserve_idempotency_record(
        initiated_by=initiated_by,
        idempotency_key=idempotency_key,
        operation=Payment.PaymentType.DEPOSIT,
        amount=amount,
        currency=customer_account.currency,
        destination_wallet_id=wallet.pk,
    )

    if existing_payment is not None:
        return existing_payment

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

    record.payment = payment
    record.save(update_fields=["payment"])

    return payment


@transaction.atomic
def process_withdrawal(*, initiated_by, source_wallet, amount, idempotency_key):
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

    record, existing_payment = _reserve_idempotency_record(
        initiated_by=initiated_by,
        idempotency_key=idempotency_key,
        operation=Payment.PaymentType.WITHDRAWAL,
        amount=amount,
        currency=customer_account.currency,
        source_wallet_id=wallet.pk,
    )

    if existing_payment is not None:
        return existing_payment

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

    record.payment = payment
    record.save(update_fields=["payment"])

    return payment


@transaction.atomic
def reverse_payment(*, initiated_by, payment_id, reason):
    # 1. Validate authorisation.
    if not initiated_by.is_active or not initiated_by.is_staff:
        raise PermissionError(
            "Only active staff members can reverse payments."
        )

    if not isinstance(reason, str):
        raise TypeError("Reversal reason must be a string.")

    reason = reason.strip()

    if not reason:
        raise ValueError("A reversal reason is required.")

    # 2. Retrieve and lock the payment.
    try:
        payment = Payment.objects.select_for_update().get(
            pk=payment_id
        )
    except Payment.DoesNotExist:
        raise ValueError("Payment does not exist.")

    if payment.status != Payment.Status.COMPLETED:
        raise ValueError("Only completed payments can be reversed.")

    # 3. Retrieve and lock the original journal transaction.
    try:
        original_journal = JournalTransaction.objects.select_for_update().get(
            payment=payment,
            kind=JournalTransaction.Kind.ORIGINAL,
        )
    except JournalTransaction.DoesNotExist:
        raise ValueError(
            "The original journal transaction does not exist."
        )

    if original_journal.status != JournalTransaction.Status.POSTED:
        raise ValueError(
            "The original journal transaction is not posted."
        )

    if JournalTransaction.objects.filter(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
    ).exists():
        raise ValueError("This payment has already been reversed.")

    # 4. Lock the wallets involved in this payment.
    wallet_ids = {
        wallet_id
        for wallet_id in (
            payment.source_wallet_id,
            payment.destination_wallet_id,
        )
        if wallet_id is not None
    }

    locked_wallets = list(
        Wallet.objects.select_for_update()
        .filter(pk__in=wallet_ids)
        .order_by("pk")
    )

    if len(locked_wallets) != len(wallet_ids):
        raise ValueError("One or more payment wallets do not exist.")

    # 5. Retrieve the original journal entries.
    original_entries = list(
        JournalEntry.objects.filter(
            journal_transaction=original_journal,
        ).order_by("ledger_account_id", "pk")
    )

    if len(original_entries) < 2:
        raise ValueError(
            "The original journal transaction has invalid entries."
        )

    # 6. Lock every ledger account involved.
    account_ids = {
        entry.ledger_account_id for entry in original_entries
    }

    locked_accounts = list(
        LedgerAccount.objects.select_for_update()
        .filter(pk__in=account_ids)
        .order_by("pk")
    )

    if len(locked_accounts) != len(account_ids):
        raise ValueError("One or more ledger accounts do not exist.")

    accounts_by_id = {
        account.pk: account for account in locked_accounts
    }

    # 7. Prepare the compensating entries.
    reversal_entries = []

    reversal_totals = {
        account_id: {
            "debits": Decimal("0.00"),
            "credits": Decimal("0.00"),
        }
        for account_id in account_ids
    }

    for entry in original_entries:
        if entry.entry_type == JournalEntry.EntryType.DEBIT:
            reversal_type = JournalEntry.EntryType.CREDIT
            reversal_totals[entry.ledger_account_id]["credits"] += (
                entry.amount
            )
        else:
            reversal_type = JournalEntry.EntryType.DEBIT
            reversal_totals[entry.ledger_account_id]["debits"] += (
                entry.amount
            )

        reversal_entries.append(
            JournalEntry(
                ledger_account_id=entry.ledger_account_id,
                entry_type=reversal_type,
                amount=entry.amount,
            )
        )

    # 8. Check that the reversal won't create negative normal balances.
    for account_id, totals in reversal_totals.items():
        account = accounts_by_id[account_id]

        current_balance = get_account_balance(account=account)

        if account.account_type in (
            LedgerAccount.AccountType.ASSET,
            LedgerAccount.AccountType.EXPENSE,
        ):
            balance_change = totals["debits"] - totals["credits"]
        else:
            balance_change = totals["credits"] - totals["debits"]

        projected_balance = current_balance + balance_change

        if projected_balance < 0:
            raise ValueError(
                f"Reversal would make ledger account "
                f"{account.account_code} negative."
            )

    # 9. Create a new reversal journal transaction.
    reversal_journal = JournalTransaction.objects.create(
        payment=payment,
        kind=JournalTransaction.Kind.REVERSAL,
        status=JournalTransaction.Status.DRAFT,
        reverses=original_journal,
    )

    # 10. Attach the entries to the reversal transaction.
    for entry in reversal_entries:
        entry.journal_transaction = reversal_journal
        entry.ledger_account = accounts_by_id[
            entry.ledger_account_id
        ]

    JournalEntry.objects.bulk_create(reversal_entries)

    # 11. Mark the reversal journal as posted.
    reversal_journal.status = JournalTransaction.Status.POSTED
    reversal_journal.posted_at = timezone.now()

    reversal_journal.save(
        update_fields=["status", "posted_at"]
    )

    # 12. Update the original payment's reversal information.
    payment.status = Payment.Status.REVERSED
    payment.reversed_by = initiated_by
    payment.reversal_reason = reason
    payment.reversed_at = timezone.now()

    payment.save(
        update_fields=[
            "status",
            "reversed_by",
            "reversal_reason",
            "reversed_at",
            "updated_at",
        ]
    )

    return payment


def get_user_transaction_history(*, user):
    """
    Return all payments involving the user's wallet.

    Results are ordered from newest to oldest.
    """

    if user is None or not user.is_authenticated:
        raise PermissionError(
            "Authentication is required to view transaction history."
        )

    return (
        Payment.objects.filter(
            Q(source_wallet__user_id=user.pk)
            | Q(destination_wallet__user_id=user.pk)
        )
        .select_related(
            "source_wallet",
            "destination_wallet",
            "initiated_by",
            "reversed_by",
        )
        .order_by("-created_at", "-pk")
    )