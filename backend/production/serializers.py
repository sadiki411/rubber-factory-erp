import copy
import math
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from erp.permissions import BusinessManagementRequired, can_manage_business
from molds.models import MoldAsset, RackSlot
from molds.serializers import MachineSerializer
from orders.models import ProductSpecification
from quality.models import QualityEmployee, QualityOrder

from .models import (
    PRODUCTION_FINANCIAL_FIELDS,
    ProductionDailyLog,
    ProductionEmployeeIdentityMatch,
    ProductionRecordAudit,
    ProductionRun,
    ProductionRunOrder,
    ProductionYieldRecord,
    ProductionSettlementRevision,
    ProductionStation,
    normalize_operator,
)
from .services import invalidate_settlement, resolve_or_create_production_employee


class ProductionStationSerializer(serializers.ModelSerializer):
    machine = MachineSerializer(read_only=True)

    class Meta:
        model = ProductionStation
        fields = [
            "id",
            "code",
            "group",
            "position_no",
            "machine",
            "is_active",
            "created_at",
            "updated_at",
        ]


class ProductionMoldSerializer(serializers.ModelSerializer):
    model_code = serializers.CharField(source="mold_model.code", read_only=True)
    product_name = serializers.CharField(source="mold_model.product_name", read_only=True)

    class Meta:
        model = MoldAsset
        fields = [
            "id",
            "asset_code",
            "model_code",
            "product_name",
            "status",
            "default_cavities",
        ]


