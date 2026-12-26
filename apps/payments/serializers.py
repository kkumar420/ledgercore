from rest_framework import serializers
from decimal import Decimal

from apps.payments.models import Payment


class TransactionHistorySerializer(serializers.ModelSerializer):

    class Meta:
        model = Payment

        fields = [
            "id",
            "payment_type",
            "amount",
            "currency",
            "status",
            "source_wallet",
            "destination_wallet",
            "created_at",
            "completed_at",
            "reversed_at",
        ]

        read_only_fields = fields


class TransferRequestSerializer(serializers.Serializer):
    destination_wallet_id = serializers.UUIDField()

    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )


class WithdrawalRequestSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )


class DepositRequestSerializer(serializers.Serializer):
    destination_wallet_id = serializers.UUIDField()

    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )


class PaymentReversalRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(
        trim_whitespace=True,
        allow_blank=False,
    )