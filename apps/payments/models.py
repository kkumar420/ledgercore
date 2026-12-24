import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


def generate_payment_reference():
    return f"PAY-{uuid.uuid4().hex[:16].upper()}"


class Payment(models.Model):

    class PaymentType(models.TextChoices):
        DEPOSIT = "DEPOSIT", "Deposit"
        WITHDRAWAL = "WITHDRAWAL", "Withdrawal"
        TRANSFER = "TRANSFER", "Transfer"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"
        REVERSED = "REVERSED", "Reversed"

    class Currency(models.TextChoices):
        INR = "INR", "Indian Rupee"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    reference = models.CharField(
        max_length=20,
        unique=True,
        default=generate_payment_reference,
    )

    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="payments",
    )

    payment_type = models.CharField(
        max_length=10,
        choices=PaymentType.choices,
    )

    source_wallet = models.ForeignKey(
        "wallets.Wallet",
        on_delete=models.PROTECT,
        related_name="outgoing_payments",
        null=True,
        blank=True,
    )

    destination_wallet = models.ForeignKey(
        "wallets.Wallet",
        on_delete=models.PROTECT,
        related_name="incoming_payments",
        null=True,
        blank=True,
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
        default=Currency.INR,
    )

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reversed_payments",
        null=True,
        blank=True,
    )

    reversal_reason = models.TextField(
        blank=True,
        default="",
    )

    reversed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name="payment_amount_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        payment_type="DEPOSIT",
                        source_wallet__isnull=True,
                        destination_wallet__isnull=False,
                    )
                    | Q(
                        payment_type="WITHDRAWAL",
                        source_wallet__isnull=False,
                        destination_wallet__isnull=True,
                    )
                    | (
                        Q(
                            payment_type="TRANSFER",
                            source_wallet__isnull=False,
                            destination_wallet__isnull=False,
                        )
                        & ~Q(source_wallet=F("destination_wallet"))
                    )
                ),
                name="payment_wallets_match_type",
            ),
        ]

    def __str__(self):
        return f"{self.reference} - {self.payment_type}"



class IdempotencyRecord(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="idempotency_records",
    )

    key = models.CharField(max_length=128)

    request_hash = models.CharField(max_length=64)

    payment = models.OneToOneField(
        Payment,
        on_delete=models.PROTECT,
        related_name="idempotency_record",
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["initiated_by", "key"],
                name="uniq_idem_user_key",
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.initiated_by_id} - {self.key}"