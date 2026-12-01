from decimal import Decimal

from django.db import transaction
from rest_framework import serializers

from .models import (
    InventoryBatch,
    InventoryContainer,
    InventoryLocation,
    InventoryOutbound,
    InventoryOutboundLine,
    InventoryProduct,
    InventoryTransaction,
    InventoryTopUp,
    MaterialRemainder,
    MaterialRemainderUse,
)
from .services import create_inventory_outbound, create_inventory_receipt
from quality.models import QualityEmployee, QualityOrder
from quality.unit_weights import latest_saved_product_unit_weight


class InventoryProductSerializer(serializers.ModelSerializer):
    latest_quality_unit_weight_g = serializers.SerializerMethodField()
    effective_unit_weight_g = serializers.SerializerMethodField()

    class Meta:
        model = InventoryProduct
        fields = [
            "id", "product_code", "product_name", "specification", "material",
            "unit_weight_g", "latest_quality_unit_weight_g", "effective_unit_weight_g",
            "product_specification", "is_active", "notes",
            "created_at", "updated_at",
        ]

    def get_latest_quality_unit_weight_g(self, obj):
        # Product list queries annotate this field in one database query.  Nested
        # product serializers (locations/containers/batches) deliberately avoid
        # looking it up row-by-row, which would make the inventory screen issue
        # hundreds of extra queries as the warehouse grows.
        if not hasattr(obj, "latest_quality_unit_weight_g"):
            return None
        annotated = getattr(obj, "latest_quality_unit_weight_g", None)
        if annotated is not None:
            return str(Decimal(annotated).quantize(Decimal("0.00001")))
        latest = latest_saved_product_unit_weight(
            product_specification_id=obj.product_specification_id,
            specification=obj.specification,
            material=obj.material,
        )
        return str(latest.unit_weight_g.quantize(Decimal("0.00001"))) if latest else None

    def get_effective_unit_weight_g(self, obj):
        latest = self.get_latest_quality_unit_weight_g(obj)
        if latest is not None:
            return latest
        return str(obj.unit_weight_g.quantize(Decimal("0.00001"))) if obj.unit_weight_g is not None else None


class InventoryLocationSerializer(serializers.ModelSerializer):
    container = serializers.SerializerMethodField()
    containers = serializers.SerializerMethodField()

    class Meta:
        model = InventoryLocation
        fields = [
            "id", "code", "rack_code", "rack_type", "level_no", "position_no",
            "label", "is_active", "allows_basket", "allows_bag", "allows_multiple_containers", "container", "containers",
        ]

    def get_container(self, obj):
        return None if obj.allows_multiple_containers or not obj.active_stock else self._container(obj.active_stock[0])

    def get_containers(self, obj):
        return [self._container(container) for container in obj.active_stock] if obj.allows_multiple_containers else []

    @staticmethod
    def _container(container):
        return {
            "id": container.pk,
            "container_code": container.container_code,
            "container_type": container.container_type,
            "batch_no": container.batch.batch_no,
            "product_id": container.batch.product_id,
            "product_name": container.batch.product.product_name,
            "product_code": container.batch.product.product_code,
            "specification": container.batch.product.specification,
            "material": container.batch.product.material,
            "quantity": container.quantity,
            "quality_status": container.batch.quality_status,
            "bag_count": container.bag_count,
            "pieces_per_bag": container.pieces_per_bag,
            "inspector_name": (
                container.batch.inspector.name if container.batch.inspector_id else ""
            ),
            "inspector_id": container.batch.inspector_id,
            "inspected_on": container.batch.inspected_on,
            "received_on": container.batch.received_on,
            "unit_weight_g": container.batch.product.unit_weight_g,
            "updated_at": container.updated_at,
            "source_return_no": container.batch.source_note if container.batch.source_type == InventoryBatch.SourceType.CUSTOMER_RETURN else "",
            "customer_only": container.batch.customer_only,
        }


