from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.ledger.models import (
    JournalEntry,
    JournalTransaction,
    LedgerAccount,
)
from apps.payments.models import Payment


@transaction.atomic
def post_journal_transaction(*, payment_id, entries):
    """
    Create and post a balanced journal transaction for a payment.

    Each entry must contain:
        - ledger_account_id
        - entry_type
        - amount

    All monetary amounts must be Decimal instances.
    """

    # 1. Lock the payment row.
    try:
        payment = Payment.objects.select_for_update().get(
            pk=payment_id
        )
    except Payment.DoesNotExist:
        raise ValueError("Payment does not exist.")

    # 2. Only pending payments can be posted.
    if payment.status != Payment.Status.PENDING:
        raise ValueError("Only pending payments can be posted.")

    # 3. Prevent duplicate original journal transactions.
    if payment.journal_transactions.filter(
        kind=JournalTransaction.Kind.ORIGINAL
    ).exists():
        raise ValueError("Payment already has an original journal.")

    entries = list(entries)

    if len(entries) < 2:
        raise ValueError("A journal must contain at least two entries.")

    # 4. Validate the entry data.
    account_ids = []

    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each journal entry must be a dictionary.")

        if not {
            "ledger_account_id",
            "entry_type",
            "amount",
        }.issubset(entry):
            raise ValueError("Journal entry is missing required fields.")

        amount = entry["amount"]

        if not isinstance(amount, Decimal):
            raise TypeError("Journal entry amounts must use Decimal.")

        if not amount.is_finite() or amount <= 0:
            raise ValueError("Journal entry amounts must be positive and finite.")

        if amount != amount.quantize(Decimal("0.01")):
            raise ValueError("Journal entry amounts cannot exceed two decimal places.")

        if entry["entry_type"] not in (
            JournalEntry.EntryType.DEBIT,
            JournalEntry.EntryType.CREDIT,
        ):
            raise ValueError("Invalid journal entry type.")

        account_ids.append(entry["ledger_account_id"])

    if len(set(account_ids)) < 2:
        raise ValueError("A journal must affect at least two distinct accounts.")

    # 5. Lock ledger accounts in a consistent order.
    accounts = {
        account.pk: account
        for account in LedgerAccount.objects.select_for_update()
        .filter(pk__in=set(account_ids))
        .order_by("pk")
    }

    if len(accounts) != len(set(account_ids)):
        raise ValueError("One or more ledger accounts do not exist.")

    # 6. Calculate debit and credit totals.
    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")

    for entry in entries:
        account = accounts[entry["ledger_account_id"]]

        if account.status != LedgerAccount.Status.ACTIVE:
            raise ValueError(
                f"Ledger account {account.account_code} is disabled."
            )

        if account.currency != payment.currency:
            raise ValueError(
                "All ledger accounts must use the payment currency."
            )

        if entry["entry_type"] == JournalEntry.EntryType.DEBIT:
            total_debits += entry["amount"]
        else:
            total_credits += entry["amount"]

    # 7. Enforce the double-entry invariant.
    if total_debits != total_credits:
        raise ValueError(
            f"Unbalanced journal: debits={total_debits}, "
            f"credits={total_credits}."
        )

    if total_debits != payment.amount:
        raise ValueError(
            "Journal totals must equal the payment amount."
        )

    # 8. Create a draft JournalTransaction.
    journal = JournalTransaction.objects.create(
        payment=payment,
        kind=JournalTransaction.Kind.ORIGINAL,
        status=JournalTransaction.Status.DRAFT,
    )

    # 9. Create the individual JournalEntries.
    journal_entries = [
        JournalEntry(
            journal_transaction=journal,
            ledger_account=accounts[entry["ledger_account_id"]],
            entry_type=entry["entry_type"],
            amount=entry["amount"],
        )
        for entry in entries
    ]

    JournalEntry.objects.bulk_create(journal_entries)

    # 10. Mark the journal as posted.
    now = timezone.now()

    journal.status = JournalTransaction.Status.POSTED
    journal.posted_at = now

    journal.save(update_fields=["status", "posted_at"])

    # 11. Complete the payment.
    payment.status = Payment.Status.COMPLETED
    payment.completed_at = now

    payment.save(
        update_fields=["status", "completed_at", "updated_at"]
    )

    return journal


def get_account_balance(*, account: LedgerAccount) -> Decimal:
    """
    Calculate an account's balance from its posted journal entries.

    Asset and Expense accounts:
        Debits - Credits

    Liability, Equity and Income accounts:
        Credits - Debits
    """

    totals = JournalEntry.objects.filter(
        ledger_account=account,
        journal_transaction__status=JournalTransaction.Status.POSTED,
    ).aggregate(
        total_debits=Sum(
            "amount",
            filter=Q(entry_type=JournalEntry.EntryType.DEBIT),
        ),
        total_credits=Sum(
            "amount",
            filter=Q(entry_type=JournalEntry.EntryType.CREDIT),
        ),
    )

    total_debits = totals["total_debits"] or Decimal("0.00")
    total_credits = totals["total_credits"] or Decimal("0.00")

    if account.account_type in (
        LedgerAccount.AccountType.ASSET,
        LedgerAccount.AccountType.EXPENSE,
    ):
        return total_debits - total_credits

    if account.account_type in (
        LedgerAccount.AccountType.LIABILITY,
        LedgerAccount.AccountType.EQUITY,
        LedgerAccount.AccountType.INCOME,
    ):
        return total_credits - total_debits

    raise ValueError(f"Unsupported account type: {account.account_type}")