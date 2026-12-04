import uuid

from django.db import models


class LedgerAccount(models.Model):

    class AccountType(models.TextChoices):
        ASSET = "ASSET", "Asset"
        LIABILITY = "LIABILITY", "Liability"
        EQUITY = "EQUITY", "Equity"
        INCOME = "INCOME", "Income"
        EXPENSE = "EXPENSE", "Expense"

    class Currency(models.TextChoices):
        INR = "INR", "Indian Rupee"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        DISABLED = "DISABLED", "Disabled"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    account_code = models.CharField(
        max_length=32,
        unique=True,
    )

    name = models.CharField(max_length=128)

    account_type = models.CharField(
        max_length=10,
        choices=AccountType.choices,
    )

    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
        default=Currency.INR,
    )

    is_system = models.BooleanField(default=False)

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.ACTIVE,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["account_code"]

    def __str__(self):
        return f"{self.account_code} - {self.name}"


def generate_journal_reference():
    return f"JRN-{uuid.uuid4().hex[:16].upper()}"


class JournalTransaction(models.Model):

    class Kind(models.TextChoices):
        ORIGINAL = "ORIGINAL", "Original"
        REVERSAL = "REVERSAL", "Reversal"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        POSTED = "POSTED", "Posted"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    payment = models.ForeignKey(
        "payments.Payment",
        on_delete=models.PROTECT,
        related_name="journal_transactions",
    )

    reference = models.CharField(
        max_length=21,
        unique=True,
        default=generate_journal_reference,
    )

    kind = models.CharField(
        max_length=10,
        choices=Kind.choices,
        default=Kind.ORIGINAL,
    )

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.DRAFT,
    )

    reverses = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversal",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

        constraints = [
            models.UniqueConstraint(
                fields=["payment", "kind"],
                name="unique_payment_journal_kind",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="ORIGINAL",
                        reverses__isnull=True,
                    )
                    | models.Q(
                        kind="REVERSAL",
                        reverses__isnull=False,
                    )
                ),
                name="journal_reversal_reference_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="DRAFT",
                        posted_at__isnull=True,
                    )
                    | models.Q(
                        status="POSTED",
                        posted_at__isnull=False,
                    )
                ),
                name="journal_posting_timestamp_valid",
            ),
        ]

    def __str__(self):
        return self.reference



class JournalEntry(models.Model):

    class EntryType(models.TextChoices):
        DEBIT = "DEBIT", "Debit"
        CREDIT = "CREDIT", "Credit"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    journal_transaction = models.ForeignKey(
        JournalTransaction,
        on_delete=models.PROTECT,
        related_name="entries",
    )

    ledger_account = models.ForeignKey(
        LedgerAccount,
        on_delete=models.PROTECT,
        related_name="entries",
    )

    entry_type = models.CharField(
        max_length=6,
        choices=EntryType.choices,
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="journal_entry_amount_positive",
            ),
        ]

    def __str__(self):
        return (
            f"{self.entry_type} {self.amount} "
            f"- {self.ledger_account.account_code}"
        )