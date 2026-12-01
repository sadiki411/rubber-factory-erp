import hashlib
import logging
import re
import json
from hashlib import sha256
from uuid import UUID
from zipfile import BadZipFile

from django.core.files.base import ContentFile
from django.core import signing
from django.db import OperationalError, transaction
from django.db.models import Case, F, IntegerField, Q, Value, When
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from openpyxl.utils.exceptions import InvalidFileException
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from quality.models import QualityOrder

from .imports import (
    RECORD_CRITERION,
    commit_business_batch,
    create_business_error_report,
    create_business_template,
    preview_business_workbook,
)
from .cut_length_checks import build_cut_length_check, cut_length_report, CutLengthConfirmationRequired
from .mold_checks import build_mold_check, update_mold_selection
from .models import (
    BusinessImportBatch,
    BusinessRecordRevision,
    MaterialReceipt,
    OrderYieldRemainder,
    ProductInspectionCriterion,
    ProductMachineTemperature,
    ProductSpecification,
)
from .serializers import (
    BusinessOrderSerializer,
    BusinessRecordRevisionSerializer,
    MaterialReceiptSerializer,
    OrderStatusChangeSerializer,
    OrderFinalYieldSerializer,
    OrderYieldRemainderInputSerializer,
    ProductInspectionCriterionSerializer,
    ProductSpecificationSerializer,
)
from .services import (
    model_snapshot,
    order_production_requirement_status,
    production_totals_by_order,
    record_revision,
    with_order_activity,
)


logger = logging.getLogger(__name__)
SENSITIVE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|(?:^|\s)/(?:home|users|tmp|var|app)/)",
    re.IGNORECASE,
)


class BusinessPagination(PageNumberPagination):
    page_size = 30
    page_size_query_param = "page_size"
    max_page_size = 1000


class NoDeleteModelViewSet(viewsets.ModelViewSet):
    pagination_class = BusinessPagination
    http_method_names = ["get", "post", "put", "patch", "head", "options"]


class RevisionHistoryMixin:
    revision_record_type = None

    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        self.get_object()
        revisions = BusinessRecordRevision.objects.filter(
            record_type=self.revision_record_type, record_id=pk
        ).select_related("operator")
        return Response(BusinessRecordRevisionSerializer(revisions, many=True).data)


class ProductSpecificationViewSet(RevisionHistoryMixin, NoDeleteModelViewSet):
    serializer_class = ProductSpecificationSerializer
    revision_record_type = BusinessRecordRevision.RecordType.PRODUCT_SPECIFICATION

    @action(detail=True, methods=["get", "put"], url_path="machine-temperatures")
    def machine_temperatures(self, request, pk=None):
        from decimal import Decimal, InvalidOperation
        from flowcards.preparation import can_maintain, require_maintainer
        from production.models import ProductionStation

        product = self.get_object()
        if request.method == "PUT":
            require_maintainer(request.user)
            station_id = str(request.data.get("station_id", ""))
            if not station_id.isascii() or not station_id.isdecimal() or len(station_id) > 10:
                raise DRFValidationError({"station_id": "请选择生产机台。"})
            station = get_object_or_404(ProductionStation, pk=int(station_id))
            value = request.data.get("temperature_c", "")
            if value is not None:
                try:
                    decimal = Decimal(str(value))
                    if not decimal.is_finite() or not (0 < decimal <= 1000) or decimal.as_tuple().exponent < -2:
                        raise InvalidOperation
                    value = decimal
                except (InvalidOperation, ValueError):
                    raise DRFValidationError({"temperature_c": "请输入正的摄氏温度，最多两位小数。"})
                if not station.is_active:
                    raise DRFValidationError({"station_id": "已停用机台不能添加建议值。"})
            if value is None:
                product.machine_temperatures.filter(station=station).delete()
            else:
                ProductMachineTemperature.objects.update_or_create(product=product, station=station, defaults={"temperature_c": value})
        suggestions = {key: format(temp.normalize(), "f") for key, temp in product.machine_temperatures.values_list("station_id", "temperature_c")}
        stations = list(ProductionStation.objects.filter(Q(is_active=True) | Q(pk__in=list(suggestions))))
        return Response({"can_edit": can_maintain(request.user),
                         "stations": [{"id": station.id, "code": station.code, "active": station.is_active,
                                       "temperature_c": suggestions.get(station.id)} for station in stations]})

    def get_queryset(self):
        queryset = ProductSpecification.objects.select_related("mold_model")
        params = self.request.query_params
        q = str(params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(product_name__icontains=q)
                | Q(customer_product_no__icontains=q)
                | Q(specification__icontains=q)
                | Q(material__icontains=q)
                | Q(mold_model__code__icontains=q)
                | Q(mold_model__product_name__icontains=q)
                | Q(mold_no__icontains=q)
                | Q(mold_size__icontains=q)
                | Q(notes__icontains=q)
            )
        active = str(params.get("active", params.get("is_active", ""))).strip().lower()
        if active in {"1", "true", "yes"}:
            queryset = queryset.filter(is_active=True)
        elif active in {"0", "false", "no"}:
            queryset = queryset.filter(is_active=False)
        material = str(params.get("material", "") or "").strip()
        if material:
            queryset = queryset.filter(material__icontains=material)
        return queryset.order_by("specification", "material", "id")


