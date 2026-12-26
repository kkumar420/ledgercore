from django.urls import path

from apps.payments.views import (
    TransactionHistoryView,
    TransferCreateView,
    WithdrawalCreateView,
    DepositCreateView,
    PaymentReversalView,
)


app_name = "payments"

urlpatterns = [
    # Transaction history
    path(
        "history/",
        TransactionHistoryView.as_view(),
        name="transaction-history",
    ),

    # Payment creation
    path(
        "transfers/",
        TransferCreateView.as_view(),
        name="transfer-create",
    ),
    path(
        "withdrawals/",
        WithdrawalCreateView.as_view(),
        name="withdrawal-create",
    ),
    path(
        "deposits/",
        DepositCreateView.as_view(),
        name="deposit-create",
    ),
    path(
        "<uuid:payment_id>/reverse/",
        PaymentReversalView.as_view(),
        name="payment-reversal",
    ),
]