class InventoryBatchSerializer(serializers.ModelSerializer):
    product = InventoryProductSerializer(read_only=True)
    total_quantity = serializers.SerializerMethodField()
    total_containers = serializers.SerializerMethodField()

    class Meta:
        model = InventoryBatch
        fields = [
            "id", "batch_no", "product", "received_on", "source_type", "source_note", "source_return_case", "customer_only",
            "quality_status", "inspector", "inspected_on", "notes", "total_quantity",
            "total_containers", "created_at", "updated_at",
        ]

    def get_total_quantity(self, obj):
        return sum(item.quantity for item in obj.containers.filter(status=InventoryContainer.Status.ACTIVE))

    def get_total_containers(self, obj):
        return obj.containers.filter(status=InventoryContainer.Status.ACTIVE).count()


class InventoryReceiptProductSerializer(serializers.ModelSerializer):
    """Receipt identity may already exist; it is not a product-create request."""

    class Meta:
        model = InventoryProduct
        fields = [
            "product_code", "product_name", "specification", "material",
            "unit_weight_g", "product_specification", "notes",
        ]
        # The service reuses an exact existing identity atomically. Keep the
        # dictionary serializer's uniqueness checks for actual product edits.
        validators = []

    def validate(self, attrs):
        for field in ("product_code", "product_name", "specification", "material"):
            attrs[field] = str(attrs.get(field) or "").strip()
        if not any(attrs[field] for field in ("product_code", "product_name", "specification")):
            raise serializers.ValidationError("产品编号、产品名称、规格至少填写一项。")
        return attrs


class InventoryReceiptSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(required=False, allow_null=True)
    product = InventoryReceiptProductSerializer(required=False)
    unit_weight_g = serializers.DecimalField(
        max_digits=14, decimal_places=5, required=False, allow_null=True,
        min_value=Decimal("0.00001"),
    )
    batch_no = serializers.CharField(required=False, allow_blank=True, max_length=80)
    received_on = serializers.DateField(required=False)
    source_type = serializers.ChoiceField(choices=InventoryBatch.SourceType.choices, default=InventoryBatch.SourceType.MANUAL)
    source_note = serializers.CharField(required=False, allow_blank=True, max_length=500)
    quality_status = serializers.ChoiceField(choices=InventoryBatch.QualityStatus.choices, default=InventoryBatch.QualityStatus.WAITING)
    inspector_id = serializers.IntegerField(required=False, allow_null=True)
    inspected_on = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    container_code = serializers.CharField(required=False, allow_blank=True, max_length=80)
    container_type = serializers.ChoiceField(choices=InventoryContainer.ContainerType.choices)
    location_id = serializers.IntegerField()
    bag_count = serializers.IntegerField(required=False, min_value=1, default=1)
    pieces_per_bag = serializers.IntegerField(required=False, min_value=1, allow_null=True)
    quantity = serializers.IntegerField(min_value=1)

    def validate_product_id(self, value):
        if value is not None and not InventoryProduct.objects.filter(pk=value, is_active=True).exists():
            raise serializers.ValidationError("选择的已有产品不存在或已停用，请重新选择。")
        return value

    def validate_location_id(self, value):
        if not InventoryLocation.objects.filter(pk=value, is_active=True).exists():
            raise serializers.ValidationError("目标库位不存在或已停用，请重新选择。")
        return value

    def validate(self, attrs):
        if attrs.get("source_type") == InventoryBatch.SourceType.CUSTOMER_RETURN:
            raise serializers.ValidationError({"source_type": "请从正式退回记录办理批次入库。"})
        if not attrs.get("product_id") and not attrs.get("product"):
            raise serializers.ValidationError({"product": "请选择已有产品或填写临时产品资料。"})
        if attrs.get("quality_status") == InventoryBatch.QualityStatus.PASSED and not attrs.get("inspector_id"):
            raise serializers.ValidationError({"inspector_id": "已检合格库存必须记录品检员。"})
        if attrs.get("inspector_id") and not QualityEmployee.objects.filter(pk=attrs["inspector_id"], is_active=True).exists():
            raise serializers.ValidationError({"inspector_id": "品检员不存在或已停用。"})
        return attrs

    def create(self, validated_data):
        return create_inventory_receipt(validated_data, created_by=self.context["request"].user)