def _business_order_queryset():
    queryset = with_order_activity(
        QualityOrder.objects.select_related(
            "product_specification",
            "product_specification__mold_model",
            "created_by",
        ).prefetch_related(
            "production_runs__daily_logs",
            "production_runs__order_links__order",
            "production_run_links__run__daily_logs",
            "production_run_links__run__order_links__order",
        )
    )
    # Keep the database-side rank aligned with
    # BusinessOrderSerializer.get_process_card_status.  The annotation makes
    # process-card status usable as both a filter and one level of a stable
    # multi-column order without storing a second, drift-prone status field.
    explicit_card_values = Q(process_card_count__isnull=False) | Q(
        process_card_covered_quantity__isnull=False
    )
    no_explicit_cards = (
        Q(process_card_count__isnull=True) | Q(process_card_count__lte=0)
    ) & (
        Q(process_card_covered_quantity__isnull=True)
        | Q(process_card_covered_quantity__lte=0)
    )
    partial_explicit_cards = Q(
        process_card_covered_quantity__isnull=False,
        process_card_covered_quantity__lt=F("order_quantity"),
    )
    # Match BusinessOrderSerializer.get_process_card_status: legacy free text
    # counts as received only when it contains an explicit positive signal.
    # Unknown text such as "待补" must stay in NOT_RECEIVED instead of being
    # sorted with confirmed cards.
    legacy_received = (
        Q(process_card_text__iexact="有")
        | Q(process_card_text__iexact="是")
        | Q(process_card_text__iexact="已收到")
        | Q(process_card_text__iexact="已提供")
        | Q(process_card_text__iexact="已发")
        | Q(process_card_text__iexact="收到")
        | Q(process_card_text__iexact="yes")
        | Q(process_card_text__iexact="y")
        | Q(process_card_text__iexact="true")
        | Q(process_card_text__istartswith="有流程卡")
        | Q(process_card_text__istartswith="已收到")
        | Q(process_card_text__istartswith="已提供")
        | Q(process_card_text__istartswith="已发")
        | Q(process_card_text__regex=r"[1-9][0-9]*\s*张")
    )
    return queryset.annotate(
        process_card_status_rank=Case(
            When(explicit_card_values & no_explicit_cards, then=Value(0)),
            When(explicit_card_values & partial_explicit_cards, then=Value(1)),
            When(explicit_card_values, then=Value(2)),
            When(legacy_received, then=Value(2)),
            default=Value(0),
            output_field=IntegerField(),
        )
    )


ORDERING_FIELDS = {
    "order_date": "order_date",
    "due_date": "due_date",
    "process_card_status": "process_card_status_rank",
    "order_no": "order_no",
}
DEFAULT_ORDERING = "due_date,process_card_status,order_date"


def _order_expressions(raw_ordering):
    """Build up to three non-conflicting order levels with null dates last."""
    requested = [
        value.strip()
        for value in str(raw_ordering or DEFAULT_ORDERING).split(",")
        if value.strip()
    ]
    expressions = []
    used_fields = set()
    for token in requested[:3]:
        descending = token.startswith("-")
        public_name = token[1:] if descending else token
        model_name = ORDERING_FIELDS.get(public_name)
        if model_name is None or public_name in used_fields:
            continue
        used_fields.add(public_name)
        field = F(model_name)
        if public_name in {"order_date", "due_date"}:
            expressions.append(
                field.desc(nulls_last=True) if descending else field.asc(nulls_last=True)
            )
        else:
            expressions.append(field.desc() if descending else field.asc())
    if not expressions:
        return _order_expressions(DEFAULT_ORDERING)
    expressions.append(F("id").desc())
    return expressions