class ProductionEmployeeSerializer(serializers.ModelSerializer):
    employee_no = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=50,
        help_text="可留空，由系统自动生成唯一员工编号。",
    )
    role_display = serializers.CharField(source="get_role_display", read_only=True)
    role = serializers.ChoiceField(
        choices=QualityEmployee.Role.choices,
        required=False,
        default=QualityEmployee.Role.PRODUCTION,
    )
    identity_pending = serializers.SerializerMethodField()

    class Meta:
        model = QualityEmployee
        fields = [
            "id",
            "employee_no",
            "name",
            "phone",
            "team",
            "role",
            "role_display",
            "production_enabled",
            "identity_pending",
            "is_active",
            "notes",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    @staticmethod
    def get_identity_pending(obj) -> bool:
        return obj.production_identity_matches.filter(
            status=ProductionEmployeeIdentityMatch.Status.PENDING
        ).exists()

    def create(self, validated_data):
        employee_no = str(validated_data.get("employee_no") or "").strip()
        name = str(validated_data.get("name") or "").strip()
        if not employee_no:
            try:
                return resolve_or_create_production_employee(name)
            except DjangoValidationError as exc:
                raise serializers.ValidationError(
                    exc.message_dict if hasattr(exc, "message_dict") else {"name": exc.messages}
                ) from exc
        validated_data["production_enabled"] = True
        validated_data.setdefault("role", QualityEmployee.Role.PRODUCTION)
        employee = QualityEmployee(**validated_data)
        try:
            employee.save()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(
                exc.message_dict if hasattr(exc, "message_dict") else {"detail": exc.messages}
            ) from exc
        except IntegrityError as exc:
            raise serializers.ValidationError({"employee_no": "员工工号已存在。"}) from exc
        return employee

    def update(self, instance, validated_data):
        instance.refresh_from_db()
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if instance.role == QualityEmployee.Role.PRODUCTION:
            instance.production_enabled = True
        try:
            instance.save()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(
                exc.message_dict if hasattr(exc, "message_dict") else {"detail": exc.messages}
            ) from exc
        except IntegrityError as exc:
            raise serializers.ValidationError({"detail": "员工档案与现有记录冲突。"}) from exc
        return instance


class ProductionEmployeeIdentityMatchSerializer(serializers.ModelSerializer):
    temporary_employee = ProductionEmployeeSerializer(read_only=True)
    candidates = ProductionEmployeeSerializer(many=True, read_only=True)
    resolved_employee = ProductionEmployeeSerializer(read_only=True)
    resolved_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ProductionEmployeeIdentityMatch
        fields = [
            "id",
            "source_employee_id",
            "source_name",
            "temporary_employee",
            "candidates",
            "status",
            "resolved_employee",
            "resolved_at",
            "resolved_by_name",
            "created_at",
            "updated_at",
        ]

    @staticmethod
    def get_resolved_by_name(obj) -> str | None:
        if not obj.resolved_by:
            return None
        return obj.resolved_by.get_full_name() or obj.resolved_by.get_username()


class ProductionDailyLogSerializer(serializers.ModelSerializer):
    defective_quantity_status = serializers.CharField(read_only=True)
    date = serializers.DateField(source="production_date", allow_null=True, required=False)
    theoretical_quantity = serializers.IntegerField(read_only=True)
    qualified_quantity = serializers.IntegerField(read_only=True)
    operator_employee_id = serializers.IntegerField(source="employee_id", read_only=True)
    assistant_operator_ids = serializers.PrimaryKeyRelatedField(
        source="assistant_employees", many=True, read_only=True
    )
    operator_employee = ProductionEmployeeSerializer(source="employee", read_only=True)
    assistant_operators = ProductionEmployeeSerializer(
        source="assistant_employees", many=True, read_only=True
    )

    class Meta:
        model = ProductionDailyLog
        fields = [
            "id",
            "date",
            "operator",
            "operator_employee",
            "operator_employee_id",
            "assistant_operators",
            "assistant_operator_ids",
            "shift",
            "sequence_no",
            "counter_segment",
            "cumulative_mold_count",
            "produced_mold_count",
            "cavities_snapshot",
            "defective_quantity",
            "defective_quantity_recorded",
            "defective_quantity_status",
            "theoretical_quantity",
            "qualified_quantity",
            "is_cancelled",
            "notes",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "operator_employee",
            "operator_employee_id",
            "assistant_operator_ids",
            "sequence_no",
            "counter_segment",
            "cumulative_mold_count",
            "cavities_snapshot",
            "defective_quantity",
            "is_cancelled",
            "defective_quantity_recorded",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        run = self.context.get("run") or getattr(self.instance, "run", None)
        production_date = attrs.get(
            "production_date", getattr(self.instance, "production_date", None)
        )
        operator = normalize_operator(
            attrs.get("operator", getattr(self.instance, "operator", ""))
        )
        if not operator:
            raise serializers.ValidationError({"operator": "作业员不能为空。"})
        attrs["operator"] = operator
        if run and production_date and operator:
            duplicate = ProductionDailyLog.objects.filter(
                run=run, production_date=production_date, operator=operator
            )
            if self.instance:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                raise serializers.ValidationError(
                    {"operator": "该作业员当天在此订单的生产记录已存在，请修改原记录。"}
                )

        if run and production_date:
            if run.status == ProductionRun.Status.PLANNED:
                raise serializers.ValidationError(
                    {"date": "待上机订单不能填写生产日报。"}
                )
            if run.status == ProductionRun.Status.CANCELLED and not run.loaded_at:
                raise serializers.ValidationError(
                    {"date": "未上模即取消的订单不能填写生产日报。"}
                )

            def local_date(value):
                if value is None:
                    return None
                if timezone.is_naive(value):
                    value = timezone.make_aware(
                        value, timezone.get_current_timezone()
                    )
                return timezone.localtime(value).date()

            loaded_date = local_date(run.loaded_at)
            unloaded_date = local_date(run.unloaded_at)
            if loaded_date and production_date < loaded_date:
                raise serializers.ValidationError(
                    {"date": "生产日期不能早于上模日期。"}
                )
            if (
                run.status == ProductionRun.Status.RUNNING
                and production_date > timezone.localdate()
            ):
                raise serializers.ValidationError(
                    {"date": "生产中订单的日报日期不能晚于今天。"}
                )
            if (
                run.status
                in (ProductionRun.Status.COMPLETED, ProductionRun.Status.CANCELLED)
                and unloaded_date
                and production_date > unloaded_date
            ):
                raise serializers.ValidationError(
                    {"date": "生产日期不能晚于下机日期。"}
                )

        produced = attrs.get(
            "produced_mold_count",
            getattr(self.instance, "produced_mold_count", 0),
        )
        if produced < 1:
            raise serializers.ValidationError(
                {"produced_mold_count": "生产模数必须大于0。"}
            )
        return attrs


class ProductionRunOrderInputSerializer(serializers.Serializer):
    order_id = serializers.IntegerField(min_value=1)
    planned_quantity = serializers.IntegerField(min_value=1)


class ProductionRunOrderAllocationSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    order_id = serializers.IntegerField()
    order_no = serializers.CharField()
    item_no = serializers.CharField(allow_blank=True)
    due_date = serializers.DateField(allow_null=True)
    planned_quantity = serializers.IntegerField()
    allocated_quantity = serializers.IntegerField()
    remaining_quantity = serializers.IntegerField()


class ProductionFinalYieldSerializer(serializers.ModelSerializer):
    run_id = serializers.IntegerField(read_only=True)
    confirmed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ProductionYieldRecord
        fields = [
            "id",
            "run_id",
            "source_order_ids",
            "production_quantity",
            "effective_shipped_quantity",
            "remaining_quantity",
            "yield_percent",
            "notes",
            "confirmed_by_name",
            "confirmed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "run_id",
            "source_order_ids",
            "production_quantity",
            "effective_shipped_quantity",
            "yield_percent",
            "confirmed_by_name",
            "confirmed_at",
            "created_at",
            "updated_at",
        ]

    @staticmethod
    def get_confirmed_by_name(obj) -> str | None:
        if not obj.confirmed_by_id:
            return None
        return obj.confirmed_by.get_full_name() or obj.confirmed_by.get_username()

    def validate_remaining_quantity(self, value):
        if value < 0:
            raise serializers.ValidationError("人工确认剩余数量不能小于0。")
        return value

    @staticmethod
    def _order_ids(run):
        ids = list(
            run.order_links.order_by("sequence", "id").values_list("order_id", flat=True)
        )
        if not ids and run.order_id:
            ids = [run.order_id]
        return list(dict.fromkeys(ids))

    def _snapshots(self, run):
        production_quantity = int(run.theoretical_quantity or 0)
        if production_quantity < 1:
            raise serializers.ValidationError(
                {"detail": "该生产任务还没有有效的机台模数，暂时不能确认最终良率。"}
            )
        order_ids = self._order_ids(run)
        from quality.services import delivered_quantities_by_order

        delivered = delivered_quantities_by_order(order_ids)
        effective_shipped_quantity = sum(int(delivered.get(order_id, 0) or 0) for order_id in order_ids)
        return order_ids, production_quantity, effective_shipped_quantity

    def validate(self, attrs):
        run = self.context.get("run") or getattr(self.instance, "run", None)
        if run is None:
            raise serializers.ValidationError({"run_id": "缺少生产任务。"})
        if run.status == ProductionRun.Status.CANCELLED:
            raise serializers.ValidationError({"detail": "已取消的生产任务不能确认最终良率。"})
        if run.status != ProductionRun.Status.COMPLETED:
            raise serializers.ValidationError({"detail": "请先结束生产任务，再确认最终良率。"})
        self._snapshots(run)
        return attrs

    def _save_snapshot(self, instance, validated_data, *, user):
        run = self.context.get("run") or instance.run
        order_ids, production_quantity, effective_shipped_quantity = self._snapshots(run)
        instance.run = run
        instance.source_order_ids = order_ids
        instance.production_quantity = production_quantity
        instance.effective_shipped_quantity = effective_shipped_quantity
        instance.remaining_quantity = validated_data.get(
            "remaining_quantity", instance.remaining_quantity if instance.pk else 0
        )
        instance.notes = validated_data.get("notes", instance.notes if instance.pk else "")
        instance.confirmed_by = user
        instance.save()
        return instance

    def create(self, validated_data):
        run = self.context["run"]
        instance = ProductionYieldRecord(run=run)
        return self._save_snapshot(instance, validated_data, user=self.context["request"].user)

    def update(self, instance, validated_data):
        return self._save_snapshot(
            instance,
            validated_data,
            user=self.context["request"].user,
        )


class ProductionRunSerializer(serializers.ModelSerializer):
    repair_confirmation = serializers.CharField(write_only=True, required=False, max_length=256)
    station = ProductionStationSerializer(read_only=True)
    station_id = serializers.PrimaryKeyRelatedField(
        source="station",
        queryset=ProductionStation.objects.filter(is_active=True),
        allow_null=True,
        required=False,
    )
    mold = ProductionMoldSerializer(read_only=True)
    mold_id = serializers.PrimaryKeyRelatedField(
        source="mold",
        queryset=MoldAsset.objects.filter(is_active=True).select_related("mold_model"),
        allow_null=True,
        required=False,
    )
    order_id = serializers.PrimaryKeyRelatedField(
        source="order",
        queryset=QualityOrder.objects.all(),
        allow_null=True,
        required=False,
    )
    product_specification_id = serializers.PrimaryKeyRelatedField(
        source="product_specification",
        queryset=ProductSpecification.objects.all(),
        allow_null=True,
        required=False,
    )
    daily_logs = ProductionDailyLogSerializer(many=True, read_only=True)
    produced_mold_count = serializers.IntegerField(read_only=True)
    good_quantity = serializers.IntegerField(read_only=True)
    defective_quantity = serializers.IntegerField(read_only=True)
    material_kg = serializers.DecimalField(
        max_digits=14, decimal_places=3, read_only=True
    )
    forming_material_weight_g = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True, allow_null=True
    )
    is_settled = serializers.BooleanField(read_only=True)
    actual_hours = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True
    )
    progress_percent = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True
    )
    remaining_mold_count = serializers.IntegerField(read_only=True)
    revenue = serializers.DecimalField(max_digits=18, decimal_places=2, read_only=True)
    total_cost = serializers.DecimalField(max_digits=18, decimal_places=2, read_only=True)
    profit = serializers.DecimalField(max_digits=18, decimal_places=2, read_only=True)
    hourly_efficiency = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True
    )
    created_by_name = serializers.SerializerMethodField()
    settled_by_name = serializers.SerializerMethodField()
    target_reached = serializers.BooleanField(read_only=True)
    theoretical_quantity = serializers.IntegerField(read_only=True)
    recorded_defective_quantity = serializers.IntegerField(read_only=True)
    qualified_production_quantity = serializers.IntegerField(read_only=True)
    overproduction_quantity = serializers.IntegerField(read_only=True)
    order_item_no = serializers.CharField(source="order.item_no", read_only=True)
    order_product_name = serializers.CharField(source="order.product_name", read_only=True)
    order_production_quantity = serializers.SerializerMethodField()
    order_remaining_quantity = serializers.SerializerMethodField()
    order_overproduction_quantity = serializers.SerializerMethodField()
    order_production_completed = serializers.SerializerMethodField()
    save_cavities_as_mold_default = serializers.BooleanField(
        write_only=True, required=False, default=False
    )
    selected_orders = ProductionRunOrderInputSerializer(
        many=True, write_only=True, required=False, allow_empty=False
    )
    order_change_reason = serializers.CharField(
        write_only=True, required=False, allow_blank=True, max_length=1000
    )
    order_allocations = serializers.SerializerMethodField()
    final_yield = ProductionFinalYieldSerializer(
        source="final_yield_record", read_only=True, allow_null=True
    )

    class Meta:
        model = ProductionRun
        validators = []
        fields = [
            "id",
            "station",
            "station_id",
            "mold",
            "mold_id",
            "order_id",
            "product_specification_id",
            "order_no",
            "specification",
            "material",
            "order_quantity",
            "cavities",
            "estimated_defect_rate",
            "estimated_defect_mode",
            "estimated_defect_quantity",
            "planned_mold_count",
            "compound_size",
            "large_strip_weight_g",
            "large_strip_count",
            "small_strip_weight_g",
            "small_strip_count",
            "strip_weight_kg",
            "strips_per_batch",
            "curing_seconds",
            "estimated_hours",
            "loaded_at",
            "expected_change_at",
            "material_changed_at",
            "unloaded_at",
            "status",
            "operator",
            "unit_price",
            "material_unit_price",
            "actual_good_quantity",
            "actual_defective_quantity",
            "total_material_kg",
            "labor_cost",
            "energy_cost",
            "other_cost",
            "settlement_notes",
            "is_settled",
            "settled_at",
            "settled_by_name",
            "notes",
            "continuation_of",
            "segment_no",
            "counter_segment",
            "paused_at",
            "pause_note",
            "is_ledger_only",
            "daily_logs",
            "produced_mold_count",
            "good_quantity",
            "defective_quantity",
            "material_kg",
            "forming_material_weight_g",
            "actual_hours",
            "progress_percent",
            "remaining_mold_count",
            "target_reached",
            "theoretical_quantity",
            "recorded_defective_quantity",
            "qualified_production_quantity",
            "overproduction_quantity",
            "order_item_no",
            "order_product_name",
            "order_production_quantity",
            "order_remaining_quantity",
            "order_overproduction_quantity",
            "order_production_completed",
            "save_cavities_as_mold_default",
            "repair_confirmation",
            "selected_orders",
            "order_change_reason",
            "order_allocations",
            "final_yield",
            "revenue",
            "total_cost",
            "profit",
            "hourly_efficiency",
            "created_by_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "actual_good_quantity",
            "actual_defective_quantity",
            "total_material_kg",
            "labor_cost",
            "energy_cost",
            "other_cost",
            "settlement_notes",
            "is_settled",
            "settled_at",
            "settled_by_name",
            "created_by_name",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            "order_no": {"required": False},
            "specification": {"required": False},
            "material": {"required": False, "allow_blank": True},
            "order_quantity": {"required": False},
            "planned_mold_count": {"required": False},
            "estimated_hours": {"required": False},
            "expected_change_at": {"required": False, "allow_null": True},
            "material_changed_at": {"required": False, "allow_null": True},
        }

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if request is not None and not can_manage_business(request.user):
            for name in PRODUCTION_FINANCIAL_FIELDS:
                fields.pop(name, None)
        return fields

    def to_internal_value(self, data):
        request = self.context.get("request")
        if (
            hasattr(data, "keys")
            and not PRODUCTION_FINANCIAL_FIELDS.isdisjoint(data.keys())
            and request is not None
            and not can_manage_business(request.user)
        ):
            raise BusinessManagementRequired()
        return super().to_internal_value(data)

    def get_created_by_name(self, obj) -> str:
        return obj.created_by.get_full_name() or obj.created_by.get_username()

    def get_settled_by_name(self, obj) -> str | None:
        if not obj.settled_by:
            return None
        return obj.settled_by.get_full_name() or obj.settled_by.get_username()

    def _order_production_total(self, obj):
        cache_name = "_serialized_order_production_total"
        if hasattr(obj, cache_name):
            return getattr(obj, cache_name)
        if obj.order_links.exists():
            value = sum(allocated for _link, allocated in obj.order_distribution())
            setattr(obj, cache_name, value)
            return value
        siblings = (
            ProductionRun.objects.filter(order_id=obj.order_id)
            if obj.order_id
            else ProductionRun.objects.filter(order_no=obj.order_no)
        ).exclude(status=ProductionRun.Status.CANCELLED).prefetch_related("daily_logs")
        value = sum(item.qualified_production_quantity for item in siblings)
        setattr(obj, cache_name, value)
        return value

    def get_order_production_quantity(self, obj) -> int:
        return self._order_production_total(obj)

    def get_order_remaining_quantity(self, obj) -> int:
        return max(obj.order_quantity - self._order_production_total(obj), 0)

    def get_order_overproduction_quantity(self, obj) -> int:
        return max(self._order_production_total(obj) - obj.order_quantity, 0)

    def get_order_production_completed(self, obj) -> bool:
        return self._order_production_total(obj) >= obj.order_quantity

    @extend_schema_field(ProductionRunOrderAllocationSerializer(many=True))
    def get_order_allocations(self, obj):
        allocated_by_link = {
            link.pk: allocated for link, allocated in obj.order_distribution()
        }
        links = list(obj.order_links.all())
        links.sort(
            key=lambda link: (
                link.due_date_snapshot is None,
                link.due_date_snapshot.isoformat() if link.due_date_snapshot else "",
                link.sequence,
                link.pk,
            )
        )
        return [
            {
                "id": link.pk,
                "order_id": link.order_id,
                "order_no": link.order.order_no,
                "item_no": link.order.item_no,
                "due_date": (
                    link.due_date_snapshot.isoformat()
                    if link.due_date_snapshot
                    else None
                ),
                "planned_quantity": link.planned_quantity,
                "allocated_quantity": allocated_by_link.get(link.pk, 0),
                "remaining_quantity": max(
                    int(link.planned_quantity)
                    - int(allocated_by_link.get(link.pk, 0)),
                    0,
                ),
            }
            for link in links
        ]

    def validate_estimated_defect_rate(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError("预估不良率必须在0至100之间。")
        return value

    def validate(self, attrs):
        instance = self.instance

        selected_orders = attrs.get("selected_orders")
        if selected_orders is not None:
            order_ids = [item["order_id"] for item in selected_orders]
            if len(order_ids) != len(set(order_ids)):
                raise serializers.ValidationError(
                    {"selected_orders": "同一订单不能在一个生产任务中重复选择。"}
                )
            orders = {
                order.pk: order
                for order in QualityOrder.objects.filter(pk__in=order_ids).select_related(
                    "product_specification"
                )
            }
            missing = [order_id for order_id in order_ids if order_id not in orders]
            if missing:
                raise serializers.ValidationError(
                    {"selected_orders": f"订单不存在：{', '.join(map(str, missing))}"}
                )
            unavailable = [
                orders[order_id]
                for order_id in order_ids
                if orders[order_id].status != QualityOrder.Status.OPEN
            ]
            if unavailable:
                labels = "、".join(
                    f"{order.order_no}/{order.item_no or '-'}" for order in unavailable
                )
                raise serializers.ValidationError(
                    {"selected_orders": f"已完成或已取消订单不可选择：{labels}"}
                )

            first = orders[order_ids[0]]
            normalized_specification = " ".join(
                str(first.specification or "").split()
            ).casefold()
            normalized_material = " ".join(
                str(first.material or "").split()
            ).casefold()
            mismatches = []
            for order_id in order_ids[1:]:
                order = orders[order_id]
                if (
                    " ".join(str(order.specification or "").split()).casefold()
                    != normalized_specification
                    or " ".join(str(order.material or "").split()).casefold()
                    != normalized_material
                ):
                    mismatches.append(f"{order.order_no}/{order.item_no or '-'}")
            if mismatches:
                raise serializers.ValidationError(
                    {
                        "selected_orders": (
                            "只能合并规格和材质完全相同的订单；不一致："
                            + "、".join(mismatches)
                        )
                    }
                )

            ordered = sorted(
                selected_orders,
                key=lambda item: (
                    orders[item["order_id"]].due_date is None,
                    orders[item["order_id"]].due_date
                    or date.max,
                    order_ids.index(item["order_id"]),
                ),
            )
            # Persist the same due-date order used for production allocation.
            # This also prevents an edit form from treating harmless display
            # reordering as an order-link change that requires a reason.
            attrs["selected_orders"] = ordered
            primary = orders[ordered[0]["order_id"]]
            attrs["order"] = primary
            attrs["order_no"] = primary.order_no
            attrs["specification"] = first.specification
            attrs["material"] = first.material
            attrs["product_specification"] = first.product_specification
            attrs["order_quantity"] = sum(
                int(item["planned_quantity"]) for item in selected_orders
            )

            if instance:
                before = [
                    (link.order_id, link.planned_quantity)
                    for link in instance.order_links.order_by("sequence", "id")
                ]
                after = [
                    (item["order_id"], item["planned_quantity"])
                    for item in ordered
                ]
                if before != after and not str(attrs.get("order_change_reason") or "").strip():
                    raise serializers.ValidationError(
                        {"order_change_reason": "修改生产任务关联订单时必须填写修改原因。"}
                    )

        # A manual ledger task does not occupy a live machine, so the same
        # machine/order can legitimately be recorded again after a counter
        # reset or an urgent-order change.  ``segment_no`` has a model default
        # of 1, which used to make the second record collide with the database
        # uniqueness constraint.  Allocate the next segment only when the
        # caller did not explicitly choose one; explicit values keep their
        # normal duplicate validation.
        if (
            instance is None
            and attrs.get("is_ledger_only", False)
            and "segment_no" not in self.initial_data
        ):
            station = attrs.get("station")
            order_no = str(attrs.get("order_no") or "").strip()
            if station is not None and order_no:
                latest_segment = (
                    ProductionRun.objects.filter(
                        station=station,
                        order_no=order_no,
                    ).aggregate(value=Max("segment_no"))["value"]
                    or 0
                )
                attrs["segment_no"] = int(latest_segment) + 1

        if instance:
            requested_status = attrs.get("status", instance.status)
            if (
                requested_status == ProductionRun.Status.CANCELLED
                and instance.status != ProductionRun.Status.CANCELLED
            ):
                raise serializers.ValidationError(
                    {"status": "请使用详情中的“取消误录任务”操作，并填写取消原因。"}
                )
            allowed_status_changes = {
                (
                    ProductionRun.Status.RUNNING,
                    ProductionRun.Status.COMPLETED,
                ),
            }
            if (
                requested_status != instance.status
                and (instance.status, requested_status) not in allowed_status_changes
            ):
                raise serializers.ValidationError(
                    {
                        "status": (
                            "不允许通过普通编辑执行该状态变化；已开始或已结束的"
                            "订单不能退回待上机。"
                        )
                    }
                )
            if instance.status != ProductionRun.Status.PLANNED:
                requested_station = attrs.get("station", instance.station)
                requested_station_id = (
                    requested_station.pk if requested_station else None
                )
                if (
                    "station" in attrs
                    and requested_station_id != instance.station_id
                    and not instance.is_ledger_only
                ):
                    raise serializers.ValidationError(
                        {"station_id": "订单开始生产后不能更换机台。"}
                    )
                requested_mold = attrs.get("mold", instance.mold)
                requested_mold_id = requested_mold.pk if requested_mold else None
                if (
                    "mold" in attrs
                    and requested_mold_id != instance.mold_id
                    and not instance.is_ledger_only
                ):
                    raise serializers.ValidationError(
                        {"mold_id": "订单开始生产后不能更换模具。"}
                    )
                requested_order = attrs.get("order", instance.order)
                requested_order_id = requested_order.pk if requested_order else None
                if (
                    selected_orders is None
                    and "order" in attrs
                    and requested_order_id != instance.order_id
                ):
                    raise serializers.ValidationError(
                        {"order_id": "订单开始生产后不能更换关联订单明细。"}
                    )
                requested_specification = attrs.get(
                    "product_specification", instance.product_specification
                )
                requested_specification_id = (
                    requested_specification.pk if requested_specification else None
                )
                if (
                    selected_orders is None
                    and "product_specification" in attrs
                    and requested_specification_id != instance.product_specification_id
                ):
                    raise serializers.ValidationError(
                        {"product_specification_id": "订单开始生产后不能更换关联产品规格。"}
                    )
            if (
                instance.status == ProductionRun.Status.PLANNED
                and attrs.get("loaded_at") is not None
            ):
                raise serializers.ValidationError(
                    {
                        "loaded_at": (
                            "待上机订单不能通过普通编辑填写上模时间，"
                            "请使用“确认上机”操作。"
                        )
                    }
                )

        def current(name, default=None):
            if name in attrs:
                return attrs[name]
            return getattr(instance, name, default) if instance else default

        if not instance and "is_ledger_only" not in attrs and current("station") is None:
            attrs["is_ledger_only"] = True

        selected_order = current("order")
        if not instance and selected_order is not None:
            attrs.setdefault("order_no", selected_order.order_no)
            attrs.setdefault("specification", selected_order.specification)
            attrs.setdefault("material", selected_order.material)
            attrs.setdefault("order_quantity", selected_order.order_quantity)
            attrs.setdefault(
                "product_specification", selected_order.product_specification
            )
        if current("is_ledger_only", False) and selected_order is None:
            raise serializers.ValidationError(
                {"order_id": "手工账生产任务必须关联订单号＋项次确定的唯一订单。"}
            )

        selected_mold = current("mold")
        if (
            "cavities" not in attrs
            and selected_mold is not None
            and selected_mold.default_cavities
        ):
            attrs["cavities"] = selected_mold.default_cavities
        order_quantity = current("order_quantity", 0) or 0
        cavities = current("cavities", 0) or 0
        defect_rate = current("estimated_defect_rate", Decimal("0")) or Decimal("0")
        defect_mode = current(
            "estimated_defect_mode", ProductionRun.DefectEstimateMode.RATE
        )
        defect_quantity = current("estimated_defect_quantity", 0) or 0
        if order_quantity < 1:
            raise serializers.ValidationError(
                {"order_quantity": "订单数量必须大于0。"}
            )
        if cavities < 1:
            raise serializers.ValidationError({"cavities": "模具孔数必须大于0。"})

        plan_drivers_changed = any(
            field in attrs
            for field in (
                "order_quantity",
                "cavities",
                "estimated_defect_rate",
                "estimated_defect_mode",
                "estimated_defect_quantity",
            )
        )
        if "planned_mold_count" not in attrs and (not instance or plan_drivers_changed):
            if defect_mode == ProductionRun.DefectEstimateMode.QUANTITY:
                target_quantity = Decimal(order_quantity + defect_quantity)
            else:
                target_quantity = Decimal(order_quantity) * (
                    Decimal("1") + Decimal(defect_rate) / Decimal("100")
                )
            attrs["planned_mold_count"] = max(
                math.ceil(target_quantity / Decimal(cavities)), 1
            )
        planned_mold_count = attrs.get(
            "planned_mold_count", current("planned_mold_count", 0)
        )
        if planned_mold_count < 1:
            raise serializers.ValidationError(
                {"planned_mold_count": "计划生产模数必须大于0。"}
            )

        curing_seconds = current("curing_seconds", 0) or 0
        hour_drivers_changed = any(
            field in attrs for field in ("planned_mold_count", "curing_seconds")
        ) or plan_drivers_changed
        should_calculate_hours = (
            (not instance and "estimated_hours" not in attrs)
            or (
                instance
                and "estimated_hours" not in attrs
                and hour_drivers_changed
            )
            or (
                "estimated_hours" in attrs
                and attrs.get("estimated_hours") == Decimal("0")
                and curing_seconds
            )
        )
        if should_calculate_hours:
            attrs["estimated_hours"] = (
                Decimal(planned_mold_count)
                * Decimal(curing_seconds)
                / Decimal("3600")
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        loaded_at = current("loaded_at")
        unloaded_at = current("unloaded_at")
        status_value = current("status", ProductionRun.Status.PLANNED)
        if "status" not in attrs:
            if not instance and unloaded_at:
                status_value = ProductionRun.Status.COMPLETED
                attrs["status"] = status_value
            elif (
                not instance
                and loaded_at
            ):
                status_value = ProductionRun.Status.RUNNING
                attrs["status"] = status_value
            elif (
                instance
                and instance.status == ProductionRun.Status.RUNNING
                and "unloaded_at" in attrs
                and unloaded_at
            ):
                status_value = ProductionRun.Status.COMPLETED
                attrs["status"] = status_value

        if (
            instance
            and instance.status != ProductionRun.Status.RUNNING
            and status_value == ProductionRun.Status.RUNNING
        ):
            raise serializers.ValidationError(
                {"status": "订单不能通过编辑直接改为生产中；待上机订单请使用“确认上机”操作。"}
            )
        if (
            instance
            and instance.status == ProductionRun.Status.PLANNED
            and status_value == ProductionRun.Status.COMPLETED
        ):
            raise serializers.ValidationError(
                {"status": "待上机订单必须先确认上机，不能直接标记为已完成。"}
            )

        estimated_hours = attrs.get(
            "estimated_hours", current("estimated_hours", Decimal("0"))
        ) or Decimal("0")
        expected_change_at = current("expected_change_at")
        explicit_expected_override = (
            "expected_change_at" in attrs and attrs["expected_change_at"] is not None
        )
        expected_drivers_changed = (
            instance is None
            or "loaded_at" in attrs
            or "estimated_hours" in attrs
        )
        if not loaded_at:
            if explicit_expected_override:
                raise serializers.ValidationError(
                    {"expected_change_at": "未填写上模时间时不能填写预计换模时间。"}
                )
            expected_change_at = None
            attrs["expected_change_at"] = None
        elif not explicit_expected_override and (
            expected_drivers_changed
            or expected_change_at is None
            or attrs.get("expected_change_at", object()) is None
        ):
            expected_change_at = loaded_at + timedelta(
                seconds=float(Decimal(estimated_hours) * Decimal("3600"))
            )
            attrs["expected_change_at"] = expected_change_at
        if loaded_at and expected_change_at and expected_change_at < loaded_at:
            raise serializers.ValidationError(
                {"expected_change_at": "预计换模时间不能早于上模时间。"}
            )

        candidate = copy.copy(instance) if instance else ProductionRun()
        for field_name in [
            "station",
            "mold",
            "order",
            "product_specification",
            "order_no",
            "specification",
            "material",
            "order_quantity",
            "cavities",
            "estimated_defect_rate",
            "estimated_defect_mode",
            "estimated_defect_quantity",
            "planned_mold_count",
            "compound_size",
            "large_strip_weight_g",
            "large_strip_count",
            "small_strip_weight_g",
            "small_strip_count",
            "strip_weight_kg",
            "strips_per_batch",
            "curing_seconds",
            "estimated_hours",
            "loaded_at",
            "expected_change_at",
            "material_changed_at",
            "unloaded_at",
            "status",
            "operator",
            "unit_price",
            "material_unit_price",
            "notes",
            "continuation_of",
            "segment_no",
            "counter_segment",
            "paused_at",
            "pause_note",
            "is_ledger_only",
        ]:
            if field_name in attrs:
                setattr(candidate, field_name, attrs[field_name])
        invalidating_fields = ("cavities", "unit_price", "material_unit_price")
        if instance and instance.settled_at and any(
            field in attrs and attrs[field] != getattr(instance, field)
            for field in invalidating_fields
        ):
            candidate.settled_at = None
            candidate.settled_by = None
        try:
            candidate.clean()
        except DjangoValidationError as exc:
            details = exc.message_dict
            if "station" in details:
                details["station_id"] = details.pop("station")
            if "mold" in details:
                details["mold_id"] = details.pop("mold")
            raise serializers.ValidationError(details) from exc

        ledger_only = current("is_ledger_only", False)
        if status_value in ProductionRun.ACTIVE_STATUSES and not ledger_only:
            station = current("station")
            mold = current("mold")
            active = ProductionRun.objects.filter(status__in=ProductionRun.ACTIVE_STATUSES)
            if instance:
                active = active.exclude(pk=instance.pk)
            if station and active.filter(station=station).exists():
                raise serializers.ValidationError(
                    {"station_id": "该机台已有待上机或生产中的订单。"}
                )
            if mold and active.filter(mold=mold).exists():
                raise serializers.ValidationError(
                    {"mold_id": "该模具已用于另一条未结束的生产订单。"}
                )
        station = current("station")
        order_no = current("order_no", "")
        duplicate_order = ProductionRun.objects.filter(station=station, order_no=order_no)
        if instance:
            duplicate_order = duplicate_order.exclude(pk=instance.pk)
        if station and order_no and duplicate_order.exists() and not ledger_only:
            raise serializers.ValidationError(
                {"order_no": "该机台已存在相同订单号的生产记录。"}
            )
        return attrs

    def _has_explicit_expected_override(self):
        raw = self.initial_data.get("expected_change_at") if self.initial_data else None
        return raw not in (None, "")

    def create(self, validated_data):
        confirmation = validated_data.pop("repair_confirmation", None)
        save_mold_default = validated_data.pop("save_cavities_as_mold_default", False)
        selected_orders = validated_data.pop("selected_orders", None)
        validated_data.pop("order_change_reason", None)
        instance = ProductionRun(**validated_data)
        instance._preserve_expected_change = self._has_explicit_expected_override()
        try:
            with transaction.atomic():
                if instance.station_id:
                    instance.station = ProductionStation.objects.select_for_update().get(
                        pk=instance.station_id
                    )
                    if (
                        instance.is_ledger_only
                        and "segment_no" not in self.initial_data
                    ):
                        latest_segment = (
                            ProductionRun.objects.filter(
                                station=instance.station,
                                order_no=instance.order_no,
                            ).aggregate(value=Max("segment_no"))["value"]
                            or 0
                        )
                        instance.segment_no = int(latest_segment) + 1
                if instance.mold_id:
                    locked_mold = (
                        MoldAsset.objects.select_for_update()
                        .filter(pk=instance.mold_id)
                        .first()
                    )
                    if locked_mold is None or not locked_mold.is_active:
                        raise serializers.ValidationError(
                            {"mold_id": "所选模具已删除，请刷新后重新选择。"}
                        )
                    instance.mold = locked_mold
                    if save_mold_default:
                        locked_mold.default_cavities = instance.cavities
                        locked_mold.save(update_fields=["default_cavities", "updated_at"])
                instance.full_clean()
                instance.save()
                if instance.mold_id and instance.status == ProductionRun.Status.RUNNING:
                    from molds.cavities import check_mount
                    check_mount(instance.mold, instance.created_by, confirmation,
                                instance.mold.current_machine_id, instance)
                self._replace_order_links(instance, selected_orders)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict) from exc
        except IntegrityError as exc:
            raise serializers.ValidationError(
                {"detail": "生产记录与现有机台、模具或订单发生冲突，请刷新后重试。"}
            ) from exc
        return instance

    def update(self, instance, validated_data):
        validated_data.pop("repair_confirmation", None)
        save_mold_default = validated_data.pop("save_cavities_as_mold_default", False)
        selected_orders = validated_data.pop("selected_orders", None)
        order_change_reason = str(
            validated_data.pop("order_change_reason", "") or ""
        ).strip()
        try:
            with transaction.atomic():
                instance = ProductionRun.objects.select_for_update().get(pk=instance.pk)
                before_orders = self._order_link_snapshot(instance)
                original_mold_id = instance.mold_id
                invalidating_fields = (
                    "cavities",
                    "unit_price",
                    "material_unit_price",
                )
                invalidates_settlement = bool(
                    instance.settled_at
                    and any(
                        field in validated_data
                        and validated_data[field] != getattr(instance, field)
                        for field in invalidating_fields
                    )
                )
                if invalidates_settlement:
                    request = self.context.get("request")
                    invalidate_settlement(instance, request.user)
                for attribute, value in validated_data.items():
                    setattr(instance, attribute, value)
                instance._preserve_expected_change = (
                    self._has_explicit_expected_override()
                )
                if instance.station_id:
                    instance.station = ProductionStation.objects.select_for_update().get(
                        pk=instance.station_id
                    )
                mold_ids = {
                    mold_id
                    for mold_id in [original_mold_id, instance.mold_id]
                    if mold_id
                }
                locked_molds = {}
                if mold_ids:
                    locked_molds = {
                        mold.pk: mold
                        for mold in MoldAsset.objects.select_for_update()
                        .filter(pk__in=mold_ids)
                        .order_by("pk")
                    }
                if instance.mold_id:
                    locked_mold = locked_molds.get(instance.mold_id)
                    if locked_mold is None:
                        raise serializers.ValidationError(
                            {"mold_id": "所选模具不存在，请刷新后重新选择。"}
                        )
                    instance.mold = locked_mold
                    if not instance.mold.is_active and (
                        instance.mold_id != original_mold_id
                        or instance.status in ProductionRun.ACTIVE_STATUSES
                    ):
                        raise serializers.ValidationError(
                            {"mold_id": "所选模具已删除，请刷新后重新选择。"}
                        )
                    if save_mold_default:
                        instance.mold.default_cavities = instance.cavities
                        instance.mold.save(
                            update_fields=["default_cavities", "updated_at"]
                        )
                instance.full_clean()
                instance.save()
                if selected_orders is not None:
                    self._replace_order_links(instance, selected_orders)
                    after_orders = self._order_link_snapshot(instance)
                    if before_orders != after_orders:
                        request = self.context.get("request")
                        ProductionRecordAudit.objects.create(
                            run=instance,
                            action=ProductionRecordAudit.Action.UPDATED,
                            before={"selected_orders": before_orders},
                            after={"selected_orders": after_orders},
                            reason=order_change_reason,
                            changed_by=request.user,
                        )
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict) from exc
        except IntegrityError as exc:
            raise serializers.ValidationError(
                {"detail": "生产记录与现有机台、模具或订单发生冲突，请刷新后重试。"}
            ) from exc
        return instance

    @staticmethod
    def _order_link_snapshot(instance):
        return [
            {
                "order_id": link.order_id,
                "order_no": link.order.order_no,
                "item_no": link.order.item_no,
                "planned_quantity": link.planned_quantity,
                "due_date": (
                    link.due_date_snapshot.isoformat()
                    if link.due_date_snapshot
                    else None
                ),
            }
            for link in instance.order_links.select_related("order").order_by(
                "sequence", "id"
            )
        ]

    @staticmethod
    def _replace_order_links(instance, selected_orders):
        if selected_orders is None:
            if instance.order_id and not instance.order_links.exists():
                ProductionRunOrder.objects.create(
                    run=instance,
                    order=instance.order,
                    planned_quantity=instance.order_quantity,
                    due_date_snapshot=instance.order.due_date,
                    sequence=1,
                )
            return
        order_ids = [item["order_id"] for item in selected_orders]
        orders = {
            order.pk: order
            for order in QualityOrder.objects.filter(pk__in=order_ids)
        }
        instance.order_links.all().delete()
        for sequence, item in enumerate(selected_orders, start=1):
            order = orders[item["order_id"]]
            ProductionRunOrder.objects.create(
                run=instance,
                order=order,
                planned_quantity=item["planned_quantity"],
                due_date_snapshot=order.due_date,
                sequence=sequence,
            )