class InventoryQualityUpdateSerializer(serializers.Serializer):
    quality_status = serializers.ChoiceField(choices=InventoryBatch.QualityStatus.choices)
    inspector_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    inspected_on = serializers.DateField(required=False, allow_null=True)

    def validate_inspector_id(self, value):
        if value is not None and not QualityEmployee.objects.filter(pk=value, is_active=True).exists():
            raise serializers.ValidationError("品检员不存在或已停用。")
        return value

    def validate(self, attrs):
        if attrs["quality_status"] == InventoryBatch.QualityStatus.PASSED and not attrs.get("inspector_id"):
            raise serializers.ValidationError({"inspector_id": "已检合格必须选择品检员。"})
        return attrs


class InventoryReturnReceiptSerializer(serializers.Serializer):
    case_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=150,
    )
    customer_only = serializers.CharField(max_length=150)
    received_on = serializers.DateField()
    token = serializers.RegexField(r"^[0-9a-f]{64}$", required=False)

    def validate_received_on(self, value):
        from django.utils import timezone
        if value > timezone.localdate():
            raise serializers.ValidationError("入库日期不能在未来。")
        return value


class InventoryMoveSerializer(serializers.Serializer):
    location_id = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500)


class InventoryProductCorrectionSerializer(serializers.Serializer):
    replacement_product_id = serializers.IntegerField(required=False, allow_null=True)
    product_code = serializers.CharField(required=False, allow_blank=True, max_length=120)
    product_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    specification = serializers.CharField(required=False, allow_blank=True, max_length=200)
    material = serializers.CharField(required=False, allow_blank=True, max_length=100)
    unit_weight_g = serializers.DecimalField(
        max_digits=14, decimal_places=5, required=False, allow_null=True,
        min_value=Decimal("0.00001"),
    )
    reason = serializers.CharField(required=False, allow_blank=True, max_length=300)

    def validate(self, attrs):
        editable_fields = {"product_code", "product_name", "specification", "material", "unit_weight_g"}
        if not attrs.get("replacement_product_id") and not editable_fields.intersection(attrs):
            raise serializers.ValidationError("请选择正确的已有产品，或填写需要更正的产品资料。")
        return attrs


class InventoryContainerSerializer(serializers.ModelSerializer):
    batch = InventoryBatchSerializer(read_only=True)
    location_code = serializers.CharField(source="location.code", read_only=True)

    class Meta:
        model = InventoryContainer
        fields = [
            "id", "container_code", "batch", "container_type", "location", "location_code",
            "bag_count", "pieces_per_bag", "quantity", "status", "notes", "created_at", "updated_at",
        ]


class InventoryTransactionSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = InventoryTransaction
        fields = [
            "id", "transaction_type", "batch", "container", "quantity", "from_location",
            "to_location", "outbound", "reason", "created_by_name", "created_at",
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() or obj.created_by.get_username()


class InventoryTopUpIdentitySerializer(serializers.Serializer):
    id = serializers.IntegerField(min_value=1)
    product_code = serializers.CharField(allow_blank=True, max_length=120, trim_whitespace=False)
    product_name = serializers.CharField(allow_blank=True, max_length=200, trim_whitespace=False)
    specification = serializers.CharField(allow_blank=True, max_length=200, trim_whitespace=False)
    material = serializers.CharField(allow_blank=True, max_length=100, trim_whitespace=False)


class InventoryTopUpInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    expected_updated_at = serializers.DateTimeField()
    expected_quantity = serializers.IntegerField(min_value=1)
    expected_location_id = serializers.IntegerField(min_value=1)
    product_identity = InventoryTopUpIdentitySerializer()
    quality_status = serializers.ChoiceField(choices=InventoryBatch.QualityStatus.choices)
    quantity = serializers.IntegerField(min_value=1, max_value=2147483647)
    received_on = serializers.DateField()
    inspector_id = serializers.IntegerField(required=False, allow_null=True, min_value=1, default=None)
    inspected_on = serializers.DateField(required=False, allow_null=True, default=None)
    bag_count = serializers.IntegerField(required=False, min_value=1, max_value=2147483647)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=400, default="")

    def validate(self, attrs):
        if attrs["quality_status"] == InventoryBatch.QualityStatus.PASSED and not attrs.get("inspector_id"):
            raise serializers.ValidationError({"inspector_id": "本次已检合格追加必须登记本次品检员，不自动沿用原品检员。"})
        return attrs