class BusinessOrderViewSet(RevisionHistoryMixin, NoDeleteModelViewSet):
    serializer_class = BusinessOrderSerializer
    revision_record_type = BusinessRecordRevision.RecordType.ORDER

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if hasattr(self, "_production_filter_totals"):
            context["_order_production_totals"] = self._production_filter_totals
            context["delivered_quantities_by_order"] = self._production_filter_deliveries
        return context

    def _filter_production_requirement(self, queryset, required):
        from quality.services import delivered_quantities_by_order

        candidates = list(queryset.order_by().values(
            "id", "status", "production_required", "order_quantity",
        ))
        ids = [row["id"] for row in candidates]
        totals = production_totals_by_order(ids)
        deliveries = delivered_quantities_by_order(ids)
        wanted = {"REQUIRED"} if required else {
            "NOT_REQUIRED", "PRODUCTION_COMPLETE", "DELIVERY_COMPLETE", "CANCELLED",
        }
        matching = [
            row["id"] for row in candidates
            if order_production_requirement_status(
                status=row["status"], production_required=row["production_required"],
                order_quantity=row["order_quantity"], produced_quantity=totals[row["id"]][0],
                delivered_quantity=deliveries[row["id"]],
            ) in wanted
        ]
        self._production_filter_totals = totals
        self._production_filter_deliveries = deliveries
        # Filter before pagination so totals/pages describe the effective state.
        # Reuse the batch facts in serialization instead of fetching runs again.
        return queryset.filter(pk__in=matching).prefetch_related(None)

    def get_queryset(self):
        # The yield service reads its own batched source facts. Do not load
        # every production log a second time just to resolve the order id.
        if getattr(self, "action", None) == "final_yield":
            return QualityOrder.objects.only("id")
        queryset = _business_order_queryset()
        params = self.request.query_params
        q = str(params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(order_no__icontains=q)
                | Q(item_no__icontains=q)
                | Q(batch_no__icontains=q)
                | Q(product_code__icontains=q)
                | Q(product_name__icontains=q)
                | Q(customer_code__iexact=q)
                | Q(specification__icontains=q)
                | Q(material__icontains=q)
                | Q(product_specification__customer_product_no__icontains=q)
            )
        status_value = str(params.get("status", "") or "").strip().upper()
        if status_value:
            if status_value not in QualityOrder.Status.values:
                raise DRFValidationError({"status": "无效的订单状态。"})
            queryset = queryset.filter(status=status_value)
        material_status = str(params.get("material_status", "") or "").strip().upper()
        if material_status:
            if material_status == "UNKNOWN":
                queryset = queryset.filter(required_material_kg__isnull=True)
            elif material_status == "NOT_RECEIVED":
                queryset = queryset.filter(
                    required_material_kg__isnull=False,
                    received_material_kg_value__lte=0,
                )
            elif material_status == "PARTIAL":
                queryset = queryset.filter(
                    required_material_kg__isnull=False,
                    received_material_kg_value__gt=0,
                    received_material_kg_value__lt=F("required_material_kg"),
                )
            elif material_status == "SUFFICIENT":
                queryset = queryset.filter(
                    required_material_kg__isnull=False,
                    received_material_kg_value__gt=0,
                    received_material_kg_value__gte=F("required_material_kg"),
                )
            elif material_status == "OVER":
                # Compatibility for old clients; the current UI has one
                # sufficient-material filter, including excess receipts.
                queryset = queryset.filter(
                    required_material_kg__isnull=False,
                    received_material_kg_value__gt=F("required_material_kg"),
                )
            else:
                raise DRFValidationError({"material_status": "无效的胶料状态。"})
        process_card_status = str(
            params.get("process_card_status", "") or ""
        ).strip().upper()
        process_card_ranks = {
            "NOT_RECEIVED": 0,
            "PARTIAL": 1,
            "RECEIVED": 2,
        }
        if process_card_status:
            if process_card_status not in process_card_ranks:
                raise DRFValidationError(
                    {"process_card_status": "无效的流程卡状态。"}
                )
            queryset = queryset.filter(
                process_card_status_rank=process_card_ranks[process_card_status]
            )
        date_from = str(params.get("date_from", "") or "").strip()
        date_to = str(params.get("date_to", "") or "").strip()
        if date_from:
            queryset = queryset.filter(order_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(order_date__lte=date_to)
        production_required = str(params.get("production_required", "") or "").strip().lower()
        if production_required in {"1", "true", "yes", "0", "false", "no"}:
            queryset = self._filter_production_requirement(
                queryset, production_required in {"1", "true", "yes"},
            )
        ordering = str(params.get("ordering", "") or "").strip()
        return queryset.order_by(*_order_expressions(ordering))

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        rows = list(page if page is not None else queryset)
        order_ids = [row.pk for row in rows]
        context = self.get_serializer_context()
        if order_ids:
            from inventory.services import product_availability_by_orders
            from quality.models import ProductUnitWeight
            from quality.services import delivered_quantities_by_order

            if "delivered_quantities_by_order" not in context:
                context["delivered_quantities_by_order"] = delivered_quantities_by_order(order_ids)
            context["inventory_availability_by_order"] = product_availability_by_orders(rows)
            specification_ids = {
                row.product_specification_id
                for row in rows
                if row.product_specification_id
            }
            latest_weights = {}
            for weight in ProductUnitWeight.objects.filter(
                product_specification_id__in=specification_ids,
                is_active=True,
                unit_weight_g__gt=0,
            ).order_by("product_specification_id", "-created_at", "-id"):
                latest_weights.setdefault(weight.product_specification_id, {
                    "unit_weight_g": weight.unit_weight_g,
                    "measured_on": weight.measured_on,
                })
            context["latest_product_unit_weights"] = latest_weights
        from .yields import order_yields

        context["order_yields"] = order_yields(
            [row.pk for row in rows if row.status == QualityOrder.Status.COMPLETED],
            delivered=context.get("delivered_quantities_by_order"),
        )
        serializer = self.get_serializer(rows, many=True, context=context)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=True, methods=["get"], url_path="status-history")
    def status_history(self, request, pk=None):
        order = self.get_object()
        changes = order.status_changes.select_related("operator").all()
        return Response(OrderStatusChangeSerializer(changes, many=True).data)

    @extend_schema(methods=["GET"], responses=OrderFinalYieldSerializer)
    @extend_schema(methods=["POST"], request=OrderYieldRemainderInputSerializer, responses=OrderFinalYieldSerializer)
    @action(detail=True, methods=["get", "post"], url_path="final-yield")
    def final_yield(self, request, pk=None):
        from .yields import order_yields

        order = self.get_object()
        if request.method == "GET":
            return Response(order_yields([order.pk])[order.pk])
        inputs = OrderYieldRemainderInputSerializer(data=request.data)
        inputs.is_valid(raise_exception=True)
        values = inputs.validated_data
        try:
            with transaction.atomic():
                current = order_yields([order.pk])[order.pk]
                if current["source_token"] != values["source_token"]:
                    return Response({"detail": "生产、出货或剩余数量已变化，请重新读取后再确认。"}, status=409)
                if current["status"] != "READY":
                    raise DRFValidationError({"detail": "生产数量未登记，或合并组订单/生产尚未全部完成，暂不能确认最终良品率。"})
                OrderYieldRemainder.objects.update_or_create(
                    group_key=current["group_key"],
                    defaults={
                        "source_order_ids": current["order_ids"],
                        "source_run_ids": current["run_ids"],
                        "production_quantity_snapshot": current["production_quantity"],
                        "shipped_quantity_snapshot": current["effective_shipped_quantity"],
                        "remaining_quantity": values["remaining_quantity"],
                        "notes": values["notes"], "confirmed_by": request.user,
                    },
                )
                return Response(order_yields([order.pk])[order.pk])
        except OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            return Response({"detail": "数据库正忙，剩余数量未保存，请稍后重试。"}, status=503, headers={"Retry-After": "1"})


