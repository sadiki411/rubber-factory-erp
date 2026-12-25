"""Manager-only reference history and two-step import. No shared workbook storage."""
import re

from django.db import IntegrityError, OperationalError
from django.utils.cache import add_never_cache_headers
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from erp.permissions import CanManageBusiness
from . import settlement
from .models import SettlementPrice


class StatementUpload(serializers.Serializer):
    files = serializers.ListField(child=serializers.FileField())
    scope = serializers.FileField(required=False)
    supply_type = serializers.ChoiceField(choices=SettlementPrice.Supply.choices, default="UNKNOWN")


class StatementConfirmation(StatementUpload):
    token = serializers.CharField(max_length=256)


class PrivatePrices(APIView):
    permission_classes = [CanManageBusiness]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response


class PriceHistory(PrivatePrices):
    @extend_schema(responses={200: dict})
    def get(self, request):
        prices = SettlementPrice.objects.select_related("batch__imported_by")
        for field in ("product_id", "batch_id", "month"):
            if field in request.query_params:
                value = request.query_params[field]
                pattern = r"20[0-9]{2}-(0[1-9]|1[0-2])" if field == "month" else r"[1-9][0-9]{0,17}"
                if not re.fullmatch(pattern, value):
                    return Response({"detail": "请检查产品、批次或账月。"}, status=400)
                prices = prices.filter(**{field: value})
        return Response({"rows": [settlement.saved_row(obj) for obj in prices]})


class PricePreview(PrivatePrices):
    parser_classes = [MultiPartParser]

    @extend_schema(request=StatementUpload, responses={200: dict})
    def post(self, request):
        return self.process(request, commit=False)

    def process(self, request, *, commit):
        form = request.data
        if (set(request.FILES) - {"files", "scope"} or set(form) - {"files", "scope", "supply_type", "token"}
                or len(form.getlist("scope")) != len(request.FILES.getlist("scope"))
                or len(form.getlist("files")) != len(request.FILES.getlist("files"))
                or len(form.getlist("token")) > 1 or len(form.getlist("supply_type")) > 1):
            return Response({"detail": "请核对所选月表、核准包和供料性质。"}, status=400)
        token = form.get("token", "")
        if commit and (not isinstance(token, str) or not token.isascii() or not 1 <= len(token) <= 256):
            return Response({"detail": "请先预览，再确认导入。"}, status=400)
        try:
            source = settlement.read_statements(
                request.FILES.getlist("files"), request.FILES.getlist("scope"),
                form.get("supply_type", "UNKNOWN"),
            )
            if commit:
                return Response(settlement.confirm(source, request.user, token))
            return Response(settlement.preview(source, request.user))
        except settlement.StatementError as error:
            return Response({"detail": str(error)}, status=400)
        except (settlement.ReviewRequired, IntegrityError, OperationalError):
            return Response({"detail": "预览已失效或数据有变，请先查看历史记录，再重新预览。"}, status=409)


class PriceConfirm(PricePreview):
    @extend_schema(request=StatementConfirmation, responses={200: dict})
    def post(self, request):
        return self.process(request, commit=True)