class StartProductionRunSerializer(serializers.Serializer):
    repair_confirmation = serializers.CharField(required=False, max_length=256)
    loaded_at = serializers.DateTimeField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    confirm_warnings = serializers.BooleanField(required=False, default=False)


class ProductionCounterLogSerializer(serializers.ModelSerializer):
    """Cumulative counter hand-off entry used by the mobile production ledger."""

    date = serializers.DateField(
        source="production_date", required=False, allow_null=True
    )
    operator_employee_id = serializers.PrimaryKeyRelatedField(
        source="employee",
        queryset=QualityEmployee.objects.filter(
            is_active=True, production_enabled=True
        ),
        required=False,
        allow_null=True,
    )
    assistant_operator_ids = serializers.PrimaryKeyRelatedField(
        source="assistant_employees",
        queryset=QualityEmployee.objects.filter(
            is_active=True, production_enabled=True
        ),
        many=True,
        required=False,
    )
    operator = serializers.CharField(required=False, allow_blank=True, max_length=100)
    shift = serializers.ChoiceField(
        choices=ProductionDailyLog.Shift.choices, required=False, allow_blank=True
    )
    cumulative_mold_count = serializers.IntegerField(min_value=1)
    cavities_snapshot = serializers.IntegerField(min_value=1, required=False)
    defective_quantity = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    defective_quantity_status = serializers.CharField(read_only=True)
    confirm_warnings = serializers.BooleanField(write_only=True, required=False, default=False)
    theoretical_quantity = serializers.IntegerField(read_only=True)
    qualified_quantity = serializers.IntegerField(read_only=True)
    operator_pending = serializers.BooleanField(read_only=True)
    operator_employee = ProductionEmployeeSerializer(source="employee", read_only=True)
    assistant_operators = ProductionEmployeeSerializer(
        source="assistant_employees", many=True, read_only=True
    )

    class Meta:
        model = ProductionDailyLog
        fields = [
            "id",
            "date",
            "operator",
            "operator_employee_id",
            "assistant_operator_ids",
            "assistant_operators",
            "operator_employee",
            "shift",
            "sequence_no",
            "counter_segment",
            "cumulative_mold_count",
            "produced_mold_count",
            "cavities_snapshot",
            "defective_quantity",
            "theoretical_quantity",
            "defective_quantity_recorded",
            "defective_quantity_status",
            "qualified_quantity",
            "operator_pending",
            "notes",
            "is_cancelled",
            "confirm_warnings",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "sequence_no",
            "counter_segment",
            "produced_mold_count",
            "is_cancelled",
            "defective_quantity_recorded",
            "created_at",
            "updated_at",
        ]

    @staticmethod
    def suggested_shift():
        local = timezone.localtime()
        minute = local.hour * 60 + local.minute
        return (
            ProductionDailyLog.Shift.DAY
            if 7 * 60 + 30 <= minute < 19 * 60 + 30
            else ProductionDailyLog.Shift.NIGHT
        )

    def validate(self, attrs):
        run = self.context["run"]
        if (
            self.instance is None
            and "production_date" not in attrs
            and "date" not in self.initial_data
        ):
            attrs["production_date"] = timezone.localdate()
        if self.instance is None and "shift" not in attrs:
            attrs["shift"] = self.suggested_shift()
        employee = attrs.get(
            "employee",
            getattr(self.instance, "employee", None),
        )
        operator = normalize_operator(
            attrs.get("operator", getattr(self.instance, "operator", ""))
        )
        if employee:
            operator = employee.name
        if employee is None and operator:
            try:
                employee = resolve_or_create_production_employee(operator)
            except DjangoValidationError as exc:
                raise serializers.ValidationError(
                    exc.message_dict if hasattr(exc, "message_dict") else {"operator": exc.messages}
                ) from exc
            attrs["employee"] = employee
            operator = employee.name
        attrs["operator"] = operator
        if "cavities_snapshot" not in attrs:
            if self.instance is None:
                attrs["cavities_snapshot"] = run.cavities
        cumulative = attrs.get(
            "cumulative_mold_count",
            getattr(self.instance, "cumulative_mold_count", 0),
        )
        cavities = attrs.get(
            "cavities_snapshot",
            getattr(self.instance, "cavities_snapshot", run.cavities),
        )
        defective = attrs.get(
            "defective_quantity",
            getattr(self.instance, "defective_quantity", 0),
        )
        if "defective_quantity" in attrs:
            attrs["defective_quantity_recorded"] = attrs["defective_quantity"] is not None
            attrs["defective_quantity"] = attrs["defective_quantity"] or 0
        elif self.instance is None:
            attrs["defective_quantity_recorded"] = False
        if (defective or 0) > cumulative * cavities:
            raise serializers.ValidationError(
                {"defective_quantity": "不良数量不能超过当前累计读数对应的理论数量。"}
            )
        confirm = attrs.pop("confirm_warnings", False)
        duplicate = ProductionDailyLog.objects.filter(
            run=run,
            is_cancelled=False,
            production_date=attrs.get("production_date"),
            shift=attrs.get("shift", getattr(self.instance, "shift", "")),
            operator=operator,
            cumulative_mold_count=cumulative,
        )
        if self.instance:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists() and not confirm:
            raise serializers.ValidationError(
                {
                    "warnings": [
                        "发现同订单、日期、班次、人员和累计模数的相似记录；"
                        "确认不是重复后请提交 confirm_warnings=true。"
                    ]
                }
            )
        attrs["_confirmed_duplicate"] = bool(confirm and duplicate.exists())
        return attrs


