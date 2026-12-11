import time
import random
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from copy import deepcopy
from functools import wraps

from django.conf import settings
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import Case, Count, DateField, F, IntegerField, Min, Prefetch, Q, Sum, Value, When
from django.db.models.functions import Coalesce, Least
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError as DRFValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from erp.permissions import can_manage_business
from orders.services import with_order_activity
from orders.models import ProductSpecification

from .models import (DefectReason, QualityEmployee, QualityOrder, QualityShipment, ReturnRework,
                     ProductUnitWeight, ProcessCard, ProcessCardUnitBinding, QualityShipmentBatch,
                     QualityShipmentLine, QualityShipmentOrderAllocation,
                     QualityReworkCase, QualityReworkAttempt, QualityReturnAllocation,
                     QualityShipmentBatchRevision)
from .serializers import (
    BindExistingReturnRequestSerializer,
    BulkScannedReturnRequestSerializer,
    DefectReasonSerializer,
    QualityEmployeeQuickResolveSerializer,
    ProcessCardBindingRequestSerializer,
    ProcessCardReplaceRequestSerializer,
    QualityEmployeeSerializer,
    QualityOrderSerializer,
    QualityShipmentSerializer,
    ReturnReworkSerializer,
    ProductUnitWeightSerializer, ProcessCardSerializer, ProcessCardScanSerializer,
    QualityShipmentBatchSerializer,
    QualityShipmentLineSerializer, QualityReworkCaseSerializer, QualityReworkAttemptSerializer,
    QualityReturnableBatchPageSerializer,
    ReturnReshipRequestSerializer,
    ScannedReturnRequestSerializer,
    QualityShipmentBatchAmendRequestSerializer,
    QualityShipmentBatchVoidConfirmedRequestSerializer,
    return_allocation_preview,
)
from .services import (
    bind_existing_return_to_card,
    bind_process_cards_to_batch,
    build_order_allocation_plan,
    build_shipment_line_allocation_plans,
    create_scanned_return,
    delivered_quantities_by_order,
    find_process_card,
    is_sqlite_lock_error,
    replace_process_card,
    reporting_related_rows,
    return_reporting_allocations,
    reship_return_case,
    return_reship_context,
    returnable_groups_for_batch,
    serialize_order_allocation_plan,
    shipment_line_piece_quantity,
    shipment_inspectors,
    set_return_case_inspectors,
    shipment_return_groups,
    shipment_reporting_lines,
    shipment_unit_allocations,
    sync_order_status_from_delivery,
)
from .unit_weights import (
    latest_saved_product_unit_weight,
    remember_confirmed_product_unit_weight,
)
from .tracing import attach_shipment_card_sources, batch_ids_for_card_query, build_card_shipment_trace


class QualityWriteBusy(APIException):
    status_code = 503
    default_detail = '品检记录正在被其他操作更新，本次未入账，请稍后重试。'
    default_code = 'quality_write_busy'


def quality_write_retry(operation):
    """Replay only fully rolled-back SQLite transactions, never a savepoint.

    Validation and response hydration stay inside the transaction so a lock
    error cannot occur after committing and cause a blind duplicate replay.
    Existing business/idempotency checks are retained on every attempt.
    """
    @wraps(operation)
    def wrapped(*args, **kwargs):
        nested = connection.in_atomic_block
        for attempt in range(5):
            try:
                with transaction.atomic():
                    return operation(*args, **kwargs)
            except OperationalError as exc:
                if not is_sqlite_lock_error(exc) or nested:
                    raise
                if attempt == 4:
                    raise QualityWriteBusy() from exc
                # Equal deterministic delays can keep two SQLite writers in
                # lockstep (both upgrade a read lock, both roll back). Jitter
                # lets one finish; the total backoff remains bounded <1.5s.
                delay = 0.05 * (2 ** attempt)
                time.sleep(delay + random.uniform(0, delay))
    return wrapped


class QualityPagination(PageNumberPagination):
    page_size = 30
    page_size_query_param = "page_size"
    max_page_size = 1000


def _parsed_date(value, field):
    parsed = parse_date(value) if value else None
    if value and parsed is None:
        raise DRFValidationError({field: "日期格式应为yyyy-mm-dd。"})
    return parsed


def _date_range(params, *, default_month=False):
    raw_from = str(params.get("date_from", "")).strip()
    raw_to = str(params.get("date_to", "")).strip()
    parsed_from = _parsed_date(raw_from, "date_from")
    parsed_to = _parsed_date(raw_to, "date_to")
    if default_month:
        today = timezone.localdate()
        parsed_from = parsed_from or today.replace(day=1)
        parsed_to = parsed_to or today
    if parsed_from and parsed_to and parsed_from > parsed_to:
        raise DRFValidationError({"date_to": "结束日期不能早于开始日期。"})
    return parsed_from, parsed_to


def _filter_employee(queryset, value, fields):
    value = str(value or "").strip()
    if not value:
        return queryset
    employee_filter = Q()
    for field in fields:
        if value.isdigit():
            employee_filter |= Q(**{f"{field}_id": int(value)})
        employee_filter |= Q(**{f"{field}__employee_no__iexact": value})
        employee_filter |= Q(**{f"{field}__name__icontains": value})
    return queryset.filter(employee_filter)


def _filter_order(queryset, value, field="order"):
    value = str(value or "").strip()
    if not value:
        return queryset
    order_filter = Q()
    if value.isdigit():
        order_filter |= Q(**{f"{field}_id": int(value)})
    order_filter |= Q(**{f"{field}__order_no__iexact": value})
    order_filter |= Q(**{f"{field}__batch_no__iexact": value})
    return queryset.filter(order_filter)


class NoDeleteModelViewSet(viewsets.ModelViewSet):
    pagination_class = QualityPagination
    http_method_names = ["get", "post", "put", "patch", "head", "options"]


class QuickResolveBusy(APIException):
    status_code = 503
    default_detail = "员工档案暂时忙，请稍后重试。"
    default_code = "employee_directory_busy"


