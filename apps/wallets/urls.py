from django.urls import path

from apps.wallets.views import MyWalletView


app_name = "wallets"

urlpatterns = [
    path("me/", MyWalletView.as_view(), name="my-wallet"),
]