class MaterialReceiptViewSet(RevisionHistoryMixin, NoDeleteModelViewSet):
    serializer_class = MaterialReceiptSerializer
    revision_record_type = BusinessRecordRevision.RecordType.MATERIAL_RECEIPT

    @action(detail=False, methods=["post"], url_path="bulk-link")
    def bulk_link(self, request):
        from rest_framework import serializers

        class Selection(serializers.Serializer):
            order_id = serializers.IntegerField(min_value=1)
            receipt_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=250)
            apply = serializers.BooleanField(default=False)
            preview_token = serializers.CharField(required=False, max_length=2000)

        payload = Selection(data=request.data)
        payload.is_valid(raise_exception=True)
        values = payload.validated_data
        ids = sorted(set(values["receipt_ids"]))
        with transaction.atomic():
            if values["apply"]:
                MaterialReceipt.objects.filter(pk=0).update(order_no=F("order_no"))
            order_query = QualityOrder.objects.exclude(status="CANCELLED")
            receipt_query = MaterialReceipt.objects.filter(pk__in=ids).order_by("pk")
            if values["apply"]:
                order_query, receipt_query = order_query.select_for_update(), receipt_query.select_for_update()
            order = get_object_or_404(order_query, pk=values["order_id"])
            receipts = list(receipt_query)
            if len(receipts) != len(ids):
                raise DRFValidationError({"detail": "有发料记录已不存在，请重新选择。"})
            pending = []
            for receipt in receipts:
                if receipt.order_id == order.pk:
                    continue
                def norm(value):
                    return (value or "").strip().casefold()
                if receipt.order_id or any(
                    norm(old) and norm(new) and norm(old) != norm(new) for old, new in (
                        (receipt.order_no, order.order_no), (receipt.item_no, order.item_no),
                        (receipt.specification, order.specification), (receipt.material, order.material),
                    )
                ):
                    raise DRFValidationError({"detail": f"发料记录 #{receipt.pk}（{receipt.batch_no or '无批号'}）已关联其他订单，或原订单/产品不匹配；本次全部未改。"})
                pending.append(receipt)
            identity = sha256(json.dumps([request.user.pk, order.pk, order.order_no, order.item_no, order.specification,
                order.material, order.updated_at.isoformat(), [[r.pk, r.order_id, str(r.weight_kg), r.updated_at.isoformat()] for r in receipts]],
                ensure_ascii=False).encode()).hexdigest()
            signer = signing.TimestampSigner(salt="orders.bulk-material-link")
            if values["apply"]:
                try:
                    matches = signer.unsign(values.get("preview_token", ""), max_age=1800) == identity
                except signing.BadSignature:
                    matches = False
                if not matches and pending:
                    return Response({"detail": "订单或发料记录已变化，或预览已过期。请重新核对后提交。"}, status=409)
                for receipt in pending:
                    before = model_snapshot(receipt)
                    receipt.order = order
                    receipt.save(update_fields=["order", "updated_at"])
                    record_revision(receipt, request.user, BusinessRecordRevision.Action.UPDATE, before=before)
            return Response({
                "order_no": order.order_no, "item_no": order.item_no,
                "count": len(pending), "already_linked": len(receipts) - len(pending),
                "weight_kg": str(sum((receipt.weight_kg for receipt in pending), 0)),
                "preview_token": signer.sign(identity) if not values["apply"] else None,
                "applied": values["apply"],
            })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "linked",
                bool,
                description="true仅返回已关联订单的收料，false仅返回未关联收料",
            )
        ]
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        queryset = MaterialReceipt.objects.select_related("order")
        params = self.request.query_params
        q = str(params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(order_no__icontains=q)
                | Q(item_no__icontains=q)
                | Q(finished_product_name__icontains=q)
                | Q(specification__icontains=q)
                | Q(material__icontains=q)
                | Q(batch_no__icontains=q)
            )
        order_id = str(params.get("order_id", "") or "").strip()
        if order_id:
            if not order_id.isdigit():
                raise DRFValidationError({"order_id": "订单ID必须是整数。"})
            queryset = queryset.filter(order_id=int(order_id))
        order_no = str(params.get("order_no", "") or "").strip()
        if order_no:
            queryset = queryset.filter(order_no__icontains=order_no)
        batch_no = str(params.get("batch_no", "") or "").strip()
        if batch_no:
            queryset = queryset.filter(batch_no__icontains=batch_no)
        linked = str(params.get("linked", "") or "").strip().lower()
        if linked in {"1", "true", "yes"}:
            queryset = queryset.filter(order__isnull=False)
        elif linked in {"0", "false", "no"}:
            queryset = queryset.filter(order__isnull=True)
        elif linked:
            raise DRFValidationError({"linked": "linked必须为true或false。"})
        date_from = str(params.get("date_from", "") or "").strip()
        date_to = str(params.get("date_to", "") or "").strip()
        if date_from:
            queryset = queryset.filter(issued_on__gte=date_from)
        if date_to:
            queryset = queryset.filter(issued_on__lte=date_to)
        ordering = str(params.get("ordering", "") or "").strip()
        date_ordering = {
            "issued_on": F("issued_on").asc(nulls_last=True),
            "-issued_on": F("issued_on").desc(nulls_last=True),
            "manufactured_on": F("manufactured_on").asc(nulls_last=True),
            "-manufactured_on": F("manufactured_on").desc(nulls_last=True),
        }
        primary_ordering = date_ordering.get(
            ordering,
            date_ordering["-issued_on"],
        )
        secondary_ordering = (
            F("issued_on").desc(nulls_last=True)
            if "manufactured_on" in ordering
            else F("manufactured_on").desc(nulls_last=True)
        )
        return queryset.order_by(
            primary_ordering,
            secondary_ordering,
            "-id",
        )