class WorkflowModelViewSet(viewsets.ModelViewSet):
    pagination_class = QualityPagination
    http_method_names = ["get", "post", "put", "patch", "head", "options"]

    def get_serializer(self, *args, **kwargs):
        if args and not kwargs.get('data'):
            roots = list(args[0]) if kwargs.get('many') else [args[0]]
            if roots and isinstance(roots[0], (ProcessCard, QualityShipmentBatch, QualityReworkCase)):
                from .read_models import prepare_quality_read_context
                context = kwargs.setdefault('context', self.get_serializer_context())
                prepare_quality_read_context(roots, context)
                if kwargs.get('many'):
                    args = (roots, *args[1:])
        return super().get_serializer(*args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        # Workflow rows are audit records.  Even draft rows are retained so a
        # retry or an operator correction cannot silently erase history.
        raise DRFValidationError({"detail": "品检出货流程记录不支持删除，请使用作废操作。"})


class ProductUnitWeightViewSet(WorkflowModelViewSet):
    serializer_class = ProductUnitWeightSerializer
    queryset = ProductUnitWeight.objects.select_related("product_specification", "mold_model", "created_by").all()

    def get_queryset(self):
        queryset = self.queryset
        q = str(self.request.query_params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(product_specification__product_name__icontains=q)
                | Q(product_specification__specification__icontains=q)
                | Q(product_specification__material__icontains=q)
                | Q(product_specification__customer_product_no__icontains=q)
                | Q(mold_model__code__icontains=q)
                | Q(mold_model__product_name__icontains=q)
            )
        active = str(self.request.query_params.get("active", "")).lower()
        if active in {"1", "true", "yes"}:
            queryset = queryset.filter(is_active=True)
        elif active in {"0", "false", "no"}:
            queryset = queryset.filter(is_active=False)
        return queryset


class DefectReasonViewSet(NoDeleteModelViewSet):
    """Maintainable primary/secondary return reason dictionary."""

    serializer_class = DefectReasonSerializer

    def get_queryset(self):
        queryset = DefectReason.objects.all()
        q = str(self.request.query_params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(Q(code__icontains=q) | Q(name__icontains=q))
        active = str(self.request.query_params.get("active", "") or "").lower()
        if active in {"1", "true", "yes"}:
            queryset = queryset.filter(is_active=True)
        elif active in {"0", "false", "no"}:
            queryset = queryset.filter(is_active=False)
        return queryset.order_by("sort_order", "id")


class ProcessCardViewSet(WorkflowModelViewSet):
    serializer_class = ProcessCardSerializer

    def get_queryset(self):
        queryset = ProcessCard.objects.select_related(
            "order", "product_specification", "unit_weight_config", "created_by",
            "replaces", "unit_binding__shipment_batch", "unit_binding__process_card__order",
        ).prefetch_related("unit_binding__shipment_batch__inspectors").all()
        q = str(self.request.query_params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(card_no__icontains=q)
                | Q(source_order_no__icontains=q)
                | Q(source_item_no__icontains=q)
                | Q(product_name_snapshot__icontains=q)
                | Q(product_code_snapshot__icontains=q)
                | Q(specification_snapshot__icontains=q)
                | Q(material_snapshot__icontains=q)
            )
        specification = str(
            self.request.query_params.get("specification", "")
        ).strip()
        material = str(self.request.query_params.get("material", "")).strip()
        if specification and material:
            queryset = queryset.filter(
                Q(
                    specification_snapshot__iexact=specification,
                    material_snapshot__iexact=material,
                )
                | Q(
                    order__specification__iexact=specification,
                    order__material__iexact=material,
                )
            )
        elif specification:
            queryset = queryset.filter(
                Q(specification_snapshot__iexact=specification)
                | Q(order__specification__iexact=specification)
            )
        elif material:
            queryset = queryset.filter(
                Q(material_snapshot__iexact=material)
                | Q(order__material__iexact=material)
            )
        status = str(self.request.query_params.get("status", "")).strip().upper()
        if status:
            if status not in ProcessCard.Status.values:
                raise DRFValidationError({"status": "无效的流程卡状态。"})
            queryset = queryset.filter(status=status)
        date_from, date_to = _date_range(self.request.query_params)
        if date_from:
            queryset = queryset.filter(demand_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(demand_date__lte=date_to)
        return queryset

    @extend_schema(
        parameters=[OpenApiParameter("code", str, required=True)],
        responses=ProcessCardScanSerializer,
    )
    @action(detail=False, methods=["get"], url_path="scan")
    def scan(self, request):
        code = request.query_params.get("code") or request.query_params.get("card_no")
        if settings.QUALITY_SUPPLEMENTS_ENABLED:
            from .models import ShipmentSupplement
            match = ShipmentSupplement.objects.filter(customer_card_key=str(code or "").strip().upper()).first()
            if match:
                raise DRFValidationError({"code": f"此卡已随 {match.batch.shipment_no} 出货，请从「无订单补货」查询原包。"})
        try:
            scanned, active = find_process_card(code)
        except ValueError as exc:
            message = str(exc)
            if message == "该流程卡尚未登记。":
                return Response(
                    {
                        "found": False,
                        "card_no": str(code or "").strip().upper(),
                        "binding_required": True,
                    }
                )
            raise DRFValidationError({"code": message}) from exc
        context = {"request": request}
        scanned_data = ProcessCardScanSerializer(scanned, context=context).data
        return Response(
            {
                "found": True,
                "scanned_card": scanned_data,
                "active_card": scanned_data if scanned.pk == active.pk else ProcessCardScanSerializer(active, context=context).data,
                "was_replaced": scanned.pk != active.pk,
                "replacement_notice": (
                    f"旧卡已作废，请使用补卡 {active.card_no}。"
                    if scanned.pk != active.pk
                    else ""
                ),
                "binding_required": not hasattr(active, "unit_binding"),
            }
        )

    @extend_schema(
        request=ProcessCardReplaceRequestSerializer,
        responses=ProcessCardSerializer,
    )
    @action(detail=True, methods=["post"], url_path="replace")
    def replace(self, request, pk=None):
        card = self.get_object()
        payload = ProcessCardReplaceRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            replacement = replace_process_card(
                card,
                payload.validated_data["new_card_no"],
                notes=payload.validated_data.get("notes", ""),
                created_by=request.user,
            )
        except ValueError as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        return Response(self.get_serializer(replacement).data, status=201)

    @action(detail=True, methods=["get"])
    def timeline(self, request, pk=None):
        card = self.get_object()
        batches = QualityShipmentBatch.objects.filter(
            Q(lines__process_card__tracking_id=card.tracking_id)
            | Q(process_card_bindings__process_card__tracking_id=card.tracking_id)
            | Q(rework_cases__process_card__tracking_id=card.tracking_id)
        ).distinct().order_by("shipment_date", "id")
        cases = QualityReworkCase.objects.filter(
            process_card__tracking_id=card.tracking_id
        ).order_by("opened_on", "id")
        return Response({"card_id": card.pk, "events": [
            *({"type": "shipment", "id": b.pk, "shipment_no": b.shipment_no, "date": b.shipment_date, "status": b.status, "net_weight_kg": str(b.net_weight_kg)} for b in batches),
            *({"type": "rework", "id": c.pk, "case_no": c.case_no, "date": c.opened_on, "status": c.status, "origin": c.origin} for c in cases),
        ]})

    @action(detail=True, methods=["get"], url_path="rework-timeline")
    def rework_timeline(self, request, pk=None):
        card = self.get_object()
        cases = QualityReworkCaseViewSet.queryset.filter(
            process_card__tracking_id=card.tracking_id
        ).order_by("opened_on", "id")
        return Response(QualityReworkCaseSerializer(cases, many=True, context={"request": request}).data)

    @action(detail=True, methods=["get"], url_path="shipment-trace")
    @extend_schema(responses=dict)
    def shipment_trace(self, request, pk=None):
        return Response(build_card_shipment_trace(self.get_object()))


class QualityShipmentLineViewSet(WorkflowModelViewSet):
    serializer_class = QualityShipmentLineSerializer

    def get_queryset(self):
        return QualityShipmentLine.objects.select_related("batch", "process_card", "process_card__order").all()

    def perform_create(self, serializer):
        batch = serializer.validated_data.get("batch")
        if batch is None:
            raise DRFValidationError({"batch_id": "创建出货明细必须指定草稿批次。"})
        if batch.status != QualityShipmentBatch.Status.DRAFT:
            raise DRFValidationError({"batch": "只有草稿批次可以新增明细。"})
        serializer.save()

    def perform_update(self, serializer):
        if serializer.instance.batch.status != QualityShipmentBatch.Status.DRAFT:
            raise DRFValidationError({"batch": "已确认或已作废的出货明细不能修改。"})
        target_batch = serializer.validated_data.get("batch", serializer.instance.batch)
        if target_batch.status != QualityShipmentBatch.Status.DRAFT:
            raise DRFValidationError({"batch": "出货明细只能保存在草稿批次中。"})
        serializer.save()


class QualityShippingCandidatesView(APIView):
    """Return exact-match orders that still have quantity available to ship.

    The endpoint deliberately uses equality predicates for specification,
    material, and order number.  A fuzzy match can silently associate a
    shipment with the wrong customer specification, so callers receive the
    complete exact candidate set and choose the row explicitly.
    """

    @extend_schema(responses=dict)
    def get(self, request):
        params = request.query_params
        queryset = QualityOrder.objects.select_related(
            "product_specification", "created_by"
        ).filter(status=QualityOrder.Status.OPEN)
        specification = str(params.get("specification", "") or "").strip()
        material = str(params.get("material", "") or "").strip()
        order_no = str(params.get("order_no", "") or "").strip()
        if specification:
            queryset = queryset.filter(specification__iexact=specification)
        if material:
            queryset = queryset.filter(material__iexact=material)
        if order_no:
            queryset = queryset.filter(order_no__iexact=order_no)
        q = str(params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(order_no__icontains=q)
                | Q(item_no__icontains=q)
                | Q(product_name__icontains=q)
                | Q(specification__icontains=q)
                | Q(material__icontains=q)
            )
        # One shared balance service keeps the dropdown, order detail and
        # confirmation-time allocator in agreement, including customer returns
        # and pre-weight-workflow shipment records.
        order_ids = list(queryset.values_list("id", flat=True))
        delivered_by_order = delivered_quantities_by_order(order_ids)
        candidates = []
        for order in queryset.order_by(
            F("due_date").asc(nulls_last=True),
            F("order_date").asc(nulls_last=True),
            "id",
        ):
            shipped = int(delivered_by_order.get(order.pk, 0) or 0)
            remaining = max(0, int(order.order_quantity or 0) - shipped)
            if remaining <= 0:
                continue
            candidates.append((order, remaining))

        def serialize_candidates(items):
            rows = []
            for order, remaining in items:
                # A manually corrected value from the last confirmed shipment is
                # the authoritative default. Only fall back to an older process
                # card snapshot when ERP has never saved a product unit weight.
                unit_record = latest_saved_product_unit_weight(
                    product_specification_id=order.product_specification_id,
                    specification=order.specification,
                    material=order.material,
                )
                unit = unit_record.unit_weight_g if unit_record else None
                if unit is None:
                    card = (
                        ProcessCard.objects.filter(order_id=order.pk)
                        .exclude(status=ProcessCard.Status.CANCELLED)
                        .exclude(unit_weight_g__isnull=True)
                        .order_by("-received_on", "-id")
                        .first()
                    )
                    unit = card.unit_weight_g if card else None
                rows.append(
                    {
                        "id": order.pk,
                        "order_id": order.pk,
                        "order": QualityOrderSerializer(
                            order,
                            context={
                                "request": request,
                                "delivered_quantities_by_order": delivered_by_order,
                            },
                        ).data,
                        "order_no": order.order_no,
                        "item_no": order.item_no,
                        "batch_no": order.batch_no,
                        "product_code": order.product_code,
                        "product_name": order.product_name,
                        "specification": order.specification,
                        "material": order.material,
                        "remaining_quantity": remaining,
                        "remaining_weight_kg": (
                            (Decimal(remaining) * Decimal(unit) / Decimal("1000")).quantize(Decimal("0.001"))
                            if unit else None
                        ),
                        "unit_weight_g": unit,
                        "product_specification_id": order.product_specification_id,
                        "is_candidate": True,
                    }
                )
            return rows

        page_size = params.get("page_size")
        if page_size is not None or params.get("page") is not None:
            paginator = QualityPagination()
            page = paginator.paginate_queryset(candidates, request, view=self)
            return paginator.get_paginated_response(serialize_candidates(page))
        return Response(serialize_candidates(candidates))


def _shipment_snapshot_value(value):
    """Convert model values to stable JSON primitives for audit snapshots."""

    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _shipment_batch_snapshot(batch, *, lines=None, bindings=None):
    """Capture the physical and accounting facts of a shipment batch."""

    if lines is None:
        lines = list(
            batch.lines.select_related("process_card", "order")
            .prefetch_related("order_allocations__order")
            .order_by("id")
        )
    if bindings is None:
        bindings = list(
            batch.process_card_bindings.select_related("process_card")
            .order_by("shipment_unit_no", "id")
        )
    batch_fields = (
        "id", "shipment_no", "shipment_date", "order_id",
        "product_specification_id", "product_name_snapshot",
        "specification_snapshot", "material_snapshot", "unit_weight_g",
        "single_batch_net_weight_kg", "process_card_shipment_quantity",
        "product_batch_count", "pieces_per_batch", "inspector_id", "status",
        "customer", "delivery_info", "backfill_reason", "notes",
    )
    result = {
        field: _shipment_snapshot_value(getattr(batch, field))
        for field in batch_fields
    }
    result["inspector_ids"] = list(batch.inspectors.values_list("id", flat=True))
    result["lines"] = []
    for line in lines:
        line_snapshot = {
            "id": line.pk,
            "process_card_id": line.process_card_id,
            "card_no": line.process_card.card_no if line.process_card_id else None,
            "order_id": line.order_id,
            "product_specification_id": line.product_specification_id,
            "specification_snapshot": line.specification_snapshot,
            "material_snapshot": line.material_snapshot,
            "net_weight_kg": _shipment_snapshot_value(line.net_weight_kg),
            "piece_quantity": line.piece_quantity,
            "unit_weight_g_snapshot": _shipment_snapshot_value(line.unit_weight_g_snapshot),
            "single_batch_net_weight_kg": _shipment_snapshot_value(line.single_batch_net_weight_kg),
            "process_card_shipment_quantity": line.process_card_shipment_quantity,
            "product_batch_count": line.product_batch_count,
            "pieces_per_batch": line.pieces_per_batch,
            "theoretical_weight_kg_snapshot": _shipment_snapshot_value(
                line.theoretical_weight_kg_snapshot
            ),
            "max_allowed_weight_kg_snapshot": _shipment_snapshot_value(
                line.max_allowed_weight_kg_snapshot
            ),
            "notes": line.notes,
            "order_allocations": [
                {
                    "id": allocation.pk,
                    "order_id": allocation.order_id,
                    "sequence": allocation.sequence,
                    "piece_start": allocation.piece_start,
                    "piece_end": allocation.piece_end,
                    "piece_quantity": allocation.piece_quantity,
                    "net_weight_kg": _shipment_snapshot_value(
                        allocation.net_weight_kg
                    ),
                    "is_overflow": allocation.is_overflow,
                    "order_no_snapshot": allocation.order_no_snapshot,
                    "item_no_snapshot": allocation.item_no_snapshot,
                    "specification_snapshot": allocation.specification_snapshot,
                    "material_snapshot": allocation.material_snapshot,
                }
                for allocation in line.order_allocations.all()
            ],
        }
        result["lines"].append(line_snapshot)
    result["process_card_bindings"] = [
        {
            "id": binding.pk,
            "process_card_id": binding.process_card_id,
            "card_no": binding.process_card.card_no,
            "shipment_unit_no": binding.shipment_unit_no,
            "piece_quantity": binding.piece_quantity,
            "net_weight_kg": _shipment_snapshot_value(binding.net_weight_kg),
        }
        for binding in bindings
    ]
    # Preserve actual work as audit evidence; a corrected scale reading is
    # not permission to proportionally rewrite measured rework outcomes.
    result["rework_attempts"] = [
        {key: _shipment_snapshot_value(value) for key, value in row.items()}
        for row in QualityReworkAttempt.objects.filter(
            Q(case__shipment_batch=batch) | Q(case__shipment_line__batch=batch)
        ).distinct().order_by("id").values(
            "id", "case_id", "attempt_no", "attempt_date", "rework_employee_id",
            "status", "input_quantity", "reworked_quantity", "recovered_quantity",
            "scrap_quantity", "input_weight_kg", "reworked_weight_kg",
            "recovered_weight_kg", "scrap_weight_kg",
        )
    ]
    return result


def _shipment_line_amend_payload(line):
    """Build a writable nested-line payload from an existing line row."""

    return {
        "_source_line_id": line.pk,
        "process_card_id": line.process_card_id,
        "order_id": line.order_id,
        "product_specification_id": line.product_specification_id,
        "specification_snapshot": line.specification_snapshot,
        "material_snapshot": line.material_snapshot,
        "net_weight_kg": line.net_weight_kg,
        "piece_quantity": line.piece_quantity,
        "unit_weight_g_snapshot": line.unit_weight_g_snapshot,
        "single_batch_net_weight_kg": line.single_batch_net_weight_kg,
        "process_card_shipment_quantity": line.process_card_shipment_quantity,
        "product_batch_count": line.product_batch_count,
        "pieces_per_batch": line.pieces_per_batch,
        "notes": line.notes,
    }


class QualityShipmentBatchViewSet(WorkflowModelViewSet):
    serializer_class = QualityShipmentBatchSerializer

    @staticmethod
    def require_standard_shipment(batch):
        if batch.supplement_kind:
            raise DRFValidationError({"detail": "无单补货请在原补货明细操作，不能走普通订单的出货更正。"})

    def get_object(self):
        batch = super().get_object()
        if self.request.method not in ("GET", "HEAD", "OPTIONS"):
            self.require_standard_shipment(batch)
        return batch

    def create(self, request, *args, **kwargs):
        """Create or resume a weighted shipment draft.

        The serializer safely reuses a draft with the same human-facing
        shipment number.  Return HTTP 200 for that resume path so clients can
        distinguish it from a newly-created draft (201) without guessing from
        the returned id.  Client-key idempotent retries retain the historical
        201 response for backward compatibility.
        """
        shipment_no = str(request.data.get("shipment_no") or request.data.get("batch_no") or "").strip()
        existing = None
        if shipment_no:
            existing = QualityShipmentBatch.objects.filter(
                shipment_no__iexact=shipment_no
            ).first()
        response = super().create(request, *args, **kwargs)
        if existing is not None and response.status_code == 201:
            response.status_code = 200
        return response

    def get_queryset(self):
        queryset = QualityShipmentBatch.objects.select_related(
            "inspector",
            "created_by",
            "order__product_specification__mold_model",
            "product_specification__mold_model",
        ).prefetch_related(
            "inspectors",
            "process_card_bindings__process_card__order",
            "lines__process_card__product_specification__mold_model",
            "lines__process_card__order__product_specification__mold_model",
            "lines__order__product_specification__mold_model",
            "lines__order_allocations__order",
            "lines__product_specification__mold_model",
        ).all()
        params = self.request.query_params
        q = str(params.get("q", "")).strip()
        if q:
            trace_batch_ids = batch_ids_for_card_query(q)
            queryset = queryset.filter(
                Q(shipment_no__icontains=q)
                | Q(pk__in=trace_batch_ids)
                | Q(client_key__icontains=q)
                | Q(customer__icontains=q)
                | Q(delivery_info__icontains=q)
                | Q(product_name_snapshot__icontains=q)
                | Q(specification_snapshot__icontains=q)
                | Q(material_snapshot__icontains=q)
                | Q(order__order_no__icontains=q)
                | Q(order__item_no__icontains=q)
                | Q(order__batch_no__icontains=q)
                | Q(order__product_code__icontains=q)
                | Q(order__product_name__icontains=q)
                | Q(order__specification__icontains=q)
                | Q(order__material__icontains=q)
                | Q(inspector__employee_no__icontains=q)
                | Q(inspector__name__icontains=q)
                | Q(inspectors__employee_no__icontains=q)
                | Q(inspectors__name__icontains=q)
                | Q(lines__process_card__source_order_no__icontains=q)
                | Q(lines__process_card__product_name_snapshot__icontains=q)
                | Q(lines__process_card__product_code_snapshot__icontains=q)
                | Q(lines__process_card__specification_snapshot__icontains=q)
                | Q(lines__process_card__material_snapshot__icontains=q)
                | Q(lines__process_card__order__order_no__icontains=q)
                | Q(lines__process_card__order__item_no__icontains=q)
                | Q(lines__process_card__order__batch_no__icontains=q)
                | Q(lines__process_card__order__product_code__icontains=q)
                | Q(lines__process_card__order__product_name__icontains=q)
                | Q(lines__process_card__order__specification__icontains=q)
                | Q(lines__process_card__order__material__icontains=q)
                | Q(lines__order__order_no__icontains=q)
                | Q(lines__order__item_no__icontains=q)
                | Q(lines__order__batch_no__icontains=q)
                | Q(lines__order__product_code__icontains=q)
                | Q(lines__order__product_name__icontains=q)
                | Q(lines__order_allocations__order_no_snapshot__icontains=q)
                | Q(lines__order_allocations__item_no_snapshot__icontains=q)
                | Q(lines__order_allocations__order__batch_no__icontains=q)
                | Q(lines__order_allocations__order__product_code__icontains=q)
                | Q(lines__order_allocations__order__product_name__icontains=q)
                | Q(lines__order_allocations__specification_snapshot__icontains=q)
                | Q(lines__order_allocations__material_snapshot__icontains=q)
                | Q(lines__specification_snapshot__icontains=q)
                | Q(lines__material_snapshot__icontains=q)
            ).distinct()
        date_from, date_to = _date_range(params)
        if date_from:
            queryset = queryset.filter(Q(shipment_date__gte=date_from) | Q(shipment_date__isnull=True))
        if date_to:
            queryset = queryset.filter(Q(shipment_date__lte=date_to) | Q(shipment_date__isnull=True))
        status = str(params.get("status", params.get("shipment_status", ""))).strip().upper()
        if status:
            if status not in QualityShipmentBatch.Status.values:
                raise DRFValidationError({"status": "无效的出货批次状态。"})
            queryset = queryset.filter(status=status)
        order_status = str(params.get("order_status", "")).strip().upper()
        if order_status:
            if order_status not in QualityOrder.Status.values:
                raise DRFValidationError({"order_status": "无效的订单状态。"})
            queryset = queryset.filter(
                Q(order__status=order_status)
                | Q(lines__order__status=order_status)
                | Q(lines__order_allocations__order__status=order_status)
                | Q(lines__process_card__order__status=order_status)
            ).distinct()

        delivery_status = str(params.get("delivery_status", "")).strip().upper()
        if delivery_status:
            valid_delivery_statuses = {"UNSHIPPED", "PARTIAL", "SHIPPED", "CANCELLED"}
            if delivery_status not in valid_delivery_statuses:
                raise DRFValidationError({"delivery_status": "无效的订单出货状态。"})
            all_orders = list(
                QualityOrder.objects.only("id", "status", "order_quantity")
            )
            delivery_by_order = _order_delivery_statuses(all_orders)
            matching_order_ids = [
                order_id
                for order_id, value in delivery_by_order.items()
                if value == delivery_status
            ]
            queryset = queryset.filter(
                Q(order_id__in=matching_order_ids)
                | Q(lines__order_id__in=matching_order_ids)
                | Q(lines__order_allocations__order_id__in=matching_order_ids)
                | Q(lines__process_card__order_id__in=matching_order_ids)
            ).distinct()

        due_from = _parsed_date(str(params.get("due_date_from", "")).strip(), "due_date_from")
        due_to = _parsed_date(str(params.get("due_date_to", "")).strip(), "due_date_to")
        if due_from and due_to and due_from > due_to:
            raise DRFValidationError({"due_date_to": "交期结束日期不能早于开始日期。"})
        if due_from or due_to:
            # Keep both bounds on the same associated order.  Applying the
            # lower and upper bounds in separate filters lets two different
            # lines satisfy opposite sides of the range in a multi-order batch.
            due_filter = Q()
            for field in (
                "order__due_date",
                "lines__order__due_date",
                "lines__order_allocations__order__due_date",
                "lines__process_card__order__due_date",
            ):
                lookups = {}
                if due_from:
                    lookups[f"{field}__gte"] = due_from
                if due_to:
                    lookups[f"{field}__lte"] = due_to
                due_filter |= Q(**lookups)
            queryset = queryset.filter(due_filter).distinct()

        specification = str(params.get("specification", "")).strip()
        material = str(params.get("material", "")).strip()
        product_filter = _weighted_product_filter(specification, material)
        if product_filter is not None:
            queryset = queryset.filter(product_filter).distinct()

        order_value = str(
            params.get(
                "order",
                params.get("order_no", params.get("order_id", "")),
            )
        ).strip()
        if order_value:
            order_filter = (
                Q(order__order_no__iexact=order_value)
                | Q(order__item_no__iexact=order_value)
                | Q(order__batch_no__iexact=order_value)
                | Q(lines__order__order_no__iexact=order_value)
                | Q(lines__order__item_no__iexact=order_value)
                | Q(lines__order__batch_no__iexact=order_value)
                | Q(lines__order_allocations__order_no_snapshot__iexact=order_value)
                | Q(lines__order_allocations__item_no_snapshot__iexact=order_value)
                | Q(lines__order_allocations__order__batch_no__iexact=order_value)
                | Q(lines__process_card__order__order_no__iexact=order_value)
                | Q(lines__process_card__order__item_no__iexact=order_value)
                | Q(lines__process_card__order__batch_no__iexact=order_value)
            )
            if order_value.isdigit():
                order_id = int(order_value)
                order_filter |= (
                    Q(order_id=order_id)
                    | Q(lines__order_id=order_id)
                    | Q(lines__order_allocations__order_id=order_id)
                    | Q(lines__process_card__order_id=order_id)
                )
            queryset = queryset.filter(order_filter).distinct()

        inspector_value = str(params.get("inspector", params.get("employee", ""))).strip()
        if inspector_value:
            inspector_filter = (
                Q(inspector__employee_no__iexact=inspector_value)
                | Q(inspector__name__icontains=inspector_value)
                | Q(inspectors__employee_no__iexact=inspector_value)
                | Q(inspectors__name__icontains=inspector_value)
            )
            if inspector_value.isdigit():
                inspector_id = int(inspector_value)
                inspector_filter |= Q(inspector_id=inspector_id) | Q(inspectors__id=inspector_id)
            queryset = queryset.filter(inspector_filter).distinct()

        ordering = str(params.get("ordering", "")).strip()
        if ordering in {"due_date", "-due_date"}:
            # A shipment batch can reference orders at three levels.  Use its
            # earliest linked due date as the row's due date for both ascending
            # and descending sorts so the batch list matches the unified ledger.
            queryset = queryset.annotate(
                _batch_due_date=F("order__due_date"),
                _line_due_date=Min("lines__order__due_date"),
                _allocation_due_date=Min(
                    "lines__order_allocations__order__due_date"
                ),
                _card_due_date=Min("lines__process_card__order__due_date"),
            ).annotate(
                _earliest_due_date=Case(
                    When(
                        _batch_due_date__isnull=True,
                        _line_due_date__isnull=True,
                        _allocation_due_date__isnull=True,
                        _card_due_date__isnull=True,
                        then=Value(None, output_field=DateField()),
                    ),
                    default=Least(
                        Coalesce("_batch_due_date", Value(date.max)),
                        Coalesce("_line_due_date", Value(date.max)),
                        Coalesce("_allocation_due_date", Value(date.max)),
                        Coalesce("_card_due_date", Value(date.max)),
                    ),
                    output_field=DateField(),
                )
            )
        ordering_map = {
            "shipment_date": F("shipment_date").asc(nulls_last=True),
            "-shipment_date": F("shipment_date").desc(nulls_last=True),
            "due_date": F("_earliest_due_date").asc(nulls_last=True),
            "-due_date": F("_earliest_due_date").desc(nulls_last=True),
            "created_at": "created_at",
            "-created_at": "-created_at",
            "shipment_no": "shipment_no",
            "-shipment_no": "-shipment_no",
        }
        primary_ordering = ordering_map.get(
            ordering, F("shipment_date").desc(nulls_last=True)
        )
        return queryset.order_by(primary_ordering, "-id")

    @extend_schema(
        request=ProcessCardBindingRequestSerializer,
        responses=QualityShipmentBatchSerializer,
    )
    @action(detail=True, methods=["post"], url_path="bind-process-cards")
    def bind_process_cards(self, request, pk=None):
        payload = ProcessCardBindingRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        batch = self.get_object()
        try:
            bind_process_cards_to_batch(
                batch,
                payload.validated_data["cards"],
                created_by=request.user,
            )
        except ValueError as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        batch = self.get_queryset().get(pk=batch.pk)
        return Response(self.get_serializer(batch).data)

    @staticmethod
    def _amend_payload(request_data):
        """Return a mutable copy of a JSON/QueryDict request payload."""

        if hasattr(request_data, "dict") and not isinstance(request_data, dict):
            # DRF's JSONParser returns a plain dict.  QueryDict is mostly used
            # by old browser clients; ``dict`` preserves repeated list values
            # poorly, so copy its keys explicitly below.
            payload = {}
            for key in request_data.keys():
                value = request_data.getlist(key)
                payload[key] = value if len(value) != 1 else value[0]
        else:
            payload = dict(request_data or {})
        return deepcopy(payload)

    @staticmethod
    def _amend_binding_entries(payload, old_lines, old_bindings):
        """Preserve omitted bindings while remapping cards changed by lines."""

        explicit = "process_card_bindings" in payload or "cards" in payload
        if "process_card_bindings" not in payload and "cards" in payload:
            payload["process_card_bindings"] = payload.pop("cards")
        if explicit:
            entries = payload.get("process_card_bindings")
            if entries is None:
                entries = []
            normalized = []
            for raw in entries:
                if not isinstance(raw, dict):
                    raise DRFValidationError(
                        {
                            "process_card_bindings": (
                                "每张流程卡绑定必须包含卡号和物理批号。"
                            )
                        }
                    )
                item = dict(raw or {})
                if "card_no" not in item:
                    item["card_no"] = item.get("process_card_no") or item.get("code")
                normalized.append(item)
            payload["process_card_bindings"] = normalized
            return True

        # No binding field means "keep the current physical identity".  A
        # line-level card replacement should move that identity to the new
        # card at the same physical unit, while clearing a line card removes
        # the corresponding old binding.  Unrelated quick-entry bindings are
        # retained unchanged.
        entries = [
            {
                "card_no": binding.process_card.card_no,
                "shipment_unit_no": binding.shipment_unit_no,
                "order_id": binding.process_card.order_id,
            }
            for binding in old_bindings
        ]
        line_payloads = payload.get("lines") or []
        binding_by_old_card = {
            binding.process_card_id: {
                "card_no": binding.process_card.card_no,
                "shipment_unit_no": binding.shipment_unit_no,
                "order_id": binding.process_card.order_id,
            }
            for binding in old_bindings
        }
        old_line_by_index = {
            index: line for index, line in enumerate(old_lines)
        }
        for index, item in enumerate(line_payloads):
            old_line = old_line_by_index.get(index)
            if old_line is None or not old_line.process_card_id:
                continue
            if "process_card_id" not in item:
                continue
            try:
                new_card_id = int(item.get("process_card_id")) if item.get("process_card_id") is not None else None
            except (TypeError, ValueError):
                new_card_id = None
            if new_card_id == old_line.process_card_id:
                continue
            old_binding = binding_by_old_card.get(old_line.process_card_id)
            if old_binding is None:
                continue
            entries = [
                entry
                for entry in entries
                if not (
                    str(entry.get("card_no", "")).strip().casefold()
                    == str(old_binding.get("card_no", "")).strip().casefold()
                    and int(entry.get("shipment_unit_no") or 0)
                    == int(old_binding.get("shipment_unit_no") or 0)
                )
            ]
            if new_card_id is not None:
                new_card = ProcessCard.objects.filter(pk=new_card_id).first()
                if new_card is not None:
                    entries.append(
                        {
                            "card_no": new_card.card_no,
                            "shipment_unit_no": (
                                item.get("_shipment_unit_no")
                                or item.get("shipment_unit_no")
                                or old_binding["shipment_unit_no"]
                            ),
                            "order_id": item.get("order_id") or new_card.order_id,
                        }
                    )
        payload["process_card_bindings"] = entries
        return False

    @staticmethod
    def _amend_downstream(batch, line_ids, *, allow_amend=False):
        """Lock and report every immutable fact that points at this batch."""

        from .models import ShipmentSupplementDeliveryAdjustment

        if ShipmentSupplementDeliveryAdjustment.objects.filter(origin__batch=batch).exists():
            raise DRFValidationError({"detail": "该出货已有原货不抵交付的核对记录，不能直接修订或作废。"})
        case_filter = Q(shipment_batch_id=batch.pk)
        if line_ids:
            case_filter |= Q(shipment_line_id__in=line_ids)
        # A process card can have an older, unrelated internal-rework or
        # shipment history.  Card identity alone therefore must not block a
        # correction of this batch; only rows that point at this exact batch
        # or one of its physical lines are downstream facts of this posting.
        cases = list(
            QualityReworkCase.objects.select_for_update()
            .filter(case_filter)
            .distinct()
        )
        case_ids = [case.pk for case in cases]
        # Explicitly lock attempts too.  Attempts are reached through cases,
        # but locking the rows makes the amend/void decision stable if a
        # rework worker is writing a round concurrently.
        if case_ids:
            list(
                QualityReworkAttempt.objects.select_for_update().filter(
                    case_id__in=case_ids
                )
            )
        return_alloc_filter = Q()
        if line_ids:
            return_alloc_filter |= Q(shipment_line_id__in=line_ids)
            return_alloc_filter |= Q(
                shipment_order_allocation__shipment_line_id__in=line_ids
            )
        if return_alloc_filter:
            return_allocations = list(
                QualityReturnAllocation.objects.select_for_update().filter(
                    return_alloc_filter
                )
            )
        else:
            return_allocations = []
        if (cases or return_allocations) and not allow_amend:
            detail = []
            if cases:
                detail.append(f"{len(cases)}条返工/退货记录")
            if return_allocations:
                detail.append(f"{len(return_allocations)}条退货分配")
            raise DRFValidationError(
                {
                    "detail": (
                        "该出货已产生下游关联（"
                        + "、".join(detail)
                        + "），为保留审计链不能修订或作废。请先处理下游记录。"
                    )
                }
            )
        return cases, return_allocations

    @staticmethod
    def _restore_amended_returns(
        batch,
        lines,
        cases,
        removed_units,
        line_replacements,
    ):
        """Reconnect return facts after confirmed shipment lines are replayed.

        Confirmed-shipment amendment intentionally rebuilds physical lines and
        order allocations.  Customer-return records remain the audit history;
        this method points them at the rebuilt package and refreshes their
        quantity/weight snapshots.  If the exact returned package was deleted,
        an unfinished return with no registered actual work is cancelled.
        Deletion that would orphan registered work is rejected until an
        explicit work-correction workflow can preserve its attribution.
        """

        removed = sorted({int(value) for value in removed_units if int(value) > 0})
        terminal = {
            QualityReworkCase.Status.RESHIPPED,
            QualityReworkCase.Status.SCRAPPED,
            QualityReworkCase.Status.CANCELLED,
        }
        for stale_case in cases:
            old_line_id = stale_case.shipment_line_id
            case = QualityReworkCase.objects.select_for_update().get(pk=stale_case.pk)
            has_actual_work = case.attempts.exists()
            old_unit = case.shipment_unit_no
            if old_unit is not None and old_unit in removed:
                if has_actual_work:
                    raise DRFValidationError({"removed_shipment_units": "该包已有实际返工作业，不能删除其来源。可更正原单数值并保留作业原值；来源作废须另走作业更正方案。"})
                updates = {
                    "shipment_line": None,
                    "shipment_unit_no": None,
                    "is_current_return": False,
                    "updated_at": timezone.now(),
                    "notes": "\n".join(
                        value
                        for value in (
                            str(case.notes or "").strip(),
                            f"原出货第{old_unit}包已在出货纠正中删除。",
                        )
                        if value
                    ),
                }
                if case.status not in terminal and not has_actual_work:
                    updates["status"] = QualityReworkCase.Status.CANCELLED
                    updates["closed_on"] = timezone.localdate()
                QualityReworkCase.objects.filter(pk=case.pk).update(**updates)
                continue

            if old_unit is None:
                representative = line_replacements.get(old_line_id)
                if representative is None:
                    if has_actual_work:
                        raise DRFValidationError({"lines": "该明细已有实际返工作业，不能删除其来源。请保留原明细进行更正。"})
                    updates = {
                        "shipment_line": None,
                        "is_current_return": False,
                        "updated_at": timezone.now(),
                        "notes": "\n".join(
                            value
                            for value in (
                                str(case.notes or "").strip(),
                                "原出货明细已在出货纠正中删除。",
                            )
                            if value
                        ),
                    }
                    if case.status not in terminal and not has_actual_work:
                        updates["status"] = QualityReworkCase.Status.CANCELLED
                        updates["closed_on"] = timezone.localdate()
                    QualityReworkCase.objects.filter(pk=case.pk).update(**updates)
                    continue
                QualityReworkCase.objects.filter(pk=case.pk).update(
                    shipment_line=representative,
                    updated_at=timezone.now(),
                )
                if (
                    case.origin == QualityReworkCase.Origin.CUSTOMER_RETURN
                    and case.affected_quantity
                    and case.affected_weight_kg is not None
                ):
                    QualityReturnAllocation.objects.create(
                        case=case,
                        shipment_line=representative,
                        piece_quantity=case.affected_quantity,
                        net_weight_kg=case.affected_weight_kg,
                    )
                continue

            new_unit = old_unit - sum(1 for value in removed if value < old_unit)
            try:
                group, allocations = shipment_unit_allocations(
                    batch,
                    new_unit,
                    lines=lines,
                )
            except ValueError:
                if has_actual_work:
                    raise DRFValidationError({"lines": "更正后的包装布局无法对应已登记返工作业，不能自动断开来源。请保留原包结构后重试。"})
                # A direct API caller may replace the entire physical layout
                # without supplying removed unit numbers.  Preserve the case
                # as historical evidence but do not leave stale line FKs.
                QualityReworkCase.objects.filter(pk=case.pk).update(
                    shipment_line=None,
                    shipment_unit_no=None,
                    is_current_return=False,
                    status=(
                        case.status
                        if case.status in terminal or has_actual_work
                        else QualityReworkCase.Status.CANCELLED
                    ),
                    closed_on=(
                        case.closed_on
                        if case.status in terminal or has_actual_work
                        else timezone.localdate()
                    ),
                    updated_at=timezone.now(),
                )
                continue

            representative = allocations[0]["shipment_line"]
            quantity = int(group["pieces_per_batch"])
            weight = Decimal(group["single_batch_net_weight_kg"])
            notes = case.notes
            if has_actual_work and (
                case.affected_quantity != quantity or case.affected_weight_kg != weight
            ):
                notes = "\n".join(filter(None, [
                    str(notes or "").strip(),
                    f"原出货更正：退回基数由{case.affected_quantity}件/{case.affected_weight_kg}kg"
                    f"调整为{quantity}件/{weight}kg；已登记返工作业保留原值，不按比例重算。",
                ]))
            QualityReworkCase.objects.filter(pk=case.pk).update(
                shipment_line=representative,
                shipment_unit_no=new_unit,
                affected_quantity=quantity,
                affected_weight_kg=weight,
                notes=notes,
                updated_at=timezone.now(),
            )
            for allocation in allocations:
                QualityReturnAllocation.objects.create(
                    case=case,
                    shipment_line=allocation["shipment_line"],
                    shipment_order_allocation=allocation.get(
                        "shipment_order_allocation"
                    ),
                    piece_quantity=allocation["piece_quantity"],
                    net_weight_kg=allocation["net_weight_kg"],
                )

    @staticmethod
    def _apply_explicit_binding_line_intent(
        line_payloads, old_lines, old_bindings, binding_entries
    ):
        """Prevent an old line card from recreating a cleared/replaced scan.

        Process-card shipment lines are automatically bound during normal
        confirmation.  During a correction, however, an explicit binding
        list is the operator's authoritative physical-card choice.  If that
        choice differs from the card still attached to a rebuilt line, turn
        the line into an order-linked physical fact before replaying confirm;
        the binding service will then create or attach exactly the requested
        card without the automatic old-card binding racing it.
        """

        desired_by_unit = {}
        for entry in binding_entries:
            try:
                unit_no = int(entry.get("shipment_unit_no"))
            except (AttributeError, TypeError, ValueError):
                continue
            desired_by_unit[unit_no] = str(entry.get("card_no") or "").strip().casefold()
        old_unit_by_card = {
            binding.process_card_id: binding.shipment_unit_no
            for binding in old_bindings
        }
        old_lines_by_id = {line.pk: line for line in old_lines}
        current_card_ids = set()
        for item in line_payloads:
            value = item.get("process_card_id")
            if value in (None, ""):
                continue
            try:
                current_card_ids.add(int(value))
            except (TypeError, ValueError):
                # Leave malformed values untouched so the normal nested-line
                # serializer can return its field-specific 400 response.
                continue
        current_codes = dict(
            ProcessCard.objects.filter(pk__in=current_card_ids).values_list(
                "id", "card_no"
            )
        )
        for index, item in enumerate(line_payloads):
            current_card_id = item.get("process_card_id")
            if current_card_id in (None, ""):
                continue
            try:
                current_card_id = int(current_card_id)
            except (TypeError, ValueError):
                continue
            source_line_id = item.get("_source_line_id")
            old_line = old_lines_by_id.get(source_line_id)
            if old_line is None and index < len(old_lines):
                old_line = old_lines[index]
            unit_no = item.get("_shipment_unit_no")
            if unit_no in (None, ""):
                unit_no = old_unit_by_card.get(
                    old_line.process_card_id if old_line else current_card_id
                )
            try:
                unit_no = int(unit_no) if unit_no not in (None, "") else index + 1
            except (TypeError, ValueError):
                unit_no = index + 1
            desired_code = desired_by_unit.get(unit_no)
            current_code = str(current_codes.get(current_card_id) or "").strip().casefold()
            if desired_code == current_code:
                continue
            if item.get("order_id") in (None, "") and old_line is not None:
                item["order_id"] = old_line.order_id or (
                    old_line.process_card.order_id
                    if old_line.process_card_id
                    else None
                )
            item["process_card_id"] = None

    @action(detail=True, methods=["post"], url_path="amend")
    @extend_schema(
        request=QualityShipmentBatchAmendRequestSerializer,
        responses=QualityShipmentBatchSerializer,
    )
    def amend(self, request, pk=None):
        """Atomically correct a confirmed shipment and replay its posting.

        Confirmed rows are never edited in place through PATCH.  This action
        keeps the batch identity, records an audit snapshot, temporarily
        reopens the physical facts inside one transaction, and then invokes
        the existing confirmation path so all quantity/weight/allocation
        guards remain in force.
        """

        envelope = QualityShipmentBatchAmendRequestSerializer(data=request.data)
        envelope.is_valid(raise_exception=True)
        reason = envelope.validated_data["amend_reason"]
        with transaction.atomic():
            batch = (
                QualityShipmentBatch.objects.select_for_update()
                .get(pk=pk)
            )
            self.require_standard_shipment(batch)
            if batch.status == QualityShipmentBatch.Status.VOID:
                raise DRFValidationError({"status": "已作废的出货批次不能再次修订。"})
            if batch.status != QualityShipmentBatch.Status.CONFIRMED:
                raise DRFValidationError(
                    {"status": "只有已确认的出货批次可以使用修订接口。"}
                )
            old_lines = list(
                QualityShipmentLine.objects.select_for_update()
                .select_related("process_card", "order")
                .filter(batch=batch)
                .order_by("id")
            )
            old_line_ids = [line.pk for line in old_lines]
            old_lines_by_id = {line.pk: line for line in old_lines}
            old_card_ids = {line.process_card_id for line in old_lines if line.process_card_id}
            old_bindings = list(
                ProcessCardUnitBinding.objects.select_for_update()
                .select_related("process_card")
                .filter(shipment_batch=batch)
                .order_by("shipment_unit_no", "id")
            )
            old_card_ids.update(binding.process_card_id for binding in old_bindings)
            old_order_ids = {
                line.order_id or (line.process_card.order_id if line.process_card_id else None)
                for line in old_lines
            }
            old_order_ids.update(
                QualityShipmentOrderAllocation.objects.filter(
                    shipment_line_id__in=old_line_ids
                ).values_list("order_id", flat=True)
            )
            old_order_ids.discard(None)
            downstream_cases, downstream_allocations = self._amend_downstream(
                batch,
                old_line_ids,
                allow_amend=True,
            )
            before = _shipment_batch_snapshot(
                batch, lines=old_lines, bindings=old_bindings
            )

            payload = self._amend_payload(request.data)
            removed_units = envelope.validated_data.get(
                "removed_shipment_units", []
            )
            supplied_lines = "lines" in payload
            raw_lines = payload.get("lines")
            if raw_lines is None:
                raw_lines = []
            if not isinstance(raw_lines, list):
                raise DRFValidationError({"lines": "明细必须是数组。"})
            if not supplied_lines:
                line_payloads = [
                    _shipment_line_amend_payload(line) for line in old_lines
                ]
            else:
                line_payloads = []
                for index, raw_line in enumerate(raw_lines):
                    if not isinstance(raw_line, dict):
                        raise DRFValidationError({"lines": "每条明细必须是对象。"})
                    raw_line_id = raw_line.get("line_id", raw_line.get("id"))
                    if raw_line_id not in (None, ""):
                        try:
                            source_line = old_lines_by_id.get(int(raw_line_id))
                        except (TypeError, ValueError):
                            source_line = None
                        if source_line is None:
                            raise DRFValidationError(
                                {"lines": f"出货明细 {raw_line_id} 不属于当前批次。"}
                            )
                    else:
                        source_line = old_lines[index] if index < len(old_lines) else None
                    base = (
                        _shipment_line_amend_payload(source_line)
                        if source_line is not None
                        else {}
                    )
                    raw_copy = deepcopy(raw_line)
                    raw_copy.pop("_source_line_id", None)
                    base.update(raw_copy)
                    line_payloads.append(base)
            if not line_payloads:
                raise DRFValidationError({"lines": "至少需要一条出货明细。"})

            # Resolve printed card numbers to the current card record.  The
            # original ProcessCard row remains immutable; replacing a scan
            # simply points this shipment line at the supplied active card.
            for item in line_payloads:
                # Existing ids are amendment-only identity hints.  Shipment
                # lines are replayed after validation, so nested serializers
                # must not treat them as writable model fields.
                item.pop("line_id", None)
                item.pop("id", None)
                marker = None
                marker_present = False
                for key in ("card_no", "process_card_no"):
                    if key in item:
                        marker = item.pop(key)
                        marker_present = True
                        break
                shipment_unit_no = item.pop("shipment_unit_no", None)
                if marker_present:
                    code = str(marker or "").strip()
                    if not code:
                        item["process_card_id"] = None
                    else:
                        try:
                            _scanned, current = find_process_card(code, lock=True)
                        except ValueError as exc:
                            raise DRFValidationError({"lines": str(exc)}) from exc
                        item["process_card_id"] = current.pk
                if shipment_unit_no is not None:
                    item["_shipment_unit_no"] = shipment_unit_no

            # Batch-level fields are the source of truth for the common
            # one-line form.  Copy them to its physical line so changing the
            # standard quantity, unit weight, repeat count, or measured weight
            # cannot leave a stale nested row behind.
            if len(line_payloads) == 1 and len(old_lines) == 1:
                item = line_payloads[0]
                direct_map = {
                    "order_id": "order_id",
                    "product_specification_id": "product_specification_id",
                    "specification_snapshot": "specification_snapshot",
                    "material_snapshot": "material_snapshot",
                    "single_batch_net_weight_kg": "single_batch_net_weight_kg",
                    "process_card_shipment_quantity": "process_card_shipment_quantity",
                    "product_batch_count": "product_batch_count",
                    "pieces_per_batch": "pieces_per_batch",
                    "piece_quantity": "piece_quantity",
                }
                for source, target in direct_map.items():
                    if source in payload:
                        item[target] = payload[source]
                if "unit_weight_g" in payload:
                    item["unit_weight_g_snapshot"] = payload["unit_weight_g"]
                elif "unit_weight_g_snapshot" in payload:
                    item["unit_weight_g_snapshot"] = payload["unit_weight_g_snapshot"]
                if "total_net_weight_kg" in payload:
                    item["net_weight_kg"] = payload["total_net_weight_kg"]
                elif "net_weight_kg" in payload:
                    item["net_weight_kg"] = payload["net_weight_kg"]
                elif "actual_weight_kg" in payload:
                    item["net_weight_kg"] = payload["actual_weight_kg"]
            # Preserve omitted physical bindings, while allowing an explicit
            # empty list to clear all optional scan bindings.
            payload["lines"] = line_payloads
            bindings_were_explicit = self._amend_binding_entries(
                payload, old_lines, old_bindings
            )
            binding_entries = deepcopy(
                payload.get("process_card_bindings", [])
            )
            if bindings_were_explicit:
                self._apply_explicit_binding_line_intent(
                    line_payloads, old_lines, old_bindings, binding_entries
                )
            source_line_ids = []
            for item in line_payloads:
                source_line_ids.append(item.pop("_source_line_id", None))
                item.pop("_shipment_unit_no", None)

            # Action-only and read-only response fields must not reach the
            # normal batch serializer.  ``client_key`` is immutable identity.
            for key in (
                "amend_reason", "reason", "void_reason", "status", "client_key",
                "created_by", "created_at", "updated_at", "actual_weight_kg",
                "shipped_quantity", "line_count", "date_pending", "warnings",
                "process_card_bindings", "cards",
                "removed_shipment_units",
            ):
                payload.pop(key, None)
            payload["lines"] = line_payloads
            if "backfill_reason" not in payload:
                payload["backfill_reason"] = batch.backfill_reason

            # Allocations and current bindings are derived facts.  Remove and
            # rebuild them only after downstream protection has passed; the
            # surrounding transaction restores everything on any validation
            # or confirmation error.
            if downstream_allocations:
                QualityReturnAllocation.objects.filter(
                    pk__in=[item.pk for item in downstream_allocations]
                ).delete()
            if downstream_cases:
                QualityReworkCase.objects.filter(
                    pk__in=[item.pk for item in downstream_cases]
                ).update(shipment_line=None, updated_at=timezone.now())
            QualityShipmentOrderAllocation.objects.filter(
                shipment_line_id__in=old_line_ids
            ).delete()
            ProcessCardUnitBinding.objects.filter(shipment_batch=batch).delete()
            QualityShipmentBatch.objects.filter(pk=batch.pk).update(
                status=QualityShipmentBatch.Status.DRAFT,
                updated_at=timezone.now(),
            )
            batch.status = QualityShipmentBatch.Status.DRAFT

            serializer = QualityShipmentBatchSerializer(
                batch,
                data=payload,
                partial=True,
                context={"request": request},
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

            # Metadata-only corrections must not silently repartition a
            # historical shipment under today's automatic matching rules.
            original = {row["id"]: row for row in before["lines"]}
            self._amend_preserved_allocations = {}
            replay_lines = list(batch.lines.order_by("id"))
            for index, source_id in enumerate(source_line_ids):
                old = original.get(int(source_id)) if source_id not in (None, "") else None
                new = replay_lines[index] if index < len(replay_lines) else None
                if old and new and old["order_allocations"] and (
                    old["piece_quantity"] == new.piece_quantity
                    and old["order_id"] == new.order_id
                    and old["process_card_id"] == new.process_card_id
                    and (old["product_specification_id"] is None or old["product_specification_id"] == new.product_specification_id)
                ):
                    self._amend_preserved_allocations[new.pk] = old["order_allocations"]

            # Replay the exact confirmation transaction.  A proxy request
            # keeps the original request immutable and supplies preserved or
            # explicitly replaced bindings to the existing implementation.
            # ``process_card_bindings`` was removed before serializer
            # validation because it is an action-only field.  Keep the
            # normalized copy above and pass it to confirmation here.  An
            # omitted field has already been expanded to the old bindings;
            # an explicitly supplied [] remains empty and therefore clears
            # every optional scan binding after the old rows were removed.
            confirm_data = (
                {"process_card_bindings": binding_entries}
                if binding_entries or bindings_were_explicit
                else {}
            )
            self.confirm(
                SimpleNamespace(user=request.user, data=confirm_data),
                pk=batch.pk,
            )

            refreshed = QualityShipmentBatch.objects.select_for_update().get(pk=batch.pk)
            new_lines = list(
                refreshed.lines.select_related("process_card", "order")
                .prefetch_related("order_allocations")
                .order_by("id")
            )
            line_replacements = {
                int(source_line_id): new_lines[index]
                for index, source_line_id in enumerate(source_line_ids)
                if source_line_id not in (None, "") and index < len(new_lines)
            }
            if downstream_cases:
                self._restore_amended_returns(
                    refreshed,
                    new_lines,
                    downstream_cases,
                    removed_units,
                    line_replacements,
                )
            new_card_ids = {
                line.process_card_id for line in new_lines if line.process_card_id
            }
            new_order_ids = set(old_order_ids)
            new_order_ids.update(
                line.order_id or (line.process_card.order_id if line.process_card_id else None)
                for line in new_lines
            )
            new_order_ids.update(
                QualityShipmentOrderAllocation.objects.filter(
                    shipment_line__batch=refreshed
                ).values_list("order_id", flat=True)
            )
            new_order_ids.discard(None)
            for card_id in old_card_ids | new_card_ids:
                card = ProcessCard.objects.filter(pk=card_id).first()
                if card is not None:
                    card.refresh_shipping_status()
            sync_order_status_from_delivery(
                new_order_ids,
                source="SHIPMENT",
                operator=request.user,
                reason_prefix=f"修订出货 {refreshed.shipment_no}。",
            )
            refreshed = QualityShipmentBatch.objects.select_for_update().get(pk=batch.pk)
            after = _shipment_batch_snapshot(refreshed)
            from flowcards.services import mark_sources_for_review
            mark_sources_for_review(refreshed, request.user, reason)
            QualityShipmentBatchRevision.objects.create(
                batch=refreshed,
                action=QualityShipmentBatchRevision.Action.AMEND,
                reason=reason,
                before_snapshot=before,
                after_snapshot=after,
                operator=request.user,
            )
            return Response(self.get_serializer(refreshed).data)

    @action(detail=True, methods=["post"], url_path="void-confirmed")
    @extend_schema(
        request=QualityShipmentBatchVoidConfirmedRequestSerializer,
        responses=QualityShipmentBatchSerializer,
    )
    def void_confirmed(self, request, pk=None):
        """Void a confirmed batch while retaining its posting audit facts."""

        envelope = QualityShipmentBatchVoidConfirmedRequestSerializer(data=request.data)
        envelope.is_valid(raise_exception=True)
        reason = envelope.validated_data["void_reason"]
        with transaction.atomic():
            batch = QualityShipmentBatch.objects.select_for_update().get(pk=pk)
            self.require_standard_shipment(batch)
            if batch.status == QualityShipmentBatch.Status.VOID:
                return Response(self.get_serializer(batch).data)
            if batch.status != QualityShipmentBatch.Status.CONFIRMED:
                raise DRFValidationError(
                    {"status": "只有已确认的出货批次可以使用确认作废接口。"}
                )
            lines = list(
                QualityShipmentLine.objects.select_for_update()
                .select_related("process_card", "order")
                .filter(batch=batch)
                .order_by("id")
            )
            line_ids = [line.pk for line in lines]
            card_ids = {line.process_card_id for line in lines if line.process_card_id}
            bindings = list(
                ProcessCardUnitBinding.objects.select_for_update()
                .select_related("process_card")
                .filter(shipment_batch=batch)
            )
            card_ids.update(binding.process_card_id for binding in bindings)
            order_ids = {
                line.order_id or (line.process_card.order_id if line.process_card_id else None)
                for line in lines
            }
            order_ids.update(
                QualityShipmentOrderAllocation.objects.filter(
                    shipment_line_id__in=line_ids
                ).values_list("order_id", flat=True)
            )
            order_ids.discard(None)
            self._amend_downstream(batch, line_ids)
            before = _shipment_batch_snapshot(batch, lines=lines, bindings=bindings)

            # A binding is the *current* physical identity, not the immutable
            # shipment posting.  Remove it so scans cannot treat a VOID batch
            # as an active outbound occurrence; the audit snapshot retains the
            # exact old binding.
            ProcessCardUnitBinding.objects.filter(shipment_batch=batch).delete()
            QualityShipmentBatch.objects.filter(pk=batch.pk).update(
                status=QualityShipmentBatch.Status.VOID,
                updated_at=timezone.now(),
            )
            batch.status = QualityShipmentBatch.Status.VOID
            for card_id in card_ids:
                card = ProcessCard.objects.filter(pk=card_id).first()
                if card is not None:
                    card.refresh_shipping_status()
            sync_order_status_from_delivery(
                order_ids,
                source="SHIPMENT",
                operator=request.user,
                reason_prefix=f"作废出货 {batch.shipment_no}。",
            )
            after = _shipment_batch_snapshot(batch, lines=lines, bindings=[])
            QualityShipmentBatchRevision.objects.create(
                batch=batch,
                action=QualityShipmentBatchRevision.Action.VOID,
                reason=reason,
                before_snapshot=before,
                after_snapshot=after,
                operator=request.user,
            )
            return Response(self.get_serializer(batch).data)

    @action(detail=True, methods=["post"])
    @quality_write_retry
    def confirm(self, request, pk=None):
        with transaction.atomic():
            batch = QualityShipmentBatch.objects.select_for_update().get(pk=pk)
            self.require_standard_shipment(batch)
            if batch.status == QualityShipmentBatch.Status.VOID:
                raise DRFValidationError({"status": "A void shipment batch cannot be confirmed."})
            if batch.status == QualityShipmentBatch.Status.CONFIRMED:
                raw_bindings = request.data.get("process_card_bindings")
                if raw_bindings is None:
                    raw_bindings = request.data.get("cards")
                if raw_bindings:
                    binding_payload = ProcessCardBindingRequestSerializer(
                        data={"cards": raw_bindings}
                    )
                    binding_payload.is_valid(raise_exception=True)
                    try:
                        bind_process_cards_to_batch(
                            batch,
                            binding_payload.validated_data["cards"],
                            created_by=request.user,
                        )
                    except ValueError as exc:
                        raise DRFValidationError(
                            {"process_card_bindings": str(exc)}
                        ) from exc
                if request.data.get("internal_sources"):
                    from flowcards.services import bind_sources
                    bind_sources(batch, request.data["internal_sources"], request.user)
                return Response(self.get_serializer(batch).data)
            # Confirmation is idempotent.  Mobile clients may retry after a
            # network timeout; a previously confirmed batch must not be
            # counted against itself a second time.
            if batch.status == QualityShipmentBatch.Status.CONFIRMED:
                return Response(self.get_serializer(batch).data)
            lines = list(
                batch.lines.select_for_update()
                .select_related(
                    "process_card__order", "order", "product_specification"
                )
                .order_by("id")
            )
            if not lines:
                raise DRFValidationError({"lines": "At least one shipment line is required."})
            process_card_ids = [
                line.process_card_id for line in lines if line.process_card_id
            ]
            duplicate_process_card_ids = {
                card_id
                for card_id in process_card_ids
                if process_card_ids.count(card_id) > 1
            }
            if duplicate_process_card_ids:
                duplicate_cards = list(
                    ProcessCard.objects.filter(pk__in=duplicate_process_card_ids)
                    .order_by("card_no")
                    .values_list("card_no", flat=True)
                )
                raise DRFValidationError(
                    {
                        "lines": (
                            "一张流程卡只能对应一包货，同一出货中不能重复："
                            + "、".join(duplicate_cards)
                        )
                    }
                )
            repeated_process_cards = [
                line.process_card.card_no
                for line in lines
                if line.process_card_id and int(line.product_batch_count or 1) != 1
            ]
            if repeated_process_cards:
                raise DRFValidationError(
                    {
                        "lines": (
                            "一张流程卡只能对应一包货；请将以下流程卡分别称重："
                            + "、".join(sorted(repeated_process_cards))
                        )
                    }
                )
            if batch.shipment_date is None:
                raise DRFValidationError({"shipment_date": "请先填写实际出货日期后再确认。"})
            inspectors = list(batch.inspectors.all())
            if not inspectors and batch.inspector_id:
                inspectors = [batch.inspector]
            invalid_inspectors = [
                employee.employee_no
                for employee in inspectors
                if not employee.is_active
                or employee.role
                not in (QualityEmployee.Role.INSPECTOR, QualityEmployee.Role.BOTH)
            ]
            if invalid_inspectors:
                raise DRFValidationError({"inspector_ids": "存在停用或岗位不符合的品检员：" + ", ".join(invalid_inspectors)})
            # Lock cards and check existing confirmed deliveries plus all lines
            # in this batch atomically.
            by_card = {}
            by_pieces = {}
            for line in lines:
                # Re-derive all historical values inside the confirmation
                # transaction.  Draft edits may have been made after the line
                # was first saved, and this is the point at which the immutable
                # unit/spec/material snapshot is committed.
                card = line.process_card
                order = line.order or (card.order if card else None)
                if not card and not order:
                    raise DRFValidationError({"lines": "每条出货明细必须关联流程卡或订单。"})
                unit = (
                    line.unit_weight_g_snapshot
                    or (card.unit_weight_g if card else None)
                    or batch.unit_weight_g
                )
                if unit:
                    if not card and line.unit_weight_g_snapshot is None:
                        # Rolling-upgrade drafts may carry the measured unit
                        # weight only on the batch header.  Allocation happens
                        # before the direct-line history save, so copy the
                        # authoritative fallback onto the in-memory line now.
                        line.unit_weight_g_snapshot = unit
                    self._normalize_repeat_line(line, unit)
                if card:
                    by_card.setdefault(card.pk, Decimal("0"))
                    by_card[card.pk] += Decimal(line.net_weight_kg)
                if line.piece_quantity is not None:
                    key = ("card", card.pk) if card else ("order", order.pk)
                    by_pieces.setdefault(key, 0)
                    by_pieces[key] += line.piece_quantity
            for card_id, incoming in by_card.items():
                card = ProcessCard.objects.select_for_update().get(pk=card_id)
                card_lines = [line for line in lines if line.process_card_id == card_id]
                # A manually entered line unit weight is a historical measured
                # value.  Fall back to the process-card snapshot only when the
                # line did not provide one.
                for line in card_lines:
                    if line.unit_weight_g_snapshot is None:
                        line.unit_weight_g_snapshot = card.unit_weight_g
                    if line.unit_weight_g_snapshot is None or line.unit_weight_g_snapshot <= 0:
                        raise DRFValidationError({"lines": f"流程卡 {card.card_no} 的成品单重必须大于 0。"})
                    self._normalize_repeat_line(line, line.unit_weight_g_snapshot)
                    quantity = int(line.piece_quantity or 0)
                    theoretical_quantity = int(
                        (
                            line.process_card_shipment_quantity
                            * int(line.product_batch_count or 1)
                            if line.process_card_shipment_quantity is not None
                            else quantity
                        )
                    )
                    line.theoretical_weight_kg_snapshot = (
                        Decimal(theoretical_quantity) * Decimal(line.unit_weight_g_snapshot) / Decimal("1000")
                    ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                    line.max_allowed_weight_kg_snapshot = (
                        line.theoretical_weight_kg_snapshot * Decimal("1.10")
                    ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                    self._save_line_history(
                        line, card=card, order=card.order, created_by=request.user,
                        measured_on=batch.shipment_date,
                    )
                # When the card was created before a unit weight was known,
                # the confirmed line measurement becomes its frozen shipping
                # snapshot.  This also keeps card status/remaining-weight
                # calculations meaningful after confirmation.
                card_unit = card.unit_weight_g or card_lines[0].unit_weight_g_snapshot
                if card.unit_weight_g is None and card_unit:
                    ProcessCard.objects.filter(pk=card.pk).update(
                        unit_weight_g=card_unit,
                        updated_at=timezone.now(),
                    )
                    card.unit_weight_g = card_unit
                # Legacy card rows have one fixed card total, so retain their
                # cumulative cap.  New repeated-weighing rows carry an
                # explicit per-batch standard and were already checked line by
                # line above; comparing their expanded multi-batch total to a
                # single old card quantity would incorrectly reject valid
                # entries (for example 105 pieces x 3 batches).
                legacy_card_lines = [
                    line for line in card_lines
                    if line.single_batch_net_weight_kg is None
                ]
                if legacy_card_lines:
                    legacy_incoming = sum(
                        (Decimal(line.net_weight_kg) for line in legacy_card_lines),
                        Decimal("0"),
                    )
                    max_card_weight = (
                        Decimal(card.quantity) * Decimal(card_unit) / Decimal("1000") * Decimal("1.10")
                    ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                    if card.delivered_net_weight_kg + legacy_incoming > max_card_weight:
                        raise DRFValidationError({"lines": f"流程卡 {card.card_no} 累计出货净重不能超过理论重量的110%。"})
                if ("card", card_id) in by_pieces and legacy_card_lines:
                    existing_pieces = QualityShipmentLine.objects.filter(process_card_id=card_id, batch__status=QualityShipmentBatch.Status.CONFIRMED).exclude(batch_id=batch.pk).aggregate(total=Sum("piece_quantity"))["total"] or 0
                    maximum_card_pieces = Decimal(card.quantity) * Decimal("1.10")
                    legacy_incoming_pieces = sum(
                        int(line.piece_quantity or 0) for line in legacy_card_lines
                    )
                    if (
                        existing_pieces
                        - card.returned_piece_quantity
                        + legacy_incoming_pieces
                        > maximum_card_pieces
                    ):
                        raise DRFValidationError({"lines": f"流程卡 {card.card_no} 累计出货件数不能超过卡上数量的110%。"})
            for line in lines:
                if line.process_card_id or not line.order_id:
                    continue
                order = line.order
                unit = line.unit_weight_g_snapshot or batch.unit_weight_g
                if unit is None or unit <= 0:
                    raise DRFValidationError({"lines": "自由出货明细必须填写大于 0 的成品单重。"})
                line.unit_weight_g_snapshot = unit
                self._normalize_repeat_line(line, unit)
                quantity = int(line.piece_quantity or 0)
                theoretical_quantity = int(
                    (
                        line.process_card_shipment_quantity
                        * int(line.product_batch_count or 1)
                        if line.process_card_shipment_quantity is not None
                        else quantity
                    )
                )
                line.theoretical_weight_kg_snapshot = (
                    Decimal(theoretical_quantity) * Decimal(unit) / Decimal("1000")
                ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                line.max_allowed_weight_kg_snapshot = (
                    line.theoretical_weight_kg_snapshot * Decimal("1.10")
                ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                self._save_line_history(
                    line, card=None, order=order, created_by=request.user,
                    measured_on=batch.shipment_date,
                )
            # Keep legacy batch-level repeat facts available to older clients
            # while retaining them on the single physical line as the source
            # of truth.  Unlike the previous logical-line split, no fields
            # need to be cleared from that physical package record.
            if len(lines) == 1:
                for field_name in (
                    "single_batch_net_weight_kg",
                    "process_card_shipment_quantity",
                    "product_batch_count",
                    "pieces_per_batch",
                ):
                    if getattr(batch, field_name) is None:
                        value = getattr(lines[0], field_name)
                        if value is not None:
                            setattr(batch, field_name, value)
            try:
                allocation_plans = build_shipment_line_allocation_plans(
                    lines, lock=True,
                    preserved_allocations=getattr(self, "_amend_preserved_allocations", None),
                )
            except ValueError as exc:
                raise DRFValidationError({"lines": str(exc)}) from exc
            allocation_rows = []
            for plan in allocation_plans:
                line = plan["shipment_line"]
                for item in plan["allocations"]:
                    order = item["order"]
                    allocation_rows.append(
                        QualityShipmentOrderAllocation(
                            shipment_line=line,
                            order=order,
                            sequence=item["sequence"],
                            piece_start=item["piece_start"],
                            piece_end=item["piece_end"],
                            piece_quantity=item["piece_quantity"],
                            net_weight_kg=item["net_weight_kg"],
                            is_overflow=item["is_overflow"],
                            order_no_snapshot=item.get("snapshots", {}).get("order_no_snapshot", order.order_no),
                            item_no_snapshot=item.get("snapshots", {}).get("item_no_snapshot", order.item_no),
                            specification_snapshot=item.get("snapshots", {}).get("specification_snapshot", order.specification),
                            material_snapshot=item.get("snapshots", {}).get("material_snapshot", order.material),
                        )
                    )
            QualityShipmentOrderAllocation.objects.bulk_create(allocation_rows)
            # Ensure batch-level context is also frozen for manually entered
            # rows, and preserve an exact product specification history.
            if lines:
                first = lines[0]
                if batch.order_id is None:
                    batch.order_id = first.order_id or (first.process_card.order_id if first.process_card_id else None)
                if batch.specification_snapshot == "":
                    batch.specification_snapshot = first.specification_snapshot
                if batch.material_snapshot == "":
                    batch.material_snapshot = first.material_snapshot
                if batch.unit_weight_g is None:
                    batch.unit_weight_g = first.unit_weight_g_snapshot
                if batch.product_specification_id is None:
                    batch.product_specification_id = first.product_specification_id
            batch.status = QualityShipmentBatch.Status.CONFIRMED
            batch.save()
            # Mirror a legacy inspector into the M2M when a batch was created
            # by an older client without inspector_ids.
            if not batch.inspectors.exists() and batch.inspector_id:
                batch.inspectors.add(batch.inspector_id)
            # A process-card line is one physical package.  Bind it to the
            # corresponding physical unit automatically so a later return can
            # be located by scanning the card without asking the operator to
            # choose the original shipment again.  Equal-weight quick entry
            # without process-card lines continues to use the optional binding
            # payload below and remains fully backward compatible.
            confirmed_lines = list(
                batch.lines.select_related(
                    "order", "process_card__order", "product_specification"
                )
                .prefetch_related("order_allocations__order")
                .order_by("id")
            )
            existing_binding_batches = dict(
                ProcessCardUnitBinding.objects.filter(
                    process_card_id__in=[
                        line.process_card_id
                        for line in confirmed_lines
                        if line.process_card_id
                    ]
                ).values_list("process_card_id", "shipment_batch_id")
            )
            automatic_bindings = []
            for group in shipment_return_groups(batch, lines=confirmed_lines):
                if group["total_batches"] != 1 or len(group["lines"]) != 1:
                    continue
                process_card = group["lines"][0].process_card
                if process_card is None:
                    continue
                # Historical APIs allowed a card to be shipped again after a
                # partial quantity return.  Do not silently move that old
                # binding here: the dedicated whole-package reship workflow
                # is the only operation authorised to move physical identity.
                # New cards (and idempotent confirmation of this same batch)
                # still receive their automatic binding below.
                binding_batch_id = existing_binding_batches.get(process_card.pk)
                if binding_batch_id is not None and binding_batch_id != batch.pk:
                    continue
                automatic_bindings.append(
                    {
                        "card_no": process_card.card_no,
                        "shipment_unit_no": group["first_unit_no"],
                        "order_id": process_card.order_id,
                    }
                )
            if automatic_bindings:
                try:
                    bind_process_cards_to_batch(
                        batch,
                        automatic_bindings,
                        created_by=request.user,
                    )
                except ValueError as exc:
                    raise DRFValidationError(
                        {"process_card_bindings": str(exc)}
                    ) from exc
            for card_id in by_card:
                ProcessCard.objects.get(pk=card_id).refresh_shipping_status()
            # Optional QR scans can be sent with the confirmation request.
            # Omitted physical units intentionally remain unbound.
            raw_bindings = request.data.get("process_card_bindings")
            if raw_bindings is None:
                raw_bindings = request.data.get("cards")
            if raw_bindings:
                binding_payload = ProcessCardBindingRequestSerializer(
                    data={"cards": raw_bindings}
                )
                binding_payload.is_valid(raise_exception=True)
                try:
                    bind_process_cards_to_batch(
                        batch,
                        binding_payload.validated_data["cards"],
                        created_by=request.user,
                    )
                except ValueError as exc:
                    raise DRFValidationError({"process_card_bindings": str(exc)}) from exc
            affected_order_ids = {
                item["order"].pk
                for plan in allocation_plans
                for item in plan["allocations"]
            }
            sync_order_status_from_delivery(
                affected_order_ids,
                source="SHIPMENT",
                operator=request.user,
                reason_prefix=f"确认出货 {batch.shipment_no}。",
            )
            if request.data.get("internal_sources"):
                from flowcards.services import bind_sources
                bind_sources(batch, request.data["internal_sources"], request.user)
        return Response(self.get_serializer(batch).data)

    @staticmethod
    def _split_allocation_weights(total_weight, quantities):
        """Split a three-decimal physical weight while preserving its sum."""

        total = Decimal(total_weight).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )
        quantities = [int(value) for value in quantities]
        if len(quantities) == 1:
            return [total]
        quantum = Decimal("0.001")
        if total < quantum * len(quantities):
            raise DRFValidationError(
                {
                    "lines": (
                        "本次净重过小，无法按当前重量精度分配给多个订单。"
                    )
                }
            )
        total_pieces = sum(quantities)
        remaining_weight = total
        result = []
        for index, quantity in enumerate(quantities[:-1]):
            remaining_lines = len(quantities) - index - 1
            proportional = (
                total * Decimal(quantity) / Decimal(total_pieces)
            ).quantize(quantum, rounding=ROUND_HALF_UP)
            maximum = remaining_weight - quantum * remaining_lines
            allocated = min(max(proportional, quantum), maximum)
            result.append(allocated)
            remaining_weight -= allocated
        result.append(remaining_weight)
        return result

    def _auto_allocate_direct_order_line(self, batch, lines, *, created_by):
        """Turn one physical direct-order row into order allocation rows."""

        if (
            len(lines) != 1
            or lines[0].process_card_id
            or not lines[0].order_id
        ):
            return lines, False
        source_line = lines[0]
        quantity = int(source_line.piece_quantity or 0)
        if quantity < 1:
            raise DRFValidationError({"lines": "本次出货件数必须大于0。"})
        unit_value = source_line.unit_weight_g_snapshot or batch.unit_weight_g
        if unit_value is None or Decimal(unit_value) <= 0:
            # Old drafts can predate both line- and batch-level unit snapshots.
            # Return the same business validation used by direct-order history
            # confirmation before any split attempts Decimal(None).
            raise DRFValidationError(
                {"lines": "自由出货明细必须填写大于 0 的成品单重。"}
            )
        source_line.unit_weight_g_snapshot = unit_value
        try:
            plan = build_order_allocation_plan(
                source_line.order, quantity, lock=True
            )
        except ValueError as exc:
            raise DRFValidationError({"lines": str(exc)}) from exc
        allocation_items = plan["allocations"]
        if plan["total_allocated_quantity"] != quantity:
            raise DRFValidationError({"lines": "自动分配件数与本次出货总数不一致。"})

        source_order = plan["source_order"]
        if (
            len(allocation_items) == 1
            and allocation_items[0]["order"].pk == source_order.pk
        ):
            # No matching order consumed any excess.  The source line retains
            # the original repeat-weighing facts and may exceed its order.
            return lines, False

        quantities = [item["allocated_quantity"] for item in allocation_items]
        weights = self._split_allocation_weights(
            source_line.net_weight_kg, quantities
        )
        if sum(weights, Decimal("0")) != Decimal(source_line.net_weight_kg):
            raise DRFValidationError({"lines": "自动分配净重与本次称重总数不一致。"})

        # Some older/mobile clients put repeat-weighing facts only on the
        # single line.  Allocation rows intentionally clear those fields, so
        # freeze every missing physical fact on the batch header first.
        for field_name in (
            "single_batch_net_weight_kg",
            "process_card_shipment_quantity",
            "product_batch_count",
            "pieces_per_batch",
        ):
            if getattr(batch, field_name) is None:
                value = getattr(source_line, field_name)
                if value is not None:
                    setattr(batch, field_name, value)

        original_notes = str(source_line.notes or "").strip()
        unit = Decimal(unit_value)
        source_label = source_order.order_no
        split_rows = []
        for index, (item, weight) in enumerate(zip(allocation_items, weights)):
            order = item["order"]
            allocated_quantity = int(item["allocated_quantity"])
            theoretical = (
                Decimal(allocated_quantity) * unit / Decimal("1000")
            ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            maximum = (theoretical * Decimal("1.10")).quantize(
                Decimal("0.001"), rounding=ROUND_HALF_UP
            )
            if order.pk == source_order.pk:
                notes = original_notes
                if plan["matching_allocated_quantity"]:
                    system_note = (
                        f"系统自动分配：本批其余 "
                        f"{plan['matching_allocated_quantity']} 件已补入相同规格和材质的其他订单。"
                    )
                    notes = "\n".join(value for value in (notes, system_note) if value)
            else:
                system_note = (
                    f"系统自动分配：由订单 {source_label} 超出部分补入 "
                    f"{allocated_quantity} 件。"
                )
                notes = "\n".join(value for value in (system_note, original_notes) if value)
            values = {
                "order_id": order.pk,
                "product_specification_id": (
                    order.product_specification_id
                    or source_line.product_specification_id
                ),
                "specification_snapshot": order.specification,
                "material_snapshot": order.material,
                "net_weight_kg": weight,
                "piece_quantity": allocated_quantity,
                "unit_weight_g_snapshot": unit,
                # The batch header keeps the one physical scale reading and
                # repeat count.  Logical allocation rows must not repeat those
                # inputs or model normalization would multiply the total.
                "single_batch_net_weight_kg": None,
                "process_card_shipment_quantity": None,
                "product_batch_count": None,
                "pieces_per_batch": None,
                "theoretical_weight_kg_snapshot": theoretical,
                "max_allowed_weight_kg_snapshot": maximum,
                "notes": notes,
            }
            if index == 0:
                QualityShipmentLine.objects.filter(pk=source_line.pk).update(
                    **values, updated_at=timezone.now()
                )
            else:
                split_rows.append(
                    QualityShipmentLine(batch=batch, **values)
                )
            product_specification_id = (
                order.product_specification_id
                or source_line.product_specification_id
            )
            if product_specification_id:
                remember_confirmed_product_unit_weight(
                    product_specification_id=product_specification_id,
                    unit_weight_g=unit,
                    measured_on=batch.shipment_date,
                    created_by=created_by,
                    note="由出货自动分配保存的单重历史",
                )
        if split_rows:
            # All values above were derived from a previously validated source
            # line.  bulk_create intentionally avoids re-running the direct-line
            # kg/g derivation, which would destroy the exact piece allocation.
            QualityShipmentLine.objects.bulk_create(split_rows)

        allocated_order_ids = {
            item["order"].pk for item in allocation_items
        }
        if source_order.pk not in allocated_order_ids:
            batch.order = allocation_items[0]["order"]
        return (
            list(
                batch.lines.select_related(
                    "process_card", "order", "product_specification"
                ).order_by("id")
            ),
            True,
        )

    @staticmethod
    def _normalize_repeat_line(line, unit_weight):
        """Expand one equal-weight scale reading into immutable totals."""
        unit = Decimal(unit_weight)
        if unit <= 0:
            raise DRFValidationError({"lines": "成品单重必须大于 0。"})
        repeat_count = int(line.product_batch_count or 1)
        if line.single_batch_net_weight_kg is not None:
            if line.process_card_id and line.process_card_shipment_quantity is None:
                line.process_card_shipment_quantity = line.process_card.quantity
            if line.process_card_shipment_quantity is None:
                raise DRFValidationError(
                    {
                        "process_card_shipment_quantity": (
                            "重复称重出货必须填写单批流程卡出货数量。"
                        )
                    }
                )
            single_weight = Decimal(line.single_batch_net_weight_kg)
            if single_weight <= 0:
                raise DRFValidationError({"lines": "单批净重必须大于 0。"})
            line.net_weight_kg = (
                single_weight * Decimal(repeat_count)
            ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            single_pieces = int(
                (single_weight * Decimal("1000") / unit).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            line.pieces_per_batch = single_pieces
            line.piece_quantity = single_pieces * repeat_count
        elif line.piece_quantity is None:
            line.piece_quantity = int(
                (Decimal(line.net_weight_kg) * Decimal("1000") / unit).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            single_pieces = int(line.piece_quantity)
        else:
            single_pieces = int(
                (Decimal(line.piece_quantity) / Decimal(repeat_count)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
        standard = line.process_card_shipment_quantity
        if standard is not None and Decimal(single_pieces) > Decimal(standard) * Decimal("1.10"):
            raise DRFValidationError(
                {
                    "process_card_shipment_quantity": (
                        "单批实际出货数量不能超过流程卡出货数量的110%。"
                    )
                }
            )

    @action(detail=True, methods=["post"], url_path="assign-inspectors")
    def assign_inspectors(self, request, pk=None):
        """Add or correct responsible inspectors without rewriting shipment facts."""
        raw_ids = request.data.get("inspector_ids")
        if not isinstance(raw_ids, list):
            raise DRFValidationError({"inspector_ids": "请提交品检员编号列表。"})
        try:
            ids = list(dict.fromkeys(int(value) for value in raw_ids))
        except (TypeError, ValueError):
            raise DRFValidationError({"inspector_ids": "品检员编号格式无效。"})
        with transaction.atomic():
            batch = QualityShipmentBatch.objects.select_for_update().get(pk=pk)
            self.require_standard_shipment(batch)
            if batch.status == QualityShipmentBatch.Status.VOID:
                raise DRFValidationError({"status": "已作废出货记录不能补录品检员。"})
            people = list(
                QualityEmployee.objects.filter(
                    pk__in=ids,
                    is_active=True,
                    role__in=(QualityEmployee.Role.INSPECTOR, QualityEmployee.Role.BOTH),
                )
            )
            by_id = {person.pk: person for person in people}
            missing = [value for value in ids if value not in by_id]
            if missing:
                raise DRFValidationError(
                    {"inspector_ids": f"品检员不存在、已停用或岗位不符：{', '.join(map(str, missing))}"}
                )
            ordered = [by_id[value] for value in ids]
            batch.inspectors.set(ordered)
            batch.inspector = ordered[0] if ordered else None
            batch.save(update_fields=["inspector", "updated_at"])
            # Returns created before the shipment inspector was backfilled
            # must become attributable now.  Existing return cases always
            # remain tied to their own source batch; a later reshipment never
            # overwrites an earlier round's responsibility.
            if ordered:
                for case in QualityReworkCase.objects.select_for_update().filter(
                    shipment_batch=batch,
                    origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
                ).exclude(status=QualityReworkCase.Status.CANCELLED):
                    set_return_case_inspectors(case, batch)
        return Response(self.get_serializer(batch).data)

    @staticmethod
    def _save_line_history(
        line,
        *,
        card,
        order,
        created_by=None,
        measured_on=None,
        preserve_piece_quantity=False,
    ):
        """Persist immutable snapshots and resolve/create exact product specs."""
        spec = str(line.specification_snapshot or "").strip()
        material = str(line.material_snapshot or "").strip()
        if not spec and order:
            spec = str(order.specification or "").strip()
            line.specification_snapshot = spec
        if not material and order:
            material = str(order.material or "").strip()
            line.material_snapshot = material
        product = line.product_specification
        if product is not None:
            if spec and product.specification and product.specification != spec:
                raise DRFValidationError({"lines": "规格快照与产品规格资料不一致。"})
            if material and product.material and product.material != material:
                raise DRFValidationError({"lines": "材质快照与产品规格资料不一致。"})
        elif spec or material:
            matches = ProductSpecification.objects.filter(
                is_active=True, specification=spec, material=material
            ).order_by("id")
            count = matches.count()
            if count == 1:
                line.product_specification = matches.first()
            elif count > 1:
                raise DRFValidationError({"lines": "规格和材质对应多条产品资料，请明确选择产品规格。"})
            else:
                # The operator may enter a genuinely new specification.  The
                # exact snapshot is retained and a master row is created in
                # this same transaction so retries cannot lose the history.
                product = ProductSpecification.objects.create(
                    product_name=(order.product_name if order else ""),
                    specification=spec,
                    material=material,
                )
                line.product_specification = product
        if line.product_specification_id and line.unit_weight_g_snapshot and created_by:
            # Keep the last confirmed value available to the next shipment.
            # The helper deliberately creates a new row when an operator
            # changes 9 g back to a historically-used 8 g value.
            remember_confirmed_product_unit_weight(
                product_specification_id=line.product_specification_id,
                unit_weight_g=line.unit_weight_g_snapshot,
                measured_on=measured_on,
                created_by=created_by,
            )
        allocated_piece_quantity = (
            int(line.piece_quantity)
            if preserve_piece_quantity and line.piece_quantity is not None
            else None
        )
        line.save(update_fields=[
            "product_specification", "specification_snapshot", "material_snapshot",
            "unit_weight_g_snapshot", "single_batch_net_weight_kg", "net_weight_kg",
            "process_card_shipment_quantity", "product_batch_count", "pieces_per_batch",
            "piece_quantity", "theoretical_weight_kg_snapshot",
            "max_allowed_weight_kg_snapshot", "updated_at",
        ])
        if (
            allocated_piece_quantity is not None
            and line.piece_quantity != allocated_piece_quantity
        ):
            # Direct-line model validation normally derives pieces from kg/g to
            # reject a client-supplied count.  Auto-allocation is server-derived
            # after that validation and must preserve its exact integer split,
            # even when three-decimal kg rounding sits on an order boundary.
            QualityShipmentLine.objects.filter(pk=line.pk).update(
                piece_quantity=allocated_piece_quantity,
                updated_at=timezone.now(),
            )
            line.piece_quantity = allocated_piece_quantity

    @action(detail=True, methods=["post"])
    def void(self, request, pk=None):
        with transaction.atomic():
            batch = QualityShipmentBatch.objects.select_for_update().get(pk=pk)
            if batch.status == QualityShipmentBatch.Status.CONFIRMED:
                raise DRFValidationError({"status": "A confirmed shipment batch cannot be voided."})
            if batch.status == QualityShipmentBatch.Status.VOID:
                return Response(self.get_serializer(batch).data)
            batch.status = QualityShipmentBatch.Status.VOID
            batch.save()
        return Response(self.get_serializer(batch).data)

    @action(detail=False, methods=["get"], url_path="candidates")
    def candidates(self, request):
        return QualityShippingCandidatesView().get(request)

    @extend_schema(request=dict, responses=dict)
    @action(detail=False, methods=["post"], url_path="allocation-preview")
    def allocation_preview(self, request):
        if "lines" in request.data:
            class PreviewLine(serializers.Serializer):
                order_id = serializers.IntegerField(min_value=1)
                piece_quantity = serializers.IntegerField(min_value=1, max_value=2_147_483_647)

            class PreviewRequest(serializers.Serializer):
                lines = PreviewLine(many=True, min_length=1, max_length=500)

            payload = PreviewRequest(data=request.data)
            payload.is_valid(raise_exception=True)
            entries = payload.validated_data["lines"]
            orders = QualityOrder.objects.in_bulk({entry["order_id"] for entry in entries})
            if len(orders) != len({entry["order_id"] for entry in entries}):
                raise DRFValidationError({"lines": "所选订单不存在，请刷新。"})
            # Unsaved preview-only lines preserve physical row order and use
            # the exact same shared-balance planner as confirmation. The
            # nominal weight is never saved or presented as an actual weight.
            lines = [QualityShipmentLine(
                pk=index, order=orders[entry["order_id"]],
                piece_quantity=entry["piece_quantity"],
                net_weight_kg=Decimal(entry["piece_quantity"]) / Decimal("1000"),
            ) for index, entry in enumerate(entries, 1)]
            try:
                plans = build_shipment_line_allocation_plans(lines)
            except ValueError as exc:
                raise DRFValidationError({"detail": str(exc)}) from exc
            results = []
            for plan in plans:
                source = plan["source_order"]
                plan.update(specification=source.specification, material=source.material)
                for allocation in plan["allocations"]:
                    allocation["allocated_quantity"] = allocation["piece_quantity"]
                results.append(serialize_order_allocation_plan(plan))
            return Response({"results": results})
        try:
            order_id = int(request.data.get("order_id"))
            piece_quantity = int(request.data.get("piece_quantity"))
        except (TypeError, ValueError):
            raise DRFValidationError(
                {"detail": "请提供有效的订单和大于0的出货数量。"}
            )
        if piece_quantity < 1:
            raise DRFValidationError({"piece_quantity": "出货数量必须大于0。"})
        try:
            source_order = QualityOrder.objects.select_related(
                "product_specification"
            ).get(pk=order_id)
        except QualityOrder.DoesNotExist:
            raise DRFValidationError({"order_id": "所选订单不存在。"})
        try:
            plan = build_order_allocation_plan(source_order, piece_quantity)
        except ValueError as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        return Response(serialize_order_allocation_plan(plan))

    @action(detail=False, methods=["get"], url_path="check-shipment-no")
    def check_shipment_no(self, request):
        shipment_no = str(request.query_params.get("shipment_no", "") or "").strip().upper()
        exclude_id = request.query_params.get("exclude_id")
        queryset = QualityShipmentBatch.objects.filter(shipment_no__iexact=shipment_no)
        if exclude_id and str(exclude_id).isdigit():
            queryset = queryset.exclude(pk=int(exclude_id))
        item = queryset.select_related("order", "inspector").first()
        legacy = QualityShipment.objects.filter(shipment_no__iexact=shipment_no).first()
        payload = {
            "exists": bool(item or legacy),
            "duplicate": bool(item or legacy),
            "can_resume": bool(item and item.status == QualityShipmentBatch.Status.DRAFT),
            "status": item.status if item else ("LEGACY" if legacy else None),
        }
        if item:
            payload["shipment"] = QualityShipmentBatchSerializer(
                item, context={"request": request}
            ).data
        elif legacy:
            payload["legacy_shipment"] = QualityShipmentSerializer(
                legacy, context={"request": request}
            ).data
        return Response(payload)


class QualityReworkCaseViewSet(WorkflowModelViewSet):
    serializer_class = QualityReworkCaseSerializer
    queryset = QualityReworkCase.objects.select_related(
        "process_card",
        "shipment_line__batch",
        "shipment_batch__inspector",
        "reshipment_batch__inspector",
        "responsible_inspector",
        "primary_reason",
        "created_by",
    ).prefetch_related(
        "attempts",
        "inspectors",
        "secondary_reasons",
        "shipment_allocations__shipment_line__order",
        "shipment_allocations__shipment_order_allocation__order",
        "shipment_batch__inspectors",
        "shipment_batch__lines__order",
        "shipment_batch__lines__order_allocations__order",
        "shipment_batch__lines__process_card__order",
        "shipment_batch__rework_cases__attempts",
        "reshipment_batch__inspectors",
        "reshipment_batch__lines__order",
        "reshipment_batch__lines__process_card__order",
        "reshipment_batch__lines__order_allocations__order",
        "reshipment_batch__process_card_bindings__process_card__order",
    ).all()

    @quality_write_retry
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    def get_queryset(self):
        queryset = self.queryset
        q = str(self.request.query_params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(case_no__icontains=q)
                | Q(reason__icontains=q)
                | Q(process_card__card_no__icontains=q)
                | Q(process_card__order__order_no__icontains=q)
                | Q(process_card__order__item_no__icontains=q)
                | Q(process_card__product_name_snapshot__icontains=q)
                | Q(process_card__specification_snapshot__icontains=q)
                | Q(process_card__material_snapshot__icontains=q)
                | Q(shipment_line__order__order_no__icontains=q)
                | Q(shipment_line__order__item_no__icontains=q)
                | Q(shipment_line__order_allocations__order_no_snapshot__icontains=q)
                | Q(shipment_line__order_allocations__item_no_snapshot__icontains=q)
                | Q(shipment_line__specification_snapshot__icontains=q)
                | Q(shipment_line__material_snapshot__icontains=q)
                | Q(shipment_batch__order__order_no__icontains=q)
                | Q(shipment_batch__order__item_no__icontains=q)
            )
        params = self.request.query_params
        card_no = str(params.get("card_no", "") or "").strip()
        if card_no:
            tracking_ids = ProcessCard.objects.filter(
                card_no__iexact=card_no
            ).values_list("tracking_id", flat=True)
            queryset = queryset.filter(process_card__tracking_id__in=tracking_ids)
        card_suffix = str(params.get("card_suffix", "") or "").strip()
        if card_suffix:
            tracking_ids = ProcessCard.objects.filter(
                card_no__iendswith=card_suffix
            ).values_list("tracking_id", flat=True)
            queryset = queryset.filter(process_card__tracking_id__in=tracking_ids)
        order_no = str(params.get("order_no", "") or "").strip()
        if order_no:
            queryset = queryset.filter(
                Q(process_card__order__order_no__icontains=order_no)
                | Q(shipment_line__order__order_no__icontains=order_no)
                | Q(shipment_line__order_allocations__order_no_snapshot__icontains=order_no)
                | Q(shipment_batch__order__order_no__icontains=order_no)
            )
        item_no = str(params.get("item_no", "") or "").strip()
        if item_no:
            queryset = queryset.filter(
                Q(process_card__order__item_no__icontains=item_no)
                | Q(shipment_line__order__item_no__icontains=item_no)
                | Q(shipment_line__order_allocations__item_no_snapshot__icontains=item_no)
                | Q(shipment_batch__order__item_no__icontains=item_no)
            )
        specification = str(params.get("specification", "") or "").strip()
        if specification:
            queryset = queryset.filter(
                Q(process_card__specification_snapshot__icontains=specification)
                | Q(shipment_line__specification_snapshot__icontains=specification)
                | Q(shipment_batch__specification_snapshot__icontains=specification)
            )
        material = str(params.get("material", "") or "").strip()
        if material:
            queryset = queryset.filter(
                Q(process_card__material_snapshot__icontains=material)
                | Q(shipment_line__material_snapshot__icontains=material)
                | Q(shipment_batch__material_snapshot__icontains=material)
            )
        origin = str(self.request.query_params.get("origin", "")).strip().upper()
        if origin:
            if origin not in QualityReworkCase.Origin.values:
                raise DRFValidationError({"origin": "无效的返工来源。"})
            queryset = queryset.filter(origin=origin)
        status = str(self.request.query_params.get("status", "")).strip().upper()
        if status:
            if status not in QualityReworkCase.Status.values:
                raise DRFValidationError({"status": "无效的返工状态。"})
            queryset = queryset.filter(status=status)
        return_round = params.get("return_round")
        if return_round not in (None, ""):
            try:
                return_round = int(return_round)
            except (TypeError, ValueError) as exc:
                raise DRFValidationError({"return_round": "退货次数格式无效。"}) from exc
            if return_round < 1:
                raise DRFValidationError({"return_round": "退货次数必须大于0。"})
            queryset = queryset.filter(return_round=return_round)
        current = str(params.get("current", "") or "").strip().lower()
        if current in {"1", "true", "yes"}:
            queryset = queryset.filter(is_current_return=True)
        elif current in {"0", "false", "no"}:
            queryset = queryset.filter(is_current_return=False)
        reason_value = str(params.get("reason", params.get("reason_id", "")) or "").strip()
        if reason_value:
            reason_filter = Q(primary_reason__code__iexact=reason_value) | Q(
                secondary_reasons__code__iexact=reason_value
            )
            if reason_value.isdigit():
                reason_filter |= Q(primary_reason_id=int(reason_value)) | Q(
                    secondary_reasons__id=int(reason_value)
                )
            queryset = queryset.filter(reason_filter)
        reason_text = str(params.get("reason_text", "") or "").strip()
        if reason_text:
            queryset = queryset.filter(
                Q(primary_reason__name__icontains=reason_text)
                | Q(secondary_reasons__name__icontains=reason_text)
                | Q(reason__icontains=reason_text)
            )
        customer = str(params.get("customer", "") or "").strip()
        if customer:
            queryset = queryset.filter(
                Q(process_card__customer_snapshot__icontains=customer)
                | Q(shipment_line__batch__customer__icontains=customer)
                | Q(shipment_batch__customer__icontains=customer)
            )
        quick = str(params.get("quick_filter", "") or "").strip()
        if quick == "WAITING_REWORK":
            queryset = queryset.filter(status__in=["WAITING_REWORK", "OPEN", "PROCESSING"])
        elif quick == "RESHIPPED":
            queryset = queryset.filter(status__in=["RESHIPPED", "COMPLETED"])
        elif quick in {"ROUND_1", "ROUND_2", "ROUND_3"}:
            queryset = queryset.filter(return_round=int(quick[-1]))
        elif quick == "ROUND_4_PLUS":
            queryset = queryset.filter(return_round__gte=4)
        date_from, date_to = _date_range(params)
        if date_from:
            queryset = queryset.filter(opened_on__gte=date_from)
        if date_to:
            queryset = queryset.filter(opened_on__lte=date_to)
        return queryset.distinct().order_by(F("opened_on").desc(nulls_last=True), "-id")

    @extend_schema(request=ScannedReturnRequestSerializer, responses=QualityReworkCaseSerializer)
    @action(detail=False, methods=["post"], url_path="scan-return")
    @quality_write_retry
    def scan_return(self, request):
        payload = ScannedReturnRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        values = dict(payload.validated_data)
        card_no = values.pop("card_no")
        shipment_batch_id = values.pop("shipment_batch_id", None)
        shipment_unit_no = values.pop("shipment_unit_no", None)
        order_id = values.pop("order_id", None)
        try:
            case = create_scanned_return(
                card_no=card_no,
                shipment_batch_id=shipment_batch_id,
                shipment_unit_no=shipment_unit_no,
                order_id=order_id,
                created_by=request.user,
                **values,
            )
        except (ValueError, QualityShipmentBatch.DoesNotExist) as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        case = self.get_queryset().get(pk=case.pk)
        return Response(self.get_serializer(case).data, status=201)

    @extend_schema(request=BulkScannedReturnRequestSerializer, responses=QualityReworkCaseSerializer(many=True))
    @action(detail=False, methods=["post"], url_path="bulk-scan-return")
    @quality_write_retry
    def bulk_scan_return(self, request):
        payload = BulkScannedReturnRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        common = dict(payload.validated_data)
        cards = common.pop("cards")
        created_ids = []
        try:
            with transaction.atomic():
                for card_values in cards:
                    merged = {**card_values, **common}
                    code = merged.pop("card_no")
                    case = create_scanned_return(
                        card_no=code,
                        shipment_batch_id=merged.pop("shipment_batch_id", None),
                        shipment_unit_no=merged.pop("shipment_unit_no", None),
                        order_id=merged.pop("order_id", None),
                        created_by=request.user,
                        **merged,
                    )
                    created_ids.append(case.pk)
        except (ValueError, QualityShipmentBatch.DoesNotExist) as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        cases = list(self.get_queryset().filter(pk__in=created_ids))
        cases.sort(key=lambda value: created_ids.index(value.pk))
        return Response(self.get_serializer(cases, many=True).data, status=201)

    @extend_schema(request=BindExistingReturnRequestSerializer, responses=QualityReworkCaseSerializer)
    @action(detail=True, methods=["post"], url_path="bind-card")
    def bind_card(self, request, pk=None):
        payload = BindExistingReturnRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            case = bind_existing_return_to_card(
                self.get_object(),
                payload.validated_data["card_no"],
                order_id=payload.validated_data.get("order_id"),
                created_by=request.user,
            )
        except ValueError as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        case = self.get_queryset().get(pk=case.pk)
        return Response(self.get_serializer(case).data)

    @extend_schema(request=ReturnReshipRequestSerializer, responses=QualityShipmentBatchSerializer)
    @action(detail=True, methods=["post"], url_path="reship")
    @quality_write_retry
    def reship(self, request, pk=None):
        payload = ReturnReshipRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            batch = reship_return_case(
                self.get_object(),
                created_by=request.user,
                **payload.validated_data,
            )
        except ValueError as exc:
            raise DRFValidationError({"detail": str(exc)}) from exc
        batch = QualityShipmentBatch.objects.select_related(
            "order", "product_specification", "inspector", "created_by"
        ).prefetch_related(
            "inspectors",
            "lines__order_allocations__order",
            "process_card_bindings",
        ).get(pk=batch.pk)
        return Response(
            QualityShipmentBatchSerializer(batch, context={"request": request}).data,
            status=201,
        )

    @action(detail=True, methods=["get"], url_path="reship-context")
    def reship_context(self, request, pk=None):
        return Response(return_reship_context(self.get_object()))

    @extend_schema(parameters=[OpenApiParameter("shipment_batch_id", int), OpenApiParameter("shipment_unit_no", int)], responses=dict)
    @action(detail=False, methods=["get"], url_path="return-allocation-preview")
    def return_allocation_preview(self, request):
        try:
            batch_id = int(request.query_params.get("shipment_batch_id", ""))
            unit_no = int(request.query_params.get("shipment_unit_no", ""))
        except (TypeError, ValueError):
            raise DRFValidationError({"detail": "请选择原出货记录及物理批号。"})
        batch = QualityShipmentBatch.objects.filter(pk=batch_id, status="CONFIRMED").prefetch_related("lines__order", "lines__process_card__order", "lines__order_allocations__order").first()
        if batch is None:
            raise DRFValidationError({"detail": "原出货不存在或尚未确认，请重新核对。"})
        if batch.supplement_kind:
            raise DRFValidationError({"detail": "请从无单补货明细登记实物退回。"})
        return Response(return_allocation_preview(batch, unit_no))

    @extend_schema(responses=QualityReturnableBatchPageSerializer)
    @action(detail=False, methods=["get"], url_path="returnable-batches")
    def returnable_batches(self, request):
        """Search confirmed weighted shipments and expose unreturned units."""

        queryset = QualityShipmentBatch.objects.filter(
            status=QualityShipmentBatch.Status.CONFIRMED, supplement_kind=""
        ).select_related("inspector").prefetch_related(
            "inspectors",
            "lines__order",
            "lines__order_allocations__order",
            "lines__process_card__order",
            "lines__product_specification",
            Prefetch(
                "rework_cases",
                queryset=QualityReworkCase.objects.filter(
                    origin=QualityReworkCase.Origin.CUSTOMER_RETURN
                )
                .exclude(status=QualityReworkCase.Status.CANCELLED)
                .prefetch_related("attempts")
                .order_by("id"),
                to_attr="active_return_cases",
            ),
        )
        params = request.query_params
        q = str(params.get("q", "") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(shipment_no__icontains=q)
                | Q(product_name_snapshot__icontains=q)
                | Q(specification_snapshot__icontains=q)
                | Q(material_snapshot__icontains=q)
                | Q(order__order_no__icontains=q)
                | Q(order__item_no__icontains=q)
                | Q(order__product_name__icontains=q)
                | Q(order__specification__icontains=q)
                | Q(order__material__icontains=q)
                | Q(lines__order__order_no__icontains=q)
                | Q(lines__order_allocations__order_no_snapshot__icontains=q)
                | Q(lines__order_allocations__item_no_snapshot__icontains=q)
                | Q(lines__order__item_no__icontains=q)
                | Q(lines__order__product_name__icontains=q)
                | Q(lines__order__specification__icontains=q)
                | Q(lines__order__material__icontains=q)
                | Q(lines__process_card__card_no__icontains=q)
                | Q(lines__process_card__source_order_no__icontains=q)
                | Q(lines__process_card__product_name_snapshot__icontains=q)
                | Q(lines__process_card__specification_snapshot__icontains=q)
                | Q(lines__process_card__material_snapshot__icontains=q)
            ).distinct()
        order_id = params.get("order_id")
        if order_id not in (None, ""):
            try:
                order_id = int(order_id)
            except (TypeError, ValueError) as exc:
                raise DRFValidationError({"order_id": "订单编号格式无效。"}) from exc
            queryset = queryset.filter(
                Q(order_id=order_id)
                | Q(lines__order_id=order_id)
                | Q(lines__order_allocations__order_id=order_id)
                | Q(lines__process_card__order_id=order_id)
            ).distinct()

        rows = []
        for batch in queryset.order_by("-shipment_date", "-id"):
            lines = list(batch.lines.all())
            rows.extend(
                returnable_groups_for_batch(
                    batch,
                    lines=lines,
                    cases=getattr(batch, "active_return_cases", None),
                )
            )
        paginator = QualityPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        return paginator.get_paginated_response(page)


class QualityReworkAttemptViewSet(WorkflowModelViewSet):
    serializer_class = QualityReworkAttemptSerializer
    queryset = QualityReworkAttempt.objects.select_related("case", "rework_employee", "created_by").all()

    def get_queryset(self):
        queryset = self.queryset
        case_id = self.request.query_params.get("case") or self.request.query_params.get("case_id")
        if case_id:
            queryset = queryset.filter(case_id=case_id)
        return queryset


class QualityEmployeeViewSet(NoDeleteModelViewSet):
    serializer_class = QualityEmployeeSerializer

    @extend_schema(
        request=QualityEmployeeQuickResolveSerializer,
        responses={
            200: QualityEmployeeSerializer,
            201: QualityEmployeeSerializer,
        },
    )
    @action(detail=False, methods=["post"], url_path="quick-resolve")
    def quick_resolve(self, request):
        input_serializer = QualityEmployeeQuickResolveSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        name = input_serializer.validated_data["name"]
        purpose = input_serializer.validated_data["purpose"]
        resolve_key = QualityEmployee.normalize_quick_resolve_key(name)

        # Manual employee records intentionally allow duplicate names.  A
        # quick-entry key is therefore assigned only after we have proved that
        # the typed name identifies at most one existing row.
        candidates = self._read_with_lock_retry(lambda: list(
            QualityEmployee.objects.filter(
                Q(quick_resolve_key=resolve_key) | Q(quick_resolve_key__isnull=True)
            ).order_by("id")
        ))
        matches = [
            employee
            for employee in candidates
            if employee.quick_resolve_key == resolve_key
            or QualityEmployee.normalize_quick_resolve_key(employee.name) == resolve_key
        ]
        if len(matches) > 1:
            raise DRFValidationError(
                {"name": f"存在多名同名员工“{name}”，请从员工档案中按工号选择。"}
            )

        created = False
        if matches:
            employee = matches[0]
        else:
            # Insert without Django's uniqueness SELECT.  The database unique
            # constraint elects exactly one winner; a losing request re-reads
            # it after the savepoint has rolled back.  Retrying also covers the
            # vanishingly unlikely generated employee-number collision.
            employee = None
            for attempt in range(5):
                try:
                    with transaction.atomic():
                        candidate = QualityEmployee(
                            name=name,
                            role=purpose,
                            quick_resolve_key=resolve_key,
                        )
                        candidate.save(force_insert=True, _skip_unique_validation=True)
                    employee = candidate
                    created = True
                    break
                except IntegrityError:
                    employee = self._read_with_lock_retry(lambda: QualityEmployee.objects.filter(
                        quick_resolve_key=resolve_key
                    ).first())
                    if employee is not None:
                        break
                except OperationalError as exc:
                    if not self._is_sqlite_lock(exc):
                        raise
                    if not self._retry_sqlite_lock(attempt):
                        raise QuickResolveBusy() from exc
            if employee is None:
                raise DRFValidationError(
                    {"detail": "员工档案冲突，请重试。"}
                )

        if created:
            self._read_with_lock_retry(employee.refresh_from_db)
            return Response(self.get_serializer(employee).data, status=201)

        # Use one conditional UPDATE rather than a read followed by save.  This
        # is an atomic write on SQLite and a row-safe update on other engines;
        # the role transition is monotonic (INSPECTOR/REWORKER -> BOTH).
        for attempt in range(5):
            try:
                updated = QualityEmployee.objects.filter(
                    pk=employee.pk,
                    is_active=True,
                ).update(
                    quick_resolve_key=resolve_key,
                    role=Case(
                        When(
                            role=QualityEmployee.Role.PRODUCTION,
                            then=Value(purpose),
                        ),
                        When(
                            role__in=(purpose, QualityEmployee.Role.BOTH),
                            then=F("role"),
                        ),
                        default=Value(QualityEmployee.Role.BOTH),
                        output_field=QualityEmployee._meta.get_field("role"),
                    ),
                    updated_at=timezone.now(),
                )
                break
            except IntegrityError:
                # A concurrent request may have claimed the normalized key for
                # the same typed identity between the scan and this write.
                employee = self._read_with_lock_retry(lambda: QualityEmployee.objects.get(
                    quick_resolve_key=resolve_key
                ))
            except OperationalError as exc:
                if not self._is_sqlite_lock(exc):
                    raise
                if not self._retry_sqlite_lock(attempt):
                    raise QuickResolveBusy() from exc
        else:
            raise QuickResolveBusy()
        self._read_with_lock_retry(employee.refresh_from_db)
        if not updated or not employee.is_active:
            raise DRFValidationError(
                {"name": f"员工“{name}”已停用，请先在员工档案中确认并启用。"}
            )

        return Response(self.get_serializer(employee).data, status=200)

    @staticmethod
    def _is_sqlite_lock(exc):
        return connection.vendor == "sqlite" and any(
            marker in str(exc).lower() for marker in ("locked", "busy")
        )

    def _read_with_lock_retry(self, operation):
        # SQLite shared-cache connections can lock reads as well as writes.
        # Cover the initial name lookup and post-write refresh without replaying
        # the write or changing the request's created/existing response status.
        for attempt in range(5):
            try:
                return operation()
            except OperationalError as exc:
                if not self._is_sqlite_lock(exc):
                    raise
                if not self._retry_sqlite_lock(attempt):
                    raise QuickResolveBusy() from exc

    @staticmethod
    def _retry_sqlite_lock(attempt):
        """Back off after a recognized SQLite concurrent-writer error."""

        if attempt >= 4:
            return False
        time.sleep(0.01 * (2**attempt))
        return True

    def get_queryset(self):
        queryset = QualityEmployee.objects.all()
        q = str(self.request.query_params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(employee_no__icontains=q)
                | Q(name__icontains=q)
                | Q(team__icontains=q)
            )
        role = str(self.request.query_params.get("role", "")).strip().upper()
        if role:
            if role not in QualityEmployee.Role.values:
                raise DRFValidationError({"role": "无效的员工岗位。"})
            queryset = queryset.filter(role=role)
        active = str(
            self.request.query_params.get(
                "active", self.request.query_params.get("is_active", "")
            )
        ).strip().lower()
        if active in {"1", "true", "yes"}:
            queryset = queryset.filter(is_active=True)
        elif active in {"0", "false", "no"}:
            queryset = queryset.filter(is_active=False)
        return queryset.order_by("employee_no")


class QualityOrderViewSet(NoDeleteModelViewSet):
    serializer_class = QualityOrderSerializer

    def get_queryset(self):
        queryset = with_order_activity(
            QualityOrder.objects.select_related(
                "created_by",
                "product_specification",
                "product_specification__mold_model",
            )
        )
        params = self.request.query_params
        q = str(params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(order_no__icontains=q)
                | Q(item_no__icontains=q)
                | Q(batch_no__icontains=q)
                | Q(product_code__icontains=q)
                | Q(product_name__icontains=q)
                | Q(specification__icontains=q)
                | Q(material__icontains=q)
                | Q(product_specification__customer_product_no__icontains=q)
            )
        status_value = str(params.get("status", "")).strip().upper()
        if status_value:
            if status_value not in QualityOrder.Status.values:
                raise DRFValidationError({"status": "无效的订单状态。"})
            queryset = queryset.filter(status=status_value)
        date_from, date_to = _date_range(params)
        if date_from:
            queryset = queryset.filter(order_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(order_date__lte=date_to)
        return queryset.order_by("-order_date", "-id")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


def _shipment_queryset():
    return (
        QualityShipment.objects.select_related(
            "order__created_by",
            "order__product_specification",
            "order__product_specification__mold_model",
            "inspector",
            "created_by",
        )
        .prefetch_related("inspectors")
        .annotate(
            rework_count_value=Count("reworks", distinct=True),
            returned_quantity_value=Coalesce(
                Sum("reworks__returned_quantity"), Value(0), output_field=IntegerField()
            ),
        )
    )


def _weighted_shipment_queryset():
    """Fully hydrated batches used by the ledger and detail serializers."""

    return (
        QualityShipmentBatch.objects.select_related(
            "supplement",
            "inspector",
            "created_by",
            "order__created_by",
            "order__product_specification__mold_model",
            "product_specification__mold_model",
        )
        .prefetch_related(
            "inspectors",
            "lines__product_specification__mold_model",
            "lines__order__created_by",
            "lines__order__product_specification__mold_model",
            "lines__order_allocations__order",
            "lines__process_card__product_specification__mold_model",
            "lines__process_card__order__created_by",
            "lines__process_card__order__product_specification__mold_model",
            "lines__rework_cases__attempts",
            "rework_cases__attempts",
            "rework_cases__shipment_allocations",
        )
    )


def _weighted_product_filter(specification, material):
    """Match one exact product identity across a weighted shipment graph.

    Each OR branch keeps specification and material on the same source row.
    Applying two independent reverse-relation filters can otherwise let the
    specification come from one shipment line and the material from another.
    """

    specification = str(specification or "").strip()
    material = str(material or "").strip()
    if not specification and not material:
        return None
    sources = (
        ("specification_snapshot", "material_snapshot"),
        ("order__specification", "order__material"),
        ("lines__specification_snapshot", "lines__material_snapshot"),
        ("lines__order__specification", "lines__order__material"),
        (
            "lines__order_allocations__specification_snapshot",
            "lines__order_allocations__material_snapshot",
        ),
        (
            "lines__order_allocations__order__specification",
            "lines__order_allocations__order__material",
        ),
        (
            "lines__process_card__specification_snapshot",
            "lines__process_card__material_snapshot",
        ),
        (
            "lines__process_card__order__specification",
            "lines__process_card__order__material",
        ),
    )
    combined = None
    for specification_field, material_field in sources:
        source = Q()
        if specification:
            source &= Q(**{f"{specification_field}__iexact": specification})
        if material:
            source &= Q(**{f"{material_field}__iexact": material})
        combined = source if combined is None else combined | source
    return combined


def _product_identity_matches(
    specification_value,
    material_value,
    specification_filter="",
    material_filter="",
):
    specification_filter = str(specification_filter or "").strip().casefold()
    material_filter = str(material_filter or "").strip().casefold()
    return (
        not specification_filter
        or str(specification_value or "").strip().casefold() == specification_filter
    ) and (
        not material_filter
        or str(material_value or "").strip().casefold() == material_filter
    )


def _line_product_components(line, batch):
    """Return product-specific quantity/weight slices for one shipment line."""

    if batch.supplement_kind:
        return [{
            "line": line, "order": None, "product_name": batch.product_name_snapshot,
            "specification": line.specification_snapshot, "material": line.material_snapshot,
            "piece_quantity": line.piece_quantity, "net_weight_kg": line.net_weight_kg,
        }]
    allocations = list(line.order_allocations.all())
    if allocations:
        return [
            {
                "line": line,
                "order": allocation.order,
                "product_name": allocation.order.product_name,
                "specification": (
                    allocation.specification_snapshot
                    or allocation.order.specification
                ),
                "material": (
                    allocation.material_snapshot or allocation.order.material
                ),
                "piece_quantity": int(allocation.piece_quantity or 0),
                "net_weight_kg": Decimal(allocation.net_weight_kg or 0),
            }
            for allocation in allocations
        ]

    card = line.process_card if line.process_card_id else None
    order = _line_order(line) or batch.order
    return [
        {
            "line": line,
            "order": order,
            "product_name": (
                (card.product_name_snapshot if card else "")
                or (order.product_name if order else "")
                or batch.product_name_snapshot
            ),
            "specification": (
                line.specification_snapshot
                or (card.specification_snapshot if card else "")
                or (order.specification if order else "")
                or batch.specification_snapshot
            ),
            "material": (
                line.material_snapshot
                or (card.material_snapshot if card else "")
                or (order.material if order else "")
                or batch.material_snapshot
            ),
            "piece_quantity": _line_piece_quantity(line),
            "net_weight_kg": Decimal(line.net_weight_kg or 0),
        }
    ]


def _unique_ledger_values(values):
    result = []
    seen = set()
    for value in values:
        if value is None:
            continue
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        value = str(value).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _line_order(line):
    return line.order or (line.process_card.order if line.process_card_id else None)


def _batch_lines(batch):
    prefetched = getattr(batch, "_prefetched_objects_cache", {}).get("lines")
    return list(prefetched if prefetched is not None else batch.lines.all())


def _batch_orders(batch, lines):
    orders = []
    seen = set()
    linked_orders = [batch.order]
    for line in lines:
        allocations = list(line.order_allocations.all())
        if allocations:
            linked_orders.extend(item.order for item in allocations)
        else:
            linked_orders.append(_line_order(line))
    for order in linked_orders:
        if order is None or order.pk in seen:
            continue
        seen.add(order.pk)
        orders.append(order)
    return orders


def _line_piece_quantity(line):
    return shipment_line_piece_quantity(line)


def _order_delivery_statuses(orders):
    """Calculate whole-order delivery states without changing source rows."""

    by_id = {order.pk: order for order in orders}
    if not by_id:
        return {}
    delivered = delivered_quantities_by_order(by_id)

    result = {}
    for order_id, order in by_id.items():
        if order.status == QualityOrder.Status.CANCELLED:
            result[order_id] = "CANCELLED"
        elif delivered[order_id] <= 0:
            result[order_id] = "UNSHIPPED"
        elif delivered[order_id] >= int(order.order_quantity or 0):
            result[order_id] = "SHIPPED"
        else:
            result[order_id] = "PARTIAL"
    return result


def _ledger_order_fields(orders, delivery_statuses):
    return {
        "order_ids": [order.pk for order in orders],
        "order_nos": _unique_ledger_values(order.order_no for order in orders),
        "item_nos": _unique_ledger_values(order.item_no for order in orders),
        "due_dates": _unique_ledger_values(order.due_date for order in orders),
        "order_statuses": _unique_ledger_values(order.status for order in orders),
        "delivery_statuses": _unique_ledger_values(
            delivery_statuses.get(order.pk) for order in orders
        ),
    }


def _legacy_ledger_row(shipment, request, delivery_statuses):
    order = shipment.order
    people = list(shipment.inspectors.all())
    if not people and shipment.inspector_id:
        people = [shipment.inspector]
    people = list({person.pk: person for person in people}.values())
    record = QualityShipmentSerializer(
        shipment, context={"request": request}
    ).data
    row = {
        "key": f"LEGACY:{shipment.pk}",
        "source_type": "LEGACY",
        "source_id": shipment.pk,
        "status": "CONFIRMED",
        "status_display": "已确认",
        "shipment_no": shipment.shipment_no,
        "shipment_date": shipment.shipment_date.isoformat(),
        **_ledger_order_fields([order], delivery_statuses),
        "product_names": _unique_ledger_values([order.product_name]),
        "specifications": _unique_ledger_values([order.specification]),
        "materials": _unique_ledger_values([order.material]),
        "_product_pairs": [f"{order.specification}\0{order.material}"],
        "inspectors": QualityEmployeeSerializer(
            people, many=True, context={"request": request}
        ).data,
        "inspection_quantity": int(record.get("inspection_quantity") or 0),
        "qualified_quantity": int(record.get("qualified_quantity") or 0),
        "defective_quantity": int(record.get("defective_quantity") or 0),
        "shipped_quantity": int(shipment.shipped_quantity or 0),
        "returned_quantity": int(record.get("returned_quantity") or 0),
        "rework_count": int(record.get("rework_count") or 0),
        "net_weight_kg": None,
        "line_count": 1,
        "record": record,
        "shipment": record,
        "batch": None,
        "created_at": shipment.created_at.isoformat(),
    }
    row["_search_text"] = " ".join(
        [
            shipment.shipment_no,
            order.order_no,
            order.item_no,
            order.batch_no,
            order.product_code,
            order.product_name,
            order.specification,
            order.material,
            *(person.employee_no for person in people),
            *(person.name for person in people),
        ]
    ).casefold()
    return row


def _weighted_ledger_row(
    batch,
    request,
    delivery_statuses,
    *,
    specification_filter="",
    material_filter="",
    include_details=True,
):
    all_lines = _batch_lines(batch)
    filter_active = bool(specification_filter or material_filter)
    components = [
        component
        for line in all_lines
        for component in _line_product_components(line, batch)
    ]
    matched_components = [
        component
        for component in components
        if _product_identity_matches(
            component["specification"],
            component["material"],
            specification_filter,
            material_filter,
        )
    ]
    display_components = matched_components if filter_active else components
    line_by_id = {
        component["line"].pk: component["line"]
        for component in display_components
    }
    lines = list(line_by_id.values())
    if filter_active and not batch.supplement_kind:
        orders = []
        seen_order_ids = set()
        for component in display_components:
            order = component["order"]
            if order is None or order.pk in seen_order_ids:
                continue
            seen_order_ids.add(order.pk)
            orders.append(order)
        if not orders and batch.order_id and _product_identity_matches(
            batch.order.specification,
            batch.order.material,
            specification_filter,
            material_filter,
        ):
            orders = [batch.order]
    else:
        orders = _batch_orders(batch, all_lines)
    people = list(batch.inspectors.all())
    if not people and batch.inspector_id:
        people = [batch.inspector]
    people = list({person.pk: person for person in people}.values())
    product_names = [component["product_name"] for component in display_components]
    specifications = [component["specification"] for component in display_components]
    materials = [component["material"] for component in display_components]
    if not components:
        product_names.append(batch.product_name_snapshot)
        specifications.append(batch.specification_snapshot)
        materials.append(batch.material_snapshot)
    product_pairs = _unique_ledger_values(
        f'{component["specification"]}\0{component["material"]}'
        for component in display_components
    )
    if not product_pairs and not components:
        product_pairs = [
            f"{batch.specification_snapshot}\0{batch.material_snapshot}"
        ]
    record = QualityShipmentBatchSerializer(
        batch, context={"request": request}
    ).data if include_details else None
    rework_cases = {}
    for line in lines:
        rework_cases.update(
            {
                case.pk: case
                for case in line.rework_cases.all()
                if case.status != QualityReworkCase.Status.CANCELLED
            }
        )
    relevant_line_ids = set(line_by_id)
    rework_cases.update(
        {
            case.pk: case
            for case in batch.rework_cases.all()
            if case.status != QualityReworkCase.Status.CANCELLED
            and (
                not filter_active
                or case.shipment_line_id in relevant_line_ids
                or (
                    case.shipment_line_id is None
                    and _product_identity_matches(
                        batch.specification_snapshot,
                        batch.material_snapshot,
                        specification_filter,
                        material_filter,
                    )
                )
            )
        }
    )
    rework_cases = list(rework_cases.values())
    returned_quantity = sum(
        _rework_case_returned_quantity(case) for case in rework_cases
    )
    rework_count = sum(
        max(
            1,
            sum(
                1
                for attempt in case.attempts.all()
                if attempt.status != QualityReworkCase.Status.CANCELLED
            ),
        )
        for case in rework_cases
    )
    status_display = {
        QualityShipmentBatch.Status.DRAFT: "草稿",
        QualityShipmentBatch.Status.CONFIRMED: "已确认",
        QualityShipmentBatch.Status.VOID: "已作废",
    }[batch.status]
    row = {
        "key": f"WEIGHTED:{batch.pk}",
        "source_type": "WEIGHTED",
        "source_id": batch.pk,
        "status": batch.status,
        "status_display": status_display,
        "shipment_no": batch.shipment_no,
        "shipment_date": batch.shipment_date.isoformat() if batch.shipment_date else None,
        **_ledger_order_fields(orders, delivery_statuses),
        "product_names": _unique_ledger_values(product_names),
        "specifications": _unique_ledger_values(specifications),
        "materials": _unique_ledger_values(materials),
        "_product_pairs": product_pairs,
        "inspectors": QualityEmployeeSerializer(
            people, many=True, context={"request": request}
        ).data,
        "shipped_quantity": sum(
            int(component["piece_quantity"] or 0)
            for component in display_components
        ),
        "returned_quantity": returned_quantity,
        "rework_count": rework_count,
        "net_weight_kg": format(
            sum(
                (
                    Decimal(component["net_weight_kg"] or 0)
                    for component in display_components
                ),
                Decimal("0"),
            ),
            ".3f",
        ),
        "line_count": len(lines),
        "record": record,
        "shipment": None,
        "batch": record,
        "created_at": batch.created_at.isoformat(),
    }
    if batch.supplement_kind and lines:
        line = lines[0]
        row.update({
            "supplement_kind": batch.supplement_kind,
            "reused_card_no": batch.supplement.reused_card_no,
            "shipped_quantity": line.piece_quantity,
            "net_weight_kg": line.net_weight_kg,
            "returned_quantity": (None if rework_cases and line.piece_quantity is None else returned_quantity),
            "rework_count": sum(sum(a.status != "CANCELLED" for a in c.attempts.all()) for c in rework_cases) or None,
        })
    row["_search_text"] = " ".join(
        [
            batch.shipment_no,
            batch.client_key,
            batch.customer,
            batch.delivery_info,
            *([batch.supplement.customer_card_no, batch.supplement.reused_card_no, f"{batch.shipment_no}/1"] if batch.supplement_kind else []),
            *row["order_nos"],
            *row["item_nos"],
            *row["product_names"],
            *row["specifications"],
            *row["materials"],
            *(person.employee_no for person in people),
            *(person.name for person in people),
        ]
    ).casefold()
    return row


class QualityShipmentViewSet(NoDeleteModelViewSet):
    serializer_class = QualityShipmentSerializer

    @quality_write_retry
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @quality_write_retry
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    def get_queryset(self):
        queryset = _shipment_queryset()
        params = self.request.query_params
        q = str(params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(shipment_no__icontains=q)
                | Q(order__order_no__icontains=q)
                | Q(order__batch_no__icontains=q)
                | Q(order__product_code__icontains=q)
                | Q(order__product_name__icontains=q)
                | Q(inspector__employee_no__icontains=q)
                | Q(inspector__name__icontains=q)
            )
        date_from, date_to = _date_range(params)
        if date_from:
            queryset = queryset.filter(shipment_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(shipment_date__lte=date_to)
        status_value = str(params.get("status", "")).strip().upper()
        if status_value:
            if status_value not in QualityOrder.Status.values:
                raise DRFValidationError({"status": "无效的订单状态。"})
            queryset = queryset.filter(order__status=status_value)
        queryset = _filter_employee(queryset, params.get("employee"), ["inspector"])
        queryset = _filter_employee(queryset, params.get("inspector"), ["inspector"])
        queryset = _filter_order(queryset, params.get("order"))
        return queryset.order_by("-shipment_date", "-id")

    @action(detail=False, methods=["get"], url_path="candidates")
    def candidates(self, request):
        return QualityShippingCandidatesView().get(request)

    @action(detail=False, methods=["get"], url_path="check-shipment-no")
    def check_shipment_no(self, request):
        shipment_no = str(request.query_params.get("shipment_no", "") or "").strip().upper()
        exclude_id = request.query_params.get("exclude_id")
        queryset = QualityShipment.objects.filter(shipment_no__iexact=shipment_no)
        if exclude_id and str(exclude_id).isdigit():
            queryset = queryset.exclude(pk=int(exclude_id))
        item = queryset.select_related("order", "inspector").first()
        weighted = QualityShipmentBatch.objects.filter(shipment_no__iexact=shipment_no).first()
        payload = {
            "exists": bool(item or weighted),
            "duplicate": bool(item or weighted),
            "can_resume": bool(weighted and weighted.status == QualityShipmentBatch.Status.DRAFT),
            "status": "LEGACY" if item else (weighted.status if weighted else None),
        }
        if item:
            payload["shipment"] = QualityShipmentSerializer(
                item, context={"request": request}
            ).data
        elif weighted:
            payload["weighted_shipment"] = QualityShipmentBatchSerializer(
                weighted, context={"request": request}
            ).data
        return Response(payload)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class QualityShipmentLedgerView(APIView):
    """Read-only union of legacy quantity shipments and weighted batches."""

    VALID_DELIVERY_STATUSES = {"UNSHIPPED", "PARTIAL", "SHIPPED", "CANCELLED"}

    @staticmethod
    def _shipment_statuses(params):
        raw = str(params.get("shipment_status", params.get("status", ""))).strip().upper()
        if not raw:
            return {QualityShipmentBatch.Status.CONFIRMED}, True
        values = {value.strip() for value in raw.split(",") if value.strip()}
        if "ALL" in values:
            return set(QualityShipmentBatch.Status.values), True
        legacy_aliases = {"LEGACY", "LEGACY_CONFIRMED"}
        invalid = values - set(QualityShipmentBatch.Status.values) - legacy_aliases
        if invalid:
            raise DRFValidationError(
                {"shipment_status": f"无效的出货状态：{', '.join(sorted(invalid))}。"}
            )
        include_legacy = bool(
            values & legacy_aliases
            or QualityShipmentBatch.Status.CONFIRMED in values
        )
        return values & set(QualityShipmentBatch.Status.values), include_legacy

    @extend_schema(responses=dict)
    def get(self, request):
        params = request.query_params
        weighted_statuses, include_legacy = self._shipment_statuses(params)
        source_type = str(params.get("source_type", "")).strip().upper()
        if source_type not in {"", "WEIGHTED", "LEGACY"}:
            raise DRFValidationError({"source_type": "无效的出货来源类型。"})
        if source_type == "WEIGHTED":
            include_legacy = False
        elif source_type == "LEGACY":
            weighted_statuses = set()
        date_from, date_to = _date_range(params)
        due_from = _parsed_date(str(params.get("due_date_from", "")).strip(), "due_date_from")
        due_to = _parsed_date(str(params.get("due_date_to", "")).strip(), "due_date_to")
        specification = str(params.get("specification", "")).strip()
        material = str(params.get("material", "")).strip()
        if due_from and due_to and due_from > due_to:
            raise DRFValidationError({"due_date_to": "交期结束日期不能早于开始日期。"})

        legacy = _shipment_queryset()
        if not include_legacy:
            legacy = legacy.none()
        if date_from:
            legacy = legacy.filter(shipment_date__gte=date_from)
        if date_to:
            legacy = legacy.filter(shipment_date__lte=date_to)
        if specification:
            legacy = legacy.filter(order__specification__iexact=specification)
        if material:
            legacy = legacy.filter(order__material__iexact=material)

        weighted = _weighted_shipment_queryset().filter(status__in=weighted_statuses)
        supplement_kind = str(params.get("supplement_kind", "")).strip().upper()
        if supplement_kind:
            include_values = {*QualityShipmentBatch.SupplementKind.values, "RESHIP"}
            if supplement_kind not in include_values:
                raise DRFValidationError({"supplement_kind": "无效的补货类别。"})
            legacy = legacy.none()
            if supplement_kind == "RESHIP":
                weighted = weighted.filter(source_rework_case__isnull=False)
            else:
                weighted = weighted.filter(supplement_kind=supplement_kind)
        if date_from:
            date_filter = Q(shipment_date__gte=date_from)
            if QualityShipmentBatch.Status.DRAFT in weighted_statuses:
                date_filter |= Q(
                    status=QualityShipmentBatch.Status.DRAFT,
                    shipment_date__isnull=True,
                )
            weighted = weighted.filter(date_filter)
        if date_to:
            date_filter = Q(shipment_date__lte=date_to)
            if QualityShipmentBatch.Status.DRAFT in weighted_statuses:
                date_filter |= Q(
                    status=QualityShipmentBatch.Status.DRAFT,
                    shipment_date__isnull=True,
                )
            weighted = weighted.filter(date_filter)
        product_filter = _weighted_product_filter(specification, material)
        if product_filter is not None:
            weighted = weighted.filter(product_filter).distinct()

        legacy_rows = list(legacy)
        weighted_rows = list(weighted)
        attach_shipment_card_sources(weighted_rows)
        all_orders = []
        seen_orders = set()
        for shipment in legacy_rows:
            if shipment.order_id not in seen_orders:
                seen_orders.add(shipment.order_id)
                all_orders.append(shipment.order)
        for batch in weighted_rows:
            for order in _batch_orders(batch, _batch_lines(batch)):
                if order.pk not in seen_orders:
                    seen_orders.add(order.pk)
                    all_orders.append(order)
        delivery_statuses = _order_delivery_statuses(all_orders)

        rows = [
            *(
                _legacy_ledger_row(shipment, request, delivery_statuses)
                for shipment in legacy_rows
            ),
            *(
                _weighted_ledger_row(
                    batch,
                    request,
                    delivery_statuses,
                    specification_filter=specification,
                    material_filter=material,
                    include_details=str(params.get("compact", "")).lower() not in {"1", "true", "yes"},
                )
                for batch in weighted_rows
            ),
        ]

        q = str(params.get("q", "")).strip().casefold()
        if q:
            trace_batch_ids = batch_ids_for_card_query(q)
            rows = [row for row in rows if q in row["_search_text"] or (
                row["source_type"] == "WEIGHTED" and row["source_id"] in trace_batch_ids
            )]

        order_status = str(params.get("order_status", "")).strip().upper()
        if order_status:
            if order_status not in QualityOrder.Status.values:
                raise DRFValidationError({"order_status": "无效的订单状态。"})
            rows = [row for row in rows if order_status in row["order_statuses"]]

        delivery_status = str(params.get("delivery_status", "")).strip().upper()
        if delivery_status:
            if delivery_status not in self.VALID_DELIVERY_STATUSES:
                raise DRFValidationError({"delivery_status": "无效的订单出货状态。"})
            rows = [row for row in rows if delivery_status in row["delivery_statuses"]]

        if due_from or due_to:
            def due_matches(row):
                dates = [parse_date(value) for value in row["due_dates"]]
                return any(
                    date is not None
                    and (due_from is None or date >= due_from)
                    and (due_to is None or date <= due_to)
                    for date in dates
                )
            rows = [row for row in rows if due_matches(row)]

        if specification or material:
            rows = [
                row
                for row in rows
                if any(
                    _product_identity_matches(
                        *pair.split("\0", 1),
                        specification,
                        material,
                    )
                    for pair in row["_product_pairs"]
                )
            ]

        order_value = str(params.get("order", params.get("order_no", ""))).strip()
        if order_value:
            order_folded = order_value.casefold()
            rows = [
                row
                for row in rows
                if (
                    order_value.isdigit()
                    and int(order_value) in row["order_ids"]
                )
                or any(
                    order_folded == value.casefold()
                    for value in [*row["order_nos"], *row["item_nos"]]
                )
            ]

        inspector_value = str(params.get("inspector", params.get("employee", ""))).strip()
        if inspector_value:
            inspector_folded = inspector_value.casefold()
            rows = [
                row
                for row in rows
                if any(
                    (
                        inspector_value.isdigit()
                        and int(inspector_value) == int(person["id"])
                    )
                    or inspector_folded == str(person.get("employee_no", "")).casefold()
                    or inspector_folded in str(person.get("name", "")).casefold()
                    for person in row["inspectors"]
                )
            ]

        ordering = str(params.get("ordering", "-shipment_date")).strip()
        ordering_fields = {
            "shipment_date": lambda row: row["shipment_date"],
            "due_date": lambda row: min(row["due_dates"]) if row["due_dates"] else None,
            "created_at": lambda row: row["created_at"],
            "shipment_no": lambda row: row["shipment_no"],
        }
        descending = ordering.startswith("-")
        field = ordering[1:] if descending else ordering
        if field not in ordering_fields:
            raise DRFValidationError({"ordering": "无效的排序字段。"})
        key = ordering_fields[field]
        populated = [row for row in rows if key(row) is not None]
        missing = [row for row in rows if key(row) is None]
        populated.sort(key=lambda row: (key(row), row["key"]), reverse=descending)
        rows = populated + missing
        for row in rows:
            row.pop("_search_text", None)
            row.pop("_product_pairs", None)

        paginator = QualityPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        return paginator.get_paginated_response(page)


class ReturnReworkViewSet(NoDeleteModelViewSet):
    serializer_class = ReturnReworkSerializer

    @quality_write_retry
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @quality_write_retry
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    def get_queryset(self):
        queryset = ReturnRework.objects.select_related(
            "responsible_inspector",
            "rework_employee",
            "created_by",
        ).prefetch_related(Prefetch("shipment", queryset=_shipment_queryset()))
        params = self.request.query_params
        q = str(params.get("q", "")).strip()
        if q:
            queryset = queryset.filter(
                Q(shipment__shipment_no__icontains=q)
                | Q(shipment__order__order_no__icontains=q)
                | Q(shipment__order__batch_no__icontains=q)
                | Q(shipment__order__product_code__icontains=q)
                | Q(shipment__order__product_name__icontains=q)
                | Q(reason__icontains=q)
                | Q(responsible_inspector__name__icontains=q)
                | Q(rework_employee__name__icontains=q)
            )
        status_value = str(params.get("status", "")).strip().upper()
        if status_value:
            if status_value not in ReturnRework.Status.values:
                raise DRFValidationError({"status": "无效的返工状态。"})
            queryset = queryset.filter(status=status_value)
        reason_category = str(params.get("reason_category", "")).strip().upper()
        if reason_category:
            if reason_category not in ReturnRework.ReasonCategory.values:
                raise DRFValidationError({"reason_category": "无效的退货原因分类。"})
            queryset = queryset.filter(reason_category=reason_category)
        date_from, date_to = _date_range(params)
        if date_from:
            queryset = queryset.filter(rework_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(rework_date__lte=date_to)
        queryset = _filter_employee(
            queryset,
            params.get("employee"),
            ["responsible_inspector", "rework_employee"],
        )
        queryset = _filter_employee(
            queryset, params.get("responsible_inspector"), ["responsible_inspector"]
        )
        queryset = _filter_employee(
            queryset, params.get("rework_employee"), ["rework_employee"]
        )
        queryset = _filter_order(queryset, params.get("order"), "shipment__order")
        return queryset.order_by("-rework_date", "-id")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


def _integer(value):
    return int(value or 0)


def _rate(numerator, denominator):
    if not denominator:
        # A missing denominator is not a measured zero rate. Returning null
        # keeps historical rows without measurements from looking like a
        # genuine 0% result.
        return None
    value = Decimal(numerator or 0) / Decimal(denominator) * Decimal("100")
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def _empty_quantities():
    return {
        "inspection_record_count": 0,
        "rework_record_count": 0,
        "inspection_quantity": 0,
        "qualified_quantity": 0,
        "defective_quantity": 0,
        "shipped_quantity": 0,
        "returned_quantity": 0,
        "reworked_quantity": 0,
        "recovered_quantity": 0,
        "scrap_quantity": 0,
    }


def _empty_employee_quantities():
    return {
        "inspection_quantity": 0,
        "qualified_quantity": 0,
        "defective_quantity": 0,
        # Additive, attributable output. Collaborative rows without a stored
        # allocation are deliberately excluded instead of divided by guesswork.
        "shipped_quantity": 0,
        # Participation is operational context and must not be summed across
        # employees to produce a company total.
        "participated_shipped_quantity": 0,
        "collaborative_shipped_quantity": 0,
        "inspection_record_count": 0,
        "rework_record_count": 0,
        "inspection_days": 0,
        "shipment_count": 0,
        "responsible_return_quantity": 0,
        "reworked_quantity": 0,
        "recovered_quantity": 0,
        "scrap_quantity": 0,
    }


def _shipment_people(record):
    return shipment_inspectors(record)


def _rework_case_order(case):
    """Resolve the order behind either a process-card or direct-order case."""

    line = case.shipment_line
    if line is not None:
        if line.order_id:
            return line.order
        if line.process_card_id:
            return line.process_card.order
    if case.process_card_id:
        return case.process_card.order
    if getattr(case, "shipment_batch_id", None) and case.shipment_batch.order_id:
        return case.shipment_batch.order
    return None


def _rework_case_order_shares(case):
    """Return the physical batch's immutable piece shares by order."""

    shares = {}
    allocations = reporting_related_rows(case, "shipment_allocations")
    for allocation in allocations:
        line = allocation.shipment_line
        order = (
            allocation.shipment_order_allocation.order
            if allocation.shipment_order_allocation_id
            else line.order
            or (line.process_card.order if line.process_card_id else None)
        )
        if order is None:
            continue
        current = shares.setdefault(order.pk, [order, 0])
        current[1] += int(allocation.piece_quantity or 0)
    if shares:
        return [(order, quantity) for order, quantity in shares.values()]
    order = _rework_case_order(case)
    return [(order, _rework_case_returned_quantity(case))] if order else []


def _split_integer_by_order_shares(value, shares):
    """Split an integer exactly, using largest remainders and stable order ids."""

    value = max(0, int(value or 0))
    positive = [(order, max(0, int(weight or 0))) for order, weight in shares]
    total_weight = sum(weight for _, weight in positive)
    if not positive or total_weight <= 0:
        return []
    rows = []
    allocated = 0
    for order, weight in positive:
        numerator = value * weight
        base, remainder = divmod(numerator, total_weight)
        rows.append([order, base, remainder])
        allocated += base
    for row in sorted(rows, key=lambda item: (-item[2], item[0].pk))[
        : value - allocated
    ]:
        row[1] += 1
    return [(order, amount) for order, amount, _ in rows]


def _rework_case_returned_quantity(case):
    """Return a stable piece count for one customer-return case.

    Current whole-batch entries persist ``affected_quantity``.  The weight
    fallback keeps pre-existing weighted cases visible in summaries without
    changing their immutable source rows.
    """

    if case.origin != QualityReworkCase.Origin.CUSTOMER_RETURN:
        return 0
    if case.affected_quantity is not None:
        return max(0, int(case.affected_quantity))
    if case.affected_weight_kg is None or case.shipment_line is None:
        return 0
    line = case.shipment_line
    unit_weight = line.unit_weight_g_snapshot or (
        line.process_card.unit_weight_g if line.process_card_id else None
    )
    if not unit_weight:
        return 0
    return max(
        0,
        int(
            (
                Decimal(case.affected_weight_kg)
                * Decimal("1000")
                / Decimal(unit_weight)
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        ),
    )


def _rework_attempt_quantities(attempt):
    return {
        "reworked_quantity": int(attempt.reworked_quantity or 0),
        "recovered_quantity": int(attempt.recovered_quantity or 0),
        "scrap_quantity": int(attempt.scrap_quantity or 0),
    }


class QualitySummaryView(APIView):
    @extend_schema(
        responses=dict,
        parameters=[
            OpenApiParameter("date_from", str, description="开始日期，格式YYYY-MM-DD；默认本月1日"),
            OpenApiParameter("date_to", str, description="结束日期，格式YYYY-MM-DD；默认今天"),
        ],
    )
    @method_decorator(never_cache)
    def get(self, request):
        date_from, date_to = _date_range(request.query_params, default_month=True)
        include_employee_stats = can_manage_business(request.user)
        # Summary only needs order identities while resolving physical shares.
        # Product masters, full card/order snapshots and timestamps are still
        # loaded by detail endpoints; avoid constructing them several times
        # for every line here. This is request-local projection, not caching.
        summary_lines = QualityShipmentLine.objects.select_related(
            "order", "process_card__order",
        ).only(
            "id", "batch_id", "piece_quantity", "net_weight_kg",
            "unit_weight_g_snapshot", "product_batch_count", "pieces_per_batch",
            "order_id", "process_card_id", "order__id", "process_card__id",
            "process_card__order_id", "process_card__unit_weight_g",
            "process_card__order__id",
        ).prefetch_related(Prefetch(
            "order_allocations",
            queryset=QualityShipmentOrderAllocation.objects.only(
                "id", "shipment_line_id", "order_id", "piece_quantity",
            ),
            to_attr="report_order_allocations",
        ))
        summary_returns = return_reporting_allocations().only(
            "id", "case_id", "piece_quantity", "shipment_line_id",
            "shipment_order_allocation_id", "shipment_line__id",
            "shipment_line__order_id", "shipment_line__order__id",
            "shipment_line__process_card_id", "shipment_line__process_card__id",
            "shipment_line__process_card__order_id", "shipment_line__process_card__order__id",
            "shipment_order_allocation__id", "shipment_order_allocation__order_id",
            "shipment_order_allocation__order__id",
        )
        shipments = QualityShipment.objects.filter(
            shipment_date__gte=date_from, shipment_date__lte=date_to
        )
        weighted_batches = list(
            QualityShipmentBatch.objects.filter(
                status=QualityShipmentBatch.Status.CONFIRMED,
                shipment_date__isnull=False,
                shipment_date__gte=date_from,
                shipment_date__lte=date_to,
            )
            .select_related("inspector", "order")
            .only("id", "shipment_date", "inspector_id", "inspector__id", "order_id", "order__id", "unit_weight_g")
            .prefetch_related(
                Prefetch("inspectors", queryset=QualityEmployee.objects.only("id"), to_attr="report_inspectors"),
                Prefetch(
                    "lines",
                    queryset=summary_lines,
                    to_attr="report_lines",
                ),
            )
        )
        legacy_reworks = ReturnRework.objects.filter(
            rework_date__gte=date_from, rework_date__lte=date_to
        )
        rework_cases = list(
            QualityReworkCase.objects.exclude(
                status=QualityReworkCase.Status.CANCELLED
            )
            .filter(
                Q(opened_on__gte=date_from, opened_on__lte=date_to)
                | Q(
                    attempts__attempt_date__gte=date_from,
                    attempts__attempt_date__lte=date_to,
                )
            )
            .select_related(
                "process_card__order",
                "shipment_batch__order",
                "shipment_line__order",
                "shipment_line__process_card__order",
            )
            .only(
                "id", "origin", "status", "opened_on", "responsible_inspector_id",
                "affected_quantity", "affected_weight_kg", "process_card_id",
                "shipment_batch_id", "shipment_line_id", "process_card__id",
                "process_card__order_id", "process_card__order__id",
                "shipment_batch__id", "shipment_batch__order_id", "shipment_batch__order__id",
                "shipment_line__id", "shipment_line__order_id", "shipment_line__order__id",
                "shipment_line__unit_weight_g_snapshot", "shipment_line__process_card_id",
                "shipment_line__process_card__id", "shipment_line__process_card__order_id",
                "shipment_line__process_card__unit_weight_g", "shipment_line__process_card__order__id",
            )
            .prefetch_related(
                Prefetch(
                    "attempts",
                    queryset=QualityReworkAttempt.objects.exclude(
                        status=QualityReworkCase.Status.CANCELLED
                    )
                    .filter(
                        attempt_date__gte=date_from,
                        attempt_date__lte=date_to,
                    )
                    .only("id", "case_id", "attempt_date", "status", "rework_employee_id", "reworked_quantity", "recovered_quantity", "scrap_quantity"),
                    to_attr="period_attempts",
                ),
                Prefetch("shipment_allocations", queryset=summary_returns, to_attr="report_shipment_allocations"),
            )
            .distinct()
        )

        def weighted_line_quantity(line, batch):
            quantity = line.piece_quantity
            if quantity is None:
                card = line.process_card if line.process_card_id else None
                unit_weight = (
                    line.unit_weight_g_snapshot
                    or (card.unit_weight_g if card else None)
                    or batch.unit_weight_g
                )
                if unit_weight and line.net_weight_kg:
                    quantity = (
                        Decimal(line.net_weight_kg)
                        * Decimal("1000")
                        / Decimal(unit_weight)
                    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            # Batch count is a convenience note only.  It is used as a final
            # compatibility fallback for very old rows that have neither a
            # persisted piece count nor enough weight/unit data; confirmed new
            # rows always carry the scale-derived quantity above.
            if quantity is None and line.product_batch_count and line.pieces_per_batch:
                quantity = line.product_batch_count * line.pieces_per_batch
            return max(0, _integer(quantity))

        # Resolve the weighted rows once so every view of the summary uses the
        # same quantity and a multi-inspector batch never multiplies company or
        # order totals.
        weighted_rows = []
        pending_piece_packages = 0
        for batch in weighted_batches:
            batch_quantity = 0
            order_quantities = {}
            for line in reporting_related_rows(batch, "lines"):
                if batch.supplement_kind and line.piece_quantity is None:
                    pending_piece_packages += 1
                quantity = weighted_line_quantity(line, batch)
                batch_quantity += quantity
                card = line.process_card if line.process_card_id else None
                allocations = reporting_related_rows(line, "order_allocations")
                if allocations:
                    # The physical source remains on the shipment line, while
                    # order fulfilment belongs to these immutable allocations.
                    for allocation in allocations:
                        order_quantities[allocation.order_id] = (
                            order_quantities.get(allocation.order_id, 0)
                            + int(allocation.piece_quantity or 0)
                        )
                else:
                    order = line.order or (card.order if card else None) or batch.order
                    if order is not None:
                        order_quantities[order.pk] = (
                            order_quantities.get(order.pk, 0) + quantity
                        )
            people = _shipment_people(batch)
            weighted_rows.append((batch, batch_quantity, order_quantities, people))

        shipment_totals = shipments.aggregate(
            inspection_quantity=Sum("inspection_quantity"),
            qualified_quantity=Sum("qualified_quantity"),
            defective_quantity=Sum("defective_quantity"),
            shipped_quantity=Sum("shipped_quantity"),
            shipment_count=Count("id"),
        )
        rework_totals = legacy_reworks.aggregate(
            rework_record_count=Count("id"),
            returned_quantity=Sum("returned_quantity"),
            reworked_quantity=Sum("reworked_quantity"),
            recovered_quantity=Sum("recovered_quantity"),
            scrap_quantity=Sum("scrap_quantity"),
        )
        totals = _empty_quantities()
        totals["pending_piece_packages"] = pending_piece_packages
        totals["pending_return_piece_packages"] = sum(
            1 for case in rework_cases if case.shipment_batch_id and case.shipment_batch.supplement_kind
            and case.origin == QualityReworkCase.Origin.CUSTOMER_RETURN
            and case.affected_quantity is None and date_from <= case.opened_on <= date_to
        )
        totals["rework_record_count"] = _integer(rework_totals["rework_record_count"]) + sum(len(case.period_attempts) for case in rework_cases)
        for key in (
            "inspection_quantity",
            "qualified_quantity",
            "defective_quantity",
            "shipped_quantity",
        ):
            totals[key] = _integer(shipment_totals[key])
        totals["shipped_quantity"] += sum(
            batch_quantity for _, batch_quantity, _, _ in weighted_rows
        )
        for key in (
            "returned_quantity",
            "reworked_quantity",
            "recovered_quantity",
            "scrap_quantity",
        ):
            totals[key] = _integer(rework_totals[key])
        for case in rework_cases:
            if date_from <= case.opened_on <= date_to:
                totals["returned_quantity"] += _rework_case_returned_quantity(case)
            for attempt in case.period_attempts:
                for key, value in _rework_attempt_quantities(attempt).items():
                    totals[key] += value
        order_ids = set(shipments.values_list("order_id", flat=True)) | set(
            legacy_reworks.values_list("shipment__order_id", flat=True)
        )
        for case in rework_cases:
            order_ids.update(
                order.pk for order, _ in _rework_case_order_shares(case)
            )
        for _, _, order_quantities, _ in weighted_rows:
            order_ids.update(order_quantities)
        totals.update(
            {
                "shipment_count": _integer(shipment_totals["shipment_count"])
                + len(weighted_rows),
                "inspection_record_count": _integer(
                    shipment_totals["shipment_count"]
                ),
                "order_count": len(order_ids),
                "first_pass_rate": _rate(
                    totals["qualified_quantity"], totals["inspection_quantity"]
                ),
                "return_rate": _rate(
                    totals["returned_quantity"], totals["shipped_quantity"]
                ),
                "rework_pass_rate": _rate(
                    totals["recovered_quantity"], totals["reworked_quantity"]
                ),
            }
        )
        if totals["pending_piece_packages"] or totals["pending_return_piece_packages"]:
            totals["return_rate"] = None

        daily = {}
        cursor = date_from
        while cursor <= date_to:
            daily[cursor] = {
                "date": cursor.isoformat(),
                **_empty_quantities(),
                "shipment_count": 0,
            }
            cursor += timedelta(days=1)
        for item in shipments.values("shipment_date").annotate(
            inspection_quantity=Sum("inspection_quantity"),
            qualified_quantity=Sum("qualified_quantity"),
            defective_quantity=Sum("defective_quantity"),
            shipped_quantity=Sum("shipped_quantity"),
            shipment_count=Count("id"),
        ):
            row = daily[item["shipment_date"]]
            for key in (
                "inspection_quantity",
                "qualified_quantity",
                "defective_quantity",
                "shipped_quantity",
            ):
                row[key] = _integer(item[key])
            row["shipment_count"] = _integer(item["shipment_count"])
            row["inspection_record_count"] = _integer(item["shipment_count"])
        for batch, batch_quantity, _, _ in weighted_rows:
            row = daily[batch.shipment_date]
            row["shipped_quantity"] += batch_quantity
            row["shipment_count"] += 1
        for item in legacy_reworks.values("rework_date").annotate(
            rework_record_count=Count("id"),
            returned_quantity=Sum("returned_quantity"),
            reworked_quantity=Sum("reworked_quantity"),
            recovered_quantity=Sum("recovered_quantity"),
            scrap_quantity=Sum("scrap_quantity"),
        ):
            row = daily[item["rework_date"]]
            row["rework_record_count"] += _integer(item["rework_record_count"])
            for key in (
                "returned_quantity",
                "reworked_quantity",
                "recovered_quantity",
                "scrap_quantity",
            ):
                row[key] = _integer(item[key])
        for case in rework_cases:
            if date_from <= case.opened_on <= date_to:
                daily[case.opened_on]["returned_quantity"] += (
                    _rework_case_returned_quantity(case)
                )
            for attempt in case.period_attempts:
                row = daily[attempt.attempt_date]
                row["rework_record_count"] += 1
                for key, value in _rework_attempt_quantities(attempt).items():
                    row[key] += value

        order_quantities = {}
        for item in shipments.values("order_id").annotate(
            inspection_quantity=Sum("inspection_quantity"),
            qualified_quantity=Sum("qualified_quantity"),
            defective_quantity=Sum("defective_quantity"),
            shipped_quantity=Sum("shipped_quantity"),
            shipment_count=Count("id"),
        ):
            order_quantities[item["order_id"]] = {
                **_empty_quantities(),
                "inspection_record_count": _integer(item["shipment_count"]),
                "shipment_count": _integer(item["shipment_count"]),
                "rework_count": 0,
                **{
                    key: _integer(item[key])
                    for key in (
                        "inspection_quantity",
                        "qualified_quantity",
                        "defective_quantity",
                        "shipped_quantity",
                    )
                },
            }
        for _, _, weighted_order_quantities, _ in weighted_rows:
            for order_id, quantity in weighted_order_quantities.items():
                row = order_quantities.setdefault(
                    order_id,
                    {**_empty_quantities(), "shipment_count": 0, "rework_count": 0},
                )
                row["shipped_quantity"] += quantity
                row["shipment_count"] += 1
        for item in legacy_reworks.values("shipment__order_id").annotate(
            returned_quantity=Sum("returned_quantity"),
            reworked_quantity=Sum("reworked_quantity"),
            recovered_quantity=Sum("recovered_quantity"),
            scrap_quantity=Sum("scrap_quantity"),
            rework_count=Count("id"),
        ):
            order_id = item["shipment__order_id"]
            row = order_quantities.setdefault(
                order_id,
                {**_empty_quantities(), "shipment_count": 0, "rework_count": 0},
            )
            for key in (
                "returned_quantity",
                "reworked_quantity",
                "recovered_quantity",
                "scrap_quantity",
                "rework_count",
            ):
                row[key] = _integer(item[key])
            row["rework_record_count"] += _integer(item["rework_count"])
        for case in rework_cases:
            shares = _rework_case_order_shares(case)
            if not shares:
                continue
            case_in_period = date_from <= case.opened_on <= date_to
            values = {
                "returned_quantity": (
                    _rework_case_returned_quantity(case) if case_in_period else 0
                ),
                "reworked_quantity": 0,
                "recovered_quantity": 0,
                "scrap_quantity": 0,
            }
            for attempt in case.period_attempts:
                for key, value in _rework_attempt_quantities(attempt).items():
                    values[key] += value
            # A newly opened case is one pending rework record until its first
            # R1 attempt exists.  Thereafter R1/R2/R3 are counted individually.
            rework_count = (
                len(case.period_attempts) if case.period_attempts else int(case_in_period)
            )
            split_values = {
                field: dict(_split_integer_by_order_shares(value, shares))
                for field, value in values.items()
            }
            if case.shipment_batch_id and case.shipment_batch.supplement_kind:
                split_values["returned_quantity"] = dict(shares) if case_in_period else {}
                rework_count = len(case.period_attempts)
            for order, _ in shares:
                row = order_quantities.setdefault(
                    order.pk,
                    {
                        **_empty_quantities(),
                        "shipment_count": 0,
                        "rework_count": 0,
                    },
                )
                for field in values:
                    row[field] += split_values[field].get(order, 0)
                row["rework_count"] += rework_count
                row["rework_record_count"] += len(case.period_attempts)

        orders = {
            item.pk: item
            for item in QualityOrder.objects.filter(pk__in=order_quantities).order_by(
                "order_no", "batch_no", "id"
            )
        }
        delivery_balances = delivered_quantities_by_order(orders)
        order_stats = []
        for order_id, order in orders.items():
            row = order_quantities[order_id]
            order_stats.append(
                {
                    "order_id": order.pk,
                    "order_no": order.order_no,
                    "item_no": order.item_no,
                    "net_delivered_quantity": delivery_balances[order_id],
                    "remaining_quantity": max(0, int(order.order_quantity or 0) - delivery_balances[order_id]),
                    "batch_no": order.batch_no,
                    "product_code": order.product_code,
                    "product_name": order.product_name,
                    "specification": order.specification,
                    "material": order.material,
                    **row,
                    "first_pass_rate": _rate(
                        row["qualified_quantity"], row["inspection_quantity"]
                    ),
                    "return_rate": _rate(
                        row["returned_quantity"], row["shipped_quantity"]
                    ),
                    "rework_pass_rate": _rate(
                        row["recovered_quantity"], row["reworked_quantity"]
                    ),
                }
            )

        employee_quantities = {}
        employee_inspection_dates = {}
        attributed_shipped_quantity = 0
        unassigned_shipped_quantity = 0
        collaborative_unallocated_quantity = 0

        # Legacy rows can also contain a multi-inspector relation. Iterate the
        # hydrated records so legacy and weighted shipments follow one rule:
        # one person is attributable; several people are participation only
        # until the business stores an explicit split.
        for shipment in shipments.select_related("inspector").prefetch_related(
            "inspectors"
        ):
            people = _shipment_people(shipment)
            quantity = int(shipment.shipped_quantity or 0)
            if not people:
                unassigned_shipped_quantity += quantity
                continue
            collaborative = len(people) > 1
            if collaborative:
                collaborative_unallocated_quantity += quantity
            else:
                attributed_shipped_quantity += quantity
            for person in people:
                row = employee_quantities.setdefault(
                    person.pk, _empty_employee_quantities()
                )
                row["participated_shipped_quantity"] += quantity
                row["shipment_count"] += 1
                row["inspection_record_count"] += int(not collaborative)
                employee_inspection_dates.setdefault(person.pk, set()).add(
                    shipment.shipment_date
                )
                if collaborative:
                    row["collaborative_shipped_quantity"] += quantity
                    continue
                row["inspection_quantity"] += int(
                    shipment.inspection_quantity or 0
                )
                row["qualified_quantity"] += int(shipment.qualified_quantity or 0)
                row["defective_quantity"] += int(shipment.defective_quantity or 0)
                row["shipped_quantity"] += quantity
        for batch, batch_quantity, _, people in weighted_rows:
            if not people:
                unassigned_shipped_quantity += batch_quantity
                continue
            collaborative = len(people) > 1
            if collaborative:
                collaborative_unallocated_quantity += batch_quantity
            else:
                attributed_shipped_quantity += batch_quantity
            for person in people:
                row = employee_quantities.setdefault(
                    person.pk, _empty_employee_quantities()
                )
                row["participated_shipped_quantity"] += batch_quantity
                row["shipment_count"] += 1
                if collaborative:
                    row["collaborative_shipped_quantity"] += batch_quantity
                else:
                    row["shipped_quantity"] += batch_quantity
                employee_inspection_dates.setdefault(person.pk, set()).add(
                    batch.shipment_date
                )
        for item in legacy_reworks.values("responsible_inspector_id").annotate(
            responsible_return_quantity=Sum("returned_quantity")
        ):
            row = employee_quantities.setdefault(
                item["responsible_inspector_id"], _empty_employee_quantities()
            )
            row["responsible_return_quantity"] = _integer(
                item["responsible_return_quantity"]
            )
        for item in legacy_reworks.values("rework_employee_id").annotate(
            rework_record_count=Count("id"),
            reworked_quantity=Sum("reworked_quantity"),
            recovered_quantity=Sum("recovered_quantity"),
            scrap_quantity=Sum("scrap_quantity"),
        ):
            row = employee_quantities.setdefault(
                item["rework_employee_id"], _empty_employee_quantities()
            )
            for key in ("reworked_quantity", "recovered_quantity", "scrap_quantity"):
                row[key] = _integer(item[key])
            row["rework_record_count"] += _integer(item["rework_record_count"])
        for case in rework_cases:
            case_in_period = date_from <= case.opened_on <= date_to
            if (
                case_in_period
                and case.origin == QualityReworkCase.Origin.CUSTOMER_RETURN
                and case.responsible_inspector_id
            ):
                row = employee_quantities.setdefault(
                    case.responsible_inspector_id, _empty_employee_quantities()
                )
                row["responsible_return_quantity"] += (
                    _rework_case_returned_quantity(case)
                )
            for attempt in case.period_attempts:
                if not attempt.rework_employee_id:
                    continue
                row = employee_quantities.setdefault(
                    attempt.rework_employee_id, _empty_employee_quantities()
                )
                row["rework_record_count"] += 1
                for key, value in _rework_attempt_quantities(attempt).items():
                    row[key] += value

        employees = (
            QualityEmployee.objects.filter(pk__in=employee_quantities).order_by("employee_no")
            if include_employee_stats else ()
        )
        employee_stats = []
        for employee in employees:
            row = employee_quantities[employee.pk]
            row["inspection_days"] = len(
                employee_inspection_dates.get(employee.pk, set())
            )
            employee_stats.append(
                {
                    "employee_id": employee.pk,
                    "employee_no": employee.employee_no,
                    "name": employee.name,
                    "team": employee.team,
                    "role": employee.role,
                    **row,
                    "first_pass_rate": _rate(
                        row["qualified_quantity"], row["inspection_quantity"]
                    ),
                    "return_rate": _rate(
                        row["responsible_return_quantity"], row["shipped_quantity"]
                    ),
                    "rework_pass_rate": _rate(
                        row["recovered_quantity"], row["reworked_quantity"]
                    ),
                }
            )

        return Response(
            {
                "period": {
                    "date_from": date_from.isoformat(),
                    "date_to": date_to.isoformat(),
                },
                "totals": totals,
                "shipment_attribution": {
                    "factory_shipped_quantity": totals["shipped_quantity"],
                    "employee_attributed_quantity": attributed_shipped_quantity,
                    "unassigned_employee_quantity": unassigned_shipped_quantity,
                    "collaborative_unallocated_quantity": collaborative_unallocated_quantity,
                    "other_unattributed_quantity": max(
                        0,
                        totals["shipped_quantity"]
                        - attributed_shipped_quantity
                        - unassigned_shipped_quantity
                        - collaborative_unallocated_quantity,
                    ),
                },
                "daily_trend": list(daily.values()),
                "order_stats": order_stats,
                **({"employee_stats": employee_stats} if include_employee_stats else {}),
            }
        )