class InventoryTopUpReadSerializer(serializers.ModelSerializer):
    quantity = serializers.IntegerField(source="transaction.quantity", read_only=True)
    notes = serializers.CharField(source="transaction.reason", read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = InventoryTopUp
        fields = ["id", "transaction_id", "received_on", "quality_status", "inspector_id", "inspector_name", "inspected_on",
                  "product_snapshot", "quantity", "quantity_before", "quantity_after", "bag_count_before", "bag_count_after",
                  "notes", "created_by_name", "created_at"]
        read_only_fields = fields

    def get_created_by_name(self, obj) -> str:
        user = obj.transaction.created_by
        return user.get_full_name() or user.get_username()


class InventoryTopUpResponseSerializer(InventoryContainerSerializer):
    top_up_receipt = InventoryTopUpReadSerializer(read_only=True)
    replayed = serializers.BooleanField(read_only=True)

    class Meta(InventoryContainerSerializer.Meta):
        fields = InventoryContainerSerializer.Meta.fields + ["top_up_receipt", "replayed"]


class InventoryOutboundLineInputSerializer(serializers.Serializer):
    container_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1)

    def validate_container_id(self, value):
        if not InventoryContainer.objects.filter(pk=value).exists():
            raise serializers.ValidationError("库存容器不存在，请刷新后重新选择。")
        return value


class InventoryOutboundSerializer(serializers.Serializer):
    outbound_no = serializers.CharField(required=False, allow_blank=True, max_length=80)
    order_id = serializers.IntegerField(required=False, allow_null=True)
    shipment_ref = serializers.CharField(required=False, allow_blank=True, max_length=100)
    note = serializers.CharField(required=False, allow_blank=True)
    lines = InventoryOutboundLineInputSerializer(many=True, allow_empty=False)

    def validate_outbound_no(self, value):
        if value and InventoryOutbound.objects.filter(outbound_no=value).exists():
            raise serializers.ValidationError("该出库单号已存在，请查看原出库记录，勿重复提交。")
        return value

    def validate_order_id(self, value):
        if value is not None and not QualityOrder.objects.filter(pk=value).exists():
            raise serializers.ValidationError("关联订单不存在，请刷新后重新选择。")
        return value

    def validate_lines(self, rows):
        ids = [row["container_id"] for row in rows]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("同一容器只能选择一次，请在同一行填写合计出库数量。")
        return rows

    def create(self, validated_data):
        return create_inventory_outbound(validated_data, created_by=self.context["request"].user)


class InventoryOutboundReadSerializer(serializers.ModelSerializer):
    lines = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = InventoryOutbound
        fields = [
            "id", "outbound_no", "order", "shipment_ref", "status", "note", "lines",
            "created_by_name", "created_at",
        ]

    def get_lines(self, obj):
        return [
            {
                "container_id": item.container_id,
                "container_code": item.container.container_code,
                "product_name": item.container.batch.product.product_name,
                "specification": item.container.batch.product.specification,
                "quantity": item.quantity,
            }
            for item in obj.lines.select_related("container__batch__product")
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() or obj.created_by.get_username()


class MaterialRemainderSerializer(serializers.ModelSerializer):
    remaining_weight_kg = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = MaterialRemainder
        fields = [
            "id", "material", "weight_kg", "remaining_weight_kg", "stored_on", "fridge_code",
            "note", "created_by_name", "created_at", "updated_at",
        ]
        read_only_fields = ["remaining_weight_kg", "created_by_name"]

    def get_remaining_weight_kg(self, obj):
        from django.db.models import Sum

        used = obj.uses.aggregate(total=Sum("weight_kg"))["total"] or Decimal("0")
        return max(Decimal(obj.weight_kg) - used, Decimal("0")).quantize(Decimal("0.001"))

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() or obj.created_by.get_username()


class MaterialRemainderUseSerializer(serializers.ModelSerializer):
    class Meta:
        model = MaterialRemainderUse
        fields = ["id", "remainder", "weight_kg", "note", "created_at"]
