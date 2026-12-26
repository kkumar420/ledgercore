from django.shortcuts import get_object_or_404

from rest_framework.generics import RetrieveAPIView
from rest_framework.permissions import IsAuthenticated

from apps.wallets.models import Wallet
from apps.wallets.serializers import WalletSerializer


class MyWalletView(RetrieveAPIView):
    serializer_class = WalletSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return get_object_or_404(
            Wallet.objects.select_related("ledger_account"),
            user=self.request.user,
        )