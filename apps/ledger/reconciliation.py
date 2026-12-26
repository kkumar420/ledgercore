from collections import defaultdict

from django.db.models import Count, Q, Sum

from apps.ledger.models import (
    JournalEntry,
    JournalTransaction,
)
from apps.payments.models import (
    IdempotencyRecord,
    Payment,
)


def reconcile_ledger():
    """
    Audit ledger journals, payments, reversals and idempotency records.

    This function is read-only. It reports inconsistencies but does
    not modify any financial records.
    """

    issues = []

    summary = {
        "posted_journals_checked": 0,
        "draft_journals_found": 0,
        "payments_checked": 0,
        "idempotency_records_checked": 0,
    }

    def add_issue(code, message, object_id):
        issues.append({
            "code": code,
            "message": message,
            "object_id": str(object_id),
        })

    # -------------------------------------------------------------
    # 1. Verify all posted journal transactions are balanced.
    # -------------------------------------------------------------

    posted_journals = (
        JournalTransaction.objects
        .filter(status=JournalTransaction.Status.POSTED)
        .annotate(
            entry_count=Count("entries"),
            total_debits=Sum(
                "entries__amount",
                filter=Q(
                    entries__entry_type=JournalEntry.EntryType.DEBIT
                ),
            ),
            total_credits=Sum(
                "entries__amount",
                filter=Q(
                    entries__entry_type=JournalEntry.EntryType.CREDIT
                ),
            ),
        )
        .order_by("pk")
    )

    for journal in posted_journals.iterator():
        summary["posted_journals_checked"] += 1

        debit_total = journal.total_debits or 0
        credit_total = journal.total_credits or 0

        if journal.entry_count < 2:
            add_issue(
                "INSUFFICIENT_JOURNAL_ENTRIES",
                "Posted journal has fewer than two entries.",
                journal.pk,
            )

        if debit_total != credit_total:
            add_issue(
                "UNBALANCED_JOURNAL",
                f"Debits: {debit_total}, Credits: {credit_total}.",
                journal.pk,
            )

    # -------------------------------------------------------------
    # 2. Detect committed draft journal transactions.
    # -------------------------------------------------------------

    draft_journals = JournalTransaction.objects.filter(
        status=JournalTransaction.Status.DRAFT
    )

    for journal_id in draft_journals.values_list("pk", flat=True).iterator():
        summary["draft_journals_found"] += 1

        add_issue(
            "UNPOSTED_JOURNAL",
            "A draft journal transaction exists in the database.",
            journal_id,
        )

    # -------------------------------------------------------------
    # 3. Verify completed and reversed payments.
    # -------------------------------------------------------------

    relevant_payments = list(
        Payment.objects
        .filter(
            status__in=[
                Payment.Status.COMPLETED,
                Payment.Status.REVERSED,
            ]
        )
        .order_by("pk")
    )

    payment_ids = [payment.pk for payment in relevant_payments]

    journals_by_payment = defaultdict(list)

    related_journals = (
        JournalTransaction.objects
        .filter(payment_id__in=payment_ids)
        .prefetch_related("entries")
        .order_by("payment_id", "pk")
    )

    for journal in related_journals.iterator(chunk_size=500):
        journals_by_payment[journal.payment_id].append(journal)

    for payment in relevant_payments:
        summary["payments_checked"] += 1

        journals = journals_by_payment[payment.pk]

        original_journals = [
            journal for journal in journals
            if journal.kind == JournalTransaction.Kind.ORIGINAL
        ]

        reversal_journals = [
            journal for journal in journals
            if journal.kind == JournalTransaction.Kind.REVERSAL
        ]

        # Every completed/reversed payment needs exactly one original.
        if len(original_journals) != 1:
            add_issue(
                "INVALID_ORIGINAL_JOURNAL_COUNT",
                f"Expected one original journal, found "
                f"{len(original_journals)}.",
                payment.pk,
            )
            original_journal = None
        else:
            original_journal = original_journals[0]

            if original_journal.status != JournalTransaction.Status.POSTED:
                add_issue(
                    "ORIGINAL_JOURNAL_NOT_POSTED",
                    "Original journal transaction is not posted.",
                    payment.pk,
                )

        # A completed payment must not have a reversal.
        if payment.status == Payment.Status.COMPLETED:
            if reversal_journals:
                add_issue(
                    "UNEXPECTED_REVERSAL",
                    "Completed payment has a reversal journal.",
                    payment.pk,
                )

        # A reversed payment must have exactly one valid reversal.
        elif payment.status == Payment.Status.REVERSED:
            if len(reversal_journals) != 1:
                add_issue(
                    "INVALID_REVERSAL_COUNT",
                    f"Expected one reversal journal, found "
                    f"{len(reversal_journals)}.",
                    payment.pk,
                )

            if (
                payment.reversed_by_id is None
                or payment.reversed_at is None
                or not (payment.reversal_reason or "").strip()
            ):
                add_issue(
                    "INCOMPLETE_REVERSAL_AUDIT",
                    "Reversed payment is missing reversal audit information.",
                    payment.pk,
                )

            if len(reversal_journals) == 1:
                reversal = reversal_journals[0]

                if reversal.status != JournalTransaction.Status.POSTED:
                    add_issue(
                        "REVERSAL_NOT_POSTED",
                        "Reversal journal transaction is not posted.",
                        payment.pk,
                    )

                if (
                    original_journal is not None
                    and reversal.reverses_id != original_journal.pk
                ):
                    add_issue(
                        "INVALID_REVERSAL_REFERENCE",
                        "Reversal does not reference the original journal.",
                        payment.pk,
                    )

                # Compare the reversal entries against the exact
                # opposite of the original entries.
                if (
                    original_journal is not None
                    and reversal.status == JournalTransaction.Status.POSTED
                    and original_journal.status == JournalTransaction.Status.POSTED
                ):
                    opposite_type = {
                        JournalEntry.EntryType.DEBIT:
                            JournalEntry.EntryType.CREDIT,
                        JournalEntry.EntryType.CREDIT:
                            JournalEntry.EntryType.DEBIT,
                    }

                    expected_entries = sorted(
                        (
                            entry.ledger_account_id,
                            opposite_type[entry.entry_type],
                            entry.amount,
                        )
                        for entry in original_journal.entries.all()
                    )

                    actual_entries = sorted(
                        (
                            entry.ledger_account_id,
                            entry.entry_type,
                            entry.amount,
                        )
                        for entry in reversal.entries.all()
                    )

                    if actual_entries != expected_entries:
                        add_issue(
                            "INVALID_REVERSAL_ENTRIES",
                            "Reversal entries do not exactly compensate "
                            "for the original entries.",
                            payment.pk,
                        )

    # -------------------------------------------------------------
    # 4. Check that posted journals belong to completed/reversed
    #    payments.
    # -------------------------------------------------------------

    invalid_payment_journals = (
        JournalTransaction.objects
        .filter(status=JournalTransaction.Status.POSTED)
        .exclude(
            payment__status__in=[
                Payment.Status.COMPLETED,
                Payment.Status.REVERSED,
            ]
        )
        .values_list("pk", flat=True)
    )

    for journal_id in invalid_payment_journals.iterator():
        add_issue(
            "POSTED_JOURNAL_FOR_UNCOMPLETED_PAYMENT",
            "Posted journal belongs to a payment that is neither "
            "completed nor reversed.",
            journal_id,
        )

    # -------------------------------------------------------------
    # 5. Verify idempotency records.
    # -------------------------------------------------------------

    records = IdempotencyRecord.objects.select_related("payment")

    for record in records.iterator():
        summary["idempotency_records_checked"] += 1

        if record.payment_id is None:
            add_issue(
                "IDEMPOTENCY_WITHOUT_PAYMENT",
                "Idempotency record has no associated payment.",
                record.pk,
            )
            continue

        if record.payment.initiated_by_id != record.initiated_by_id:
            add_issue(
                "IDEMPOTENCY_USER_MISMATCH",
                "Idempotency record user differs from payment initiator.",
                record.pk,
            )

    # -------------------------------------------------------------
    # 6. Return reconciliation report.
    # -------------------------------------------------------------

    return {
        "ok": len(issues) == 0,
        "summary": summary,
        "issue_count": len(issues),
        "issues": issues,
    }