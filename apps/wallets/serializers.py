from rest_framework import serializers

from apps.wallets.models import Wallet
from apps.wallets.services import get_wallet_balance


class WalletSerializer(serializers.ModelSerializer):
    currency = serializers.CharField(
        source="ledger_account.currency",
        read_only=True,
    )

    balance = serializers.SerializerMethodField()

    class Meta:
        model = Wallet

        fields = [
            "id",
            "currency",
            "status",
            "balance",
            "created_at",
            "updated_at",
        ]

        read_only_fields = fields

    def get_balance(self, wallet):
        balance = get_wallet_balance(wallet=wallet)
        return format(balance, ".2f")