class PauseProductionRunSerializer(serializers.Serializer):
    mode = serializers.ChoiceField(
        choices=[("ON_MACHINE", "暂时停机、不下模"), ("UNLOADED", "暂停并下机")]
    )
    slot_id = serializers.PrimaryKeyRelatedField(
        source="slot",
        queryset=RackSlot.objects.select_related("zone__level__rack"),
        required=False,
        allow_null=True,
    )
    paused_at = serializers.DateTimeField(required=False)
    note = serializers.CharField(required=False, allow_blank=True)
    confirm_warnings = serializers.BooleanField(required=False, default=False)


class ResumeProductionRunSerializer(serializers.Serializer):
    repair_confirmation = serializers.CharField(required=False, max_length=256)
    station_id = serializers.PrimaryKeyRelatedField(
        source="station",
        queryset=ProductionStation.objects.filter(is_active=True),
        required=False,
        allow_null=True,
    )
    mold_id = serializers.PrimaryKeyRelatedField(
        source="mold",
        queryset=MoldAsset.objects.filter(is_active=True),
        required=False,
        allow_null=True,
    )
    cavities = serializers.IntegerField(min_value=1, required=False)
    planned_mold_count = serializers.IntegerField(min_value=1, required=False)
    save_cavities_as_mold_default = serializers.BooleanField(required=False, default=False)
    loaded_at = serializers.DateTimeField(required=False)
    note = serializers.CharField(required=False, allow_blank=True)
    confirm_warnings = serializers.BooleanField(required=False, default=False)


class ResetProductionCounterSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True)


class CancelProductionLogSerializer(serializers.Serializer):
    reason = serializers.CharField()


class CancelProductionRunSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True)

    def validate_reason(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("取消误录任务必须填写原因。")
        return value


class CompleteLedgerTaskSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True)
    confirm_below_target = serializers.BooleanField(required=False, default=False)


class ProductionRecordAuditSerializer(serializers.ModelSerializer):
    changed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ProductionRecordAudit
        fields = [
            "id",
            "daily_log",
            "action",
            "before",
            "after",
            "reason",
            "changed_by_name",
            "changed_at",
        ]

    def get_changed_by_name(self, obj) -> str:
        return obj.changed_by.get_full_name() or obj.changed_by.get_username()

    def to_representation(self, instance):
        payload = super().to_representation(instance)
        request = self.context.get("request")
        if request is not None and not can_manage_business(request.user):
            for key in ("before", "after"):
                values = payload.get(key)
                if isinstance(values, dict):
                    payload[key] = {
                        name: value
                        for name, value in values.items()
                        if name not in {"was_settled", "settlement_invalidated"}
                    }
        return payload


class CompleteProductionRunSerializer(serializers.Serializer):
    unloaded_at = serializers.DateTimeField(required=False)


class CompleteAndPutawayProductionRunSerializer(serializers.Serializer):
    slot_id = serializers.PrimaryKeyRelatedField(
        source="slot",
        queryset=RackSlot.objects.select_related("zone__level__rack"),
    )
    unloaded_at = serializers.DateTimeField(required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    confirm_warnings = serializers.BooleanField(required=False, default=False)


class ProductionSettlementSerializer(serializers.Serializer):
    actual_good_quantity = serializers.IntegerField(min_value=0)
    actual_defective_quantity = serializers.IntegerField(min_value=0)
    total_material_kg = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0")
    )
    labor_cost = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0")
    )
    energy_cost = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0")
    )
    other_cost = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0")
    )
    settlement_notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        run = self.context["run"]
        may_settle = run.status == ProductionRun.Status.COMPLETED or (
            run.status == ProductionRun.Status.CANCELLED and run.loaded_at is not None
        )
        if not may_settle:
            raise serializers.ValidationError(
                {"detail": "只有已完成或已上模后取消的订单可以结算。"}
            )
        expected_quantity = run.produced_mold_count * run.cavities
        actual_quantity = (
            attrs["actual_good_quantity"] + attrs["actual_defective_quantity"]
        )
        if actual_quantity != expected_quantity:
            raise serializers.ValidationError(
                {
                    "actual_good_quantity": (
                        f"实际良品与实际不良之和必须等于累计生产模数乘以模具孔数"
                        f"（当前应为{expected_quantity}件）。"
                    )
                }
            )
        return attrs


class ProductionSettlementRevisionSerializer(serializers.ModelSerializer):
    changed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ProductionSettlementRevision
        fields = [
            "revision_no",
            "action",
            "cavities",
            "produced_mold_count",
            "unit_price",
            "material_unit_price",
            "actual_good_quantity",
            "actual_defective_quantity",
            "total_material_kg",
            "labor_cost",
            "energy_cost",
            "other_cost",
            "settlement_notes",
            "changed_by_name",
            "changed_at",
        ]

    def get_changed_by_name(self, obj) -> str:
        return obj.changed_by.get_full_name() or obj.changed_by.get_username()


class ProductionSettlementDetailSerializer(serializers.Serializer):
    run = ProductionRunSerializer(read_only=True)
    revisions = ProductionSettlementRevisionSerializer(many=True, read_only=True)