class ProductInspectionCriterionViewSet(RevisionHistoryMixin, NoDeleteModelViewSet):
    serializer_class = ProductInspectionCriterionSerializer
    revision_record_type = BusinessRecordRevision.RecordType.INSPECTION_CRITERION

    def get_queryset(self):
        queryset = ProductInspectionCriterion.objects.select_related(
            "product_specification",
            "product_specification__mold_model",
            "order",
        )
        q = str(self.request.query_params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(project_no__icontains=q)
                | Q(customer__icontains=q)
                | Q(category__icontains=q)
                | Q(inspection_item__icontains=q)
                | Q(product_specification__specification__icontains=q)
            )
        product_id = str(
            self.request.query_params.get("product_specification_id", "") or ""
        ).strip()
        if product_id:
            if not product_id.isdigit():
                raise DRFValidationError(
                    {"product_specification_id": "产品规格ID必须是整数。"}
                )
            queryset = queryset.filter(product_specification_id=int(product_id))
        return queryset.order_by("product_specification_id", "category", "inspection_item", "id")


class BusinessImportTemplateView(APIView):
    @extend_schema(
        parameters=[OpenApiParameter("type", str, description="product_specifications/orders/material_receipts")],
        responses={(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"): bytes},
    )
    def get(self, request):
        kind = str(request.query_params.get("type", "product_specifications") or "").strip()
        try:
            content = create_business_template(kind)
        except ValueError as exc:
            raise DRFValidationError({"type": str(exc)}) from exc
        response = HttpResponse(
            content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = (
            f"attachment; filename=business-{kind}-template.xlsx"
        )
        return response


class BusinessImportPreviewView(APIView):
    @extend_schema(request={"multipart/form-data": dict}, responses=dict)
    def post(self, request):
        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            raise DRFValidationError({"file": "请选择Excel文件。"})
        if not uploaded_file.name.lower().endswith(".xlsx"):
            raise DRFValidationError({"file": "仅支持.xlsx文件。"})
        try:
            result = preview_business_workbook(
                uploaded_file, request.user,
                specification=str(request.data.get("specification", "") or "").strip(),
                material=str(request.data.get("material", "") or "").strip(),
            )
        except (
            ValueError,
            KeyError,
            OSError,
            BadZipFile,
            InvalidFileException,
            SyntaxError,
        ) as exc:
            message = _safe_preview_failure_message(exc)
            try:
                _record_failed_import_preview(uploaded_file, request.user, message)
            except Exception:
                logger.exception("Failed to persist an Excel preview failure")
            raise DRFValidationError({"file": message}) from exc
        return Response(result)


class BusinessImportCommitView(APIView):
    @extend_schema(request=dict, responses=dict)
    def post(self, request):
        token = str(request.data.get("token", "") or "").strip()
        try:
            batch_id = UUID(token)
        except (ValueError, TypeError, AttributeError) as exc:
            raise DRFValidationError({"token": "无效的业务导入批次标识。"}) from exc
        batch = get_object_or_404(BusinessImportBatch, pk=batch_id, created_by=request.user)
        try:
            result = commit_business_batch(
                batch, request.user,
                cut_length_acknowledged=request.data.get("cut_length_acknowledged") is True,
                cut_length_digest=request.data.get("cut_length_digest", ""),
            )
        except CutLengthConfirmationRequired as exc:
            from django.db import transaction

            with transaction.atomic():
                current = BusinessImportBatch.objects.select_for_update().get(pk=batch.pk)
                if current.status == BusinessImportBatch.Status.PREVIEWED:
                    current.payload["cut_length_check"] = exc.check
                    current.save(update_fields=["payload"])
            return Response({"detail": str(exc), "code": "CUT_LENGTH_CONFIRMATION_REQUIRED",
                             "cut_length_check": exc.check}, status=409)
        except ValueError as exc:
            message = _safe_business_message(exc, "导入提交失败，请重新预检后再试。")
            try:
                _record_failed_import_commit(batch, message)
            except Exception:
                logger.exception("Failed to persist an Excel commit failure")
            raise DRFValidationError({"detail": message}) from exc
        return Response(result)


class PurchaseImageRecognizeView(APIView):
    @extend_schema(request={"multipart/form-data": dict}, responses=dict)
    def post(self, request):
        from .purchase_images import recognize_purchase_images

        files = request.FILES.getlist("files") or request.FILES.getlist("files[]")
        try:
            return Response(recognize_purchase_images(files, request.user))
        except ValueError as exc:
            raise DRFValidationError({"files": str(exc)}) from exc


class PurchaseImagePreviewView(APIView):
    @extend_schema(request=dict, responses=dict)
    def post(self, request):
        from .purchase_images import preview_purchase_images

        try:
            token = UUID(str(request.data.get("token", "")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise DRFValidationError({"token": "无效的采购单图片批次。"}) from exc
        batch = get_object_or_404(BusinessImportBatch, pk=token, created_by=request.user)
        try:
            result = preview_purchase_images(
                batch, request.data.get("documents"), request.user,
                confirmed=request.data.get("confirmed") is True,
            )
        except ValueError as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        return Response(result)


class BusinessImportErrorReportView(APIView):
    @extend_schema(
        responses={(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"): bytes}
    )
    def get(self, request, token):
        batch = get_object_or_404(BusinessImportBatch, pk=token, created_by=request.user)
        response = HttpResponse(
            create_business_error_report(batch),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f"attachment; filename=business-import-errors-{batch.pk}.xlsx"
        return response


class BusinessImportCutLengthView(APIView):
    @extend_schema(request=dict, responses=dict)
    def post(self, request, token):
        from django.db import transaction

        with transaction.atomic():
            batch = get_object_or_404(
                BusinessImportBatch.objects.select_for_update(), pk=token, created_by=request.user,
            )
            if batch.status != BusinessImportBatch.Status.PREVIEWED:
                raise DRFValidationError({"detail": "仅未提交的预检批次可以重新核对，历史快照不会重算。"})
            check = build_cut_length_check(_batch_rows(batch), batch.source_type)
            batch.payload["cut_length_check"] = check
            batch.save(update_fields=["payload"])
        return Response({"cut_length_check": check})

    @extend_schema(responses={(200, "text/csv"): bytes})
    def get(self, request, token):
        batch = get_object_or_404(BusinessImportBatch, pk=token, created_by=request.user)
        response = HttpResponse(cut_length_report(batch.payload.get("cut_length_check")), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f"attachment; filename=cut-length-reminders-{batch.pk}.csv"
        return response


class BusinessImportMoldCheckView(APIView):
    @extend_schema(request=dict, responses=dict)
    def post(self, request, token):
        with transaction.atomic():
            batch = get_object_or_404(BusinessImportBatch.objects.select_for_update(), pk=token, created_by=request.user)
            if batch.status != BusinessImportBatch.Status.PREVIEWED:
                raise DRFValidationError({"detail": "仅未提交批次可以核对模具，已导入历史不会重算。"})
            if batch.source_type not in (BusinessImportBatch.SourceType.FACTORY_WORK_CONTACT, BusinessImportBatch.SourceType.INTERNAL_ORDERS, BusinessImportBatch.SourceType.PURCHASE_ORDER_IMAGES):
                raise DRFValidationError({"detail": "本入口仅用于订单导入的模具核对。"})
            records = _batch_rows(batch)
            selections = batch.payload.get("mold_selections", {})
            if "binding_key" in request.data:
                if "mold_model_id" not in request.data:
                    raise DRFValidationError({"detail": "请选择模具型号，或撤销本次选择。"})
                try:
                    selections = update_mold_selection(records, selections, request.data["binding_key"], request.data["mold_model_id"])
                except ValueError as exc:
                    raise DRFValidationError({"detail": str(exc)}) from exc
                key = request.data["binding_key"]
                baselines = batch.payload.setdefault("mold_selection_baselines", {})
                if request.data["mold_model_id"] is None:
                    baselines.pop(key, None)
                else:
                    current_check = build_mold_check(records, include_options=False)
                    selected_row = next(row for row in current_check["rows"] if row["binding_key"] == key)
                    baselines[key] = {"product_id": selected_row["product_id"], "mold_model_id": selected_row["remembered_model_id"]}
            check = build_mold_check(records, selections)
            batch.payload["mold_selections"] = selections
            batch.payload["mold_check"] = check
            batch.save(update_fields=["payload"])
        return Response({"mold_check": check})


def _import_issue(level, message, *, stage, **extra):
    return {
        "level": level,
        "message": str(message),
        "stage": stage,
        "recorded_at": timezone.now().isoformat(),
        **extra,
    }


def _safe_business_message(exc, fallback):
    message = str(exc or "").strip()
    if not message or SENSITIVE_PATH_RE.search(message) or "traceback" in message.casefold():
        return fallback
    return " ".join(message.split())[:500]


def _safe_preview_failure_message(exc):
    if isinstance(exc, ValueError):
        return _safe_business_message(exc, "Excel文件无法读取或格式不受支持。")
    return "Excel文件无法读取或格式不受支持。"


def _record_failed_import_preview(uploaded_file, user, message):
    """Persist files that cannot be parsed so failures remain auditable."""
    uploaded_file.seek(0)
    data = uploaded_file.read()
    uploaded_file.seek(0)
    name = str(getattr(uploaded_file, "name", "upload.xlsx") or "upload.xlsx")[:255]
    issue = _import_issue("error", message, stage="preview", field="file")
    batch = BusinessImportBatch(
        source_type=getattr(BusinessImportBatch.SourceType, "UNKNOWN", "UNKNOWN"),
        parser="unrecognized",
        status=BusinessImportBatch.Status.FAILED,
        original_name=name,
        sha256=hashlib.sha256(data).hexdigest(),
        payload={"rows": [], "parser": "unrecognized"},
        errors=[issue],
        warnings=[],
        created_by=user,
    )
    batch.original_file.save(name, ContentFile(data), save=False)
    batch.save()


def _record_failed_import_commit(batch, message):
    """Mark a real commit failure without changing blocked or completed previews."""
    current = BusinessImportBatch.objects.filter(pk=batch.pk).first()
    if (
        current is None
        or current.status != BusinessImportBatch.Status.PREVIEWED
        or current.errors
    ):
        return
    errors = [item for item in (current.errors or []) if isinstance(item, dict)]
    errors.append(_import_issue("error", message, stage="commit"))
    BusinessImportBatch.objects.filter(
        pk=current.pk, status=BusinessImportBatch.Status.PREVIEWED
    ).update(status=BusinessImportBatch.Status.FAILED, errors=errors)


def _batch_rows(batch):
    rows = batch.payload.get("rows", []) if isinstance(batch.payload, dict) else []
    return rows if isinstance(rows, list) else []


def _issue_list(value):
    return [item for item in (value or []) if isinstance(item, dict)]


def _batch_counts(batch):
    rows = _batch_rows(batch)
    record_keys = {
        "PRODUCT_SPECIFICATION": "product_specifications",
        "ORDER": "orders",
        "MATERIAL_RECEIPT": "material_receipts",
        "INSPECTION_CRITERION": "inspection_criteria",
    }
    records = {key: 0 for key in record_keys.values()}
    actions = {"CREATE": 0, "UPDATE": 0, "SKIP": 0}
    for row in rows:
        if not isinstance(row, dict):
            continue
        record_key = record_keys.get(str(row.get("record_type", "")))
        if record_key:
            records[record_key] += 1
        action_name = str(row.get("action", ""))
        if action_name in actions:
            actions[action_name] += 1
    return records, actions


def _batch_summary(batch):
    records, actions = _batch_counts(batch)
    errors = _issue_list(batch.errors)
    warnings = _issue_list(batch.warnings)
    display_status = batch.get_status_display()
    if batch.status == BusinessImportBatch.Status.PREVIEWED and errors:
        display_status = "预检未通过"
    return {
        "token": str(batch.pk),
        "original_name": batch.original_name,
        "source_type": batch.source_type,
        "source_type_display": batch.get_source_type_display(),
        "parser": batch.parser,
        "status": batch.status,
        "status_display": display_status,
        "created_at": batch.created_at,
        "committed_at": batch.committed_at,
        "total_rows": sum(records.values()),
        "counts": records,
        "actions": actions,
        "error_count": len(errors),
        "warning_count": len(warnings),
    }


def _history_row(row, errors, warnings):
    if not isinstance(row, dict):
        return {}
    sheet = row.get("sheet")
    row_number = row.get("row")
    issues = [
        issue
        for issue in [*_issue_list(errors), *_issue_list(warnings)]
        if issue.get("sheet") == sheet and issue.get("row") == row_number
    ]
    skip_reason = str(row.get("skip_reason", "") or "").strip()
    reasons = [skip_reason] if skip_reason else []
    reasons.extend(
        str(issue.get("message", ""))
        for issue in issues
        if issue.get("message") and issue.get("message") not in reasons
    )
    return {
        "row_key": row.get("row_key"),
        "record_type": row.get("record_type"),
        "sheet": sheet,
        "row": row_number,
        "action": row.get("action"),
        "order_no": row.get("order_no", ""),
        "item_no": row.get("item_no", ""),
        "specification": row.get("specification", ""),
        "material": row.get("material", ""),
        **({
            "inspection_item": row.get("inspection_item", ""),
            "inspection_lower": row.get("lower_limit", ""),
            "inspection_upper": row.get("upper_limit", ""),
            "inspection_unit": row.get("unit", ""),
        } if row.get("record_type") == RECORD_CRITERION else {}),
        "summary": row.get("summary", "") or " / ".join(
            str(value)
            for value in (
                row.get("order_no"),
                row.get("item_no"),
                row.get("specification"),
                row.get("batch_no"),
            )
            if value not in (None, "")
        ),
        "changes": row.get("changes", {}),
        "skip_reason_code": row.get("skip_reason_code", ""),
        "skip_reason": skip_reason,
        "reasons": reasons,
        "issues": issues,
        "valid": not any(issue.get("level") == "error" for issue in issues),
    }


class BusinessImportHistoryView(APIView):
    @extend_schema(operation_id="orders_import_history_list", responses=dict)
    def get(self, request):
        queryset = BusinessImportBatch.objects.filter(created_by=request.user)
        q = str(request.query_params.get("q", "") or "").strip()
        status = str(request.query_params.get("status", "") or "").strip().upper()
        source_type = (
            str(request.query_params.get("source_type", "") or "").strip().upper()
        )
        if q:
            queryset = queryset.filter(original_name__icontains=q)
        if status:
            if status not in BusinessImportBatch.Status.values:
                raise DRFValidationError({"status": "无效的导入状态。"})
            queryset = queryset.filter(status=status)
        if source_type:
            if source_type not in BusinessImportBatch.SourceType.values:
                raise DRFValidationError({"source_type": "无效的导入来源类型。"})
            queryset = queryset.filter(source_type=source_type)
        queryset = queryset.order_by("-created_at", "-id")
        paginator = BusinessPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([_batch_summary(batch) for batch in page])


class BusinessImportHistoryDetailView(APIView):
    @extend_schema(operation_id="orders_import_history_retrieve", responses=dict)
    def get(self, request, token):
        batch = get_object_or_404(
            BusinessImportBatch, pk=token, created_by=request.user
        )
        payload = _batch_summary(batch)
        payload.update(
            {
                "issues": [*_issue_list(batch.errors), *_issue_list(batch.warnings)],
                "cut_length_check": batch.payload.get("cut_length_check"),
                "cut_length_confirmation": batch.payload.get("cut_length_confirmation"),
                "mold_check": batch.payload.get("mold_check"),
                "mold_link_warnings": batch.payload.get("mold_link_warnings", []),
                "rows": [
                    _history_row(row, batch.errors, batch.warnings)
                    for row in _batch_rows(batch)
                ],
            }
        )
        return Response(payload)
