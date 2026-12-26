from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, NotFound
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.payments.services import get_user_transaction_history, reverse_payment

from django.shortcuts import get_object_or_404

from apps.wallets.models import Wallet

from apps.payments.models import Payment
from apps.payments.serializers import (
    TransactionHistorySerializer,
    TransferRequestSerializer,
    WithdrawalRequestSerializer,
    DepositRequestSerializer,
    PaymentReversalRequestSerializer,
)
from apps.payments.services import (
    get_user_transaction_history,
    process_transfer,
    process_withdrawal,
    process_deposit,
)

class TransactionHistoryPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class TransactionHistoryView(ListAPIView):
    serializer_class = TransactionHistorySerializer
    permission_classes = [IsAuthenticated]
    pagination_class = TransactionHistoryPagination

    def get_queryset(self):
        return get_user_transaction_history(
            user=self.request.user
        )

def _get_idempotency_key(request):
    key = request.headers.get("Idempotency-Key")

    if key is None:
        raise serializers.ValidationError({
            "Idempotency-Key": "This header is required."
        })

    return key


class TransferCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = TransferRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        idempotency_key = _get_idempotency_key(request)

        source_wallet = get_object_or_404(
            Wallet,
            user=request.user,
        )

        destination_wallet = get_object_or_404(
            Wallet,
            pk=serializer.validated_data["destination_wallet_id"],
        )

        try:
            payment = process_transfer(
                initiated_by=request.user,
                source_wallet=source_wallet,
                destination_wallet=destination_wallet,
                amount=serializer.validated_data["amount"],
                idempotency_key=idempotency_key,
            )
        except PermissionError as exc:
            raise PermissionDenied(str(exc))
        except ValueError as exc:
            raise serializers.ValidationError({"detail": str(exc)})

        return Response(
            TransactionHistorySerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


class WithdrawalCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = WithdrawalRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        idempotency_key = _get_idempotency_key(request)

        source_wallet = get_object_or_404(
            Wallet,
            user=request.user,
        )

        try:
            payment = process_withdrawal(
                initiated_by=request.user,
                source_wallet=source_wallet,
                amount=serializer.validated_data["amount"],
                idempotency_key=idempotency_key,
            )
        except PermissionError as exc:
            raise PermissionDenied(str(exc))
        except ValueError as exc:
            raise serializers.ValidationError({"detail": str(exc)})

        return Response(
            TransactionHistorySerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


class DepositCreateView(APIView):
    permission_classes = [IsAuthenticated, IsAdminUser]

    def post(self, request):
        serializer = DepositRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        idempotency_key = _get_idempotency_key(request)

        destination_wallet = get_object_or_404(
            Wallet,
            pk=serializer.validated_data["destination_wallet_id"],
        )

        try:
            payment = process_deposit(
                initiated_by=request.user,
                destination_wallet=destination_wallet,
                amount=serializer.validated_data["amount"],
                idempotency_key=idempotency_key,
            )
        except PermissionError as exc:
            raise PermissionDenied(str(exc))
        except ValueError as exc:
            raise serializers.ValidationError({"detail": str(exc)})

        return Response(
            TransactionHistorySerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


class PaymentReversalView(APIView):
    permission_classes = [IsAuthenticated, IsAdminUser]

    def post(self, request, payment_id):
        serializer = PaymentReversalRequestSerializer(
            data=request.data
        )
        serializer.is_valid(raise_exception=True)

        try:
            payment = reverse_payment(
                initiated_by=request.user,
                payment_id=payment_id,
                reason=serializer.validated_data["reason"],
            )

        except Payment.DoesNotExist as exc:
            raise NotFound("Payment does not exist.") from exc

        except PermissionError as exc:
            raise PermissionDenied(str(exc))

        except ValueError as exc:
            raise serializers.ValidationError({
                "detail": str(exc)
            })

        return Response(
            TransactionHistorySerializer(payment).data,
            status=status.HTTP_200_OK,
        )