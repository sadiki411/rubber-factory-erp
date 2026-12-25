import uuid
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from molds.models import TimeStampedModel


def business_import_path(instance, filename):
    extension = Path(filename).suffix.lower() or ".xlsx"
    return f"business-imports/{instance.id}/{uuid.uuid4().hex}{extension}"


def product_specification_image_path(instance, filename):
    extension = Path(filename).suffix.lower() or ".bin"
    identity = instance.pk or uuid.uuid4().hex
    return f"product-specifications/{identity}/{uuid.uuid4().hex}{extension}"


class BusinessImportBatch(models.Model):
    class SourceType(models.TextChoices):
        UNKNOWN = "UNKNOWN", "无法识别"
        PRODUCT_SPECIFICATIONS = "PRODUCT_SPECIFICATIONS", "产品规格数据"
        INTERNAL_ORDERS = "INTERNAL_ORDERS", "内部季度订单"
        FACTORY_WORK_CONTACT = "FACTORY_WORK_CONTACT", "生产工作联络单"
        MATERIAL_ISSUE = "MATERIAL_ISSUE", "混料发料清单"
        PURCHASE_ORDER_IMAGES = "PURCHASE_ORDER_IMAGES", "艾斯霖采购单图片"

    class Status(models.TextChoices):
        PREVIEWED = "PREVIEWED", "已预检"
        COMMITTING = "COMMITTING", "导入中"
        COMMITTED = "COMMITTED", "已导入"
        FAILED = "FAILED", "失败"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source_type = models.CharField(max_length=40, choices=SourceType.choices)
    parser = models.CharField(max_length=100)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PREVIEWED, db_index=True
    )
    original_name = models.CharField(max_length=255)
    original_file = models.FileField(upload_to=business_import_path)
    sha256 = models.CharField(max_length=64, db_index=True)
    payload = models.JSONField(default=dict)
    errors = models.JSONField(default=list)
    warnings = models.JSONField(default=list)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="business_import_batches",
        on_delete=models.PROTECT,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    committed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["sha256", "source_type"], name="business_import_sha_type_idx"
            )
        ]

    def __str__(self):
        return f"{self.original_name} - {self.get_status_display()}"


class ProductSpecification(TimeStampedModel):
    class InspectionMode(models.TextChoices):
        UNSET = "UNSET", "待定"
        MANUAL = "MANUAL", "人工检"
        MACHINE = "MACHINE", "品检机"

    default_inspection_mode = models.CharField(
        "默认品检方式", max_length=10, choices=InspectionMode.choices,
        default=InspectionMode.UNSET, db_default=InspectionMode.UNSET,
    )
    pieces_per_pack = models.PositiveIntegerField(
        "每包固定件数", null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(2_147_483_647)],
        help_text="仅供后道派工按包换算个人产出，不影响出货与库存。",
    )
    product_name = models.CharField("产品名称", max_length=200, blank=True, default="")
    customer_product_no = models.CharField(
        "客户产品号", max_length=100, blank=True, default="", db_index=True
    )
    specification = models.CharField("规格", max_length=200, blank=True, default="")
    material = models.CharField("材质", max_length=100, blank=True, default="")
    material_length = models.CharField("料长", max_length=100, blank=True, default="")
    cut_weight = models.CharField("切料重", max_length=100, blank=True, default="")
    actual_material_length = models.CharField(
        "实际切料长",
        max_length=100,
        blank=True,
        default="",
        help_text="仅允许在ERP页面手工维护，业务文件导入不得覆盖。",
    )
    actual_cut_weight = models.CharField(
        "实际切料重",
        max_length=100,
        blank=True,
        default="",
        help_text="仅允许在ERP页面手工维护，业务文件导入不得覆盖。",
    )
    # These four fields describe the pre-forming material layout only.  They
    # are deliberately separate from finished-product weight and inventory:
    # one mold may use one large strip, or a large strip plus a small refill
    # strip.  The values are maintained manually and are never overwritten by
    # order imports.
    large_strip_weight_g = models.DecimalField(
        "大条条重(g)",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="成型前排料记录，不代表成品重量。",
    )
    large_strip_count = models.PositiveIntegerField(
        "大条数量",
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    small_strip_weight_g = models.DecimalField(
        "小条条重(g)",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="成型前补料记录，不代表成品重量。",
    )
    small_strip_count = models.PositiveIntegerField(
        "小条数量",
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    main_image = models.ImageField(
        "产品照片",
        upload_to=product_specification_image_path,
        blank=True,
        help_text="产品规格资料的可选外观照片。",
    )
    strip_count = models.CharField("条数", max_length=100, blank=True, default="")
    primary_curing = models.CharField(
        "一次加硫条件", max_length=300, blank=True, default=""
    )
    secondary_curing = models.CharField(
        "二次加硫条件", max_length=300, blank=True, default=""
    )
    total_cavities = models.CharField("总孔数", max_length=100, blank=True, default="")
    effective_cavities = models.CharField(
        "有效孔数", max_length=100, blank=True, default=""
    )
    mold_in_stock = models.CharField(
        "模具在库", max_length=100, blank=True, default=""
    )
    mold_model = models.ForeignKey(
        "molds.MoldModel",
        verbose_name="模具型号",
        related_name="product_specifications",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    mold_no = models.CharField("模具号", max_length=100, blank=True, default="")
    mold_size = models.CharField("模具尺寸", max_length=100, blank=True, default="")
    standard_hours = models.CharField(
        "标准工时", max_length=100, blank=True, default=""
    )
    notes = models.TextField("备注", blank=True, default="")
    normalized_key = models.CharField(max_length=500, blank=True, default="", db_index=True)
    is_active = models.BooleanField("启用", default=True, db_index=True)
    source_batch = models.ForeignKey(
        BusinessImportBatch,
        related_name="product_specifications",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    source_sheet = models.CharField(max_length=100, blank=True, default="")
    source_row = models.PositiveIntegerField(null=True, blank=True)
    source_key = models.CharField(max_length=255, blank=True, default="", db_index=True)
    raw_data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["specification", "material", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_key"],
                condition=~Q(source_key=""),
                name="uniq_product_spec_source_key",
            )
        ]

    def clean(self):
        for field_name in (
            "product_name",
            "customer_product_no",
            "specification",
            "material",
            "material_length",
            "cut_weight",
            "actual_material_length",
            "actual_cut_weight",
            "strip_count",
            "primary_curing",
            "secondary_curing",
            "total_cavities",
            "effective_cavities",
            "mold_in_stock",
            "mold_no",
            "mold_size",
            "standard_hours",
            "notes",
            "source_sheet",
            "source_key",
        ):
            setattr(self, field_name, str(getattr(self, field_name, "") or "").strip())
        if not any((self.product_name, self.customer_product_no, self.specification)):
            raise ValidationError("产品名称、客户产品号和规格至少填写一项。")
        self.normalized_key = normalize_product_key(
            self.product_name,
            self.customer_product_no,
            self.specification,
            self.material,
            self.mold_model.code if self.mold_model_id else self.mold_no,
        )

        errors = {}
        for weight_field, count_field, label in (
            ("large_strip_weight_g", "large_strip_count", "大条"),
            ("small_strip_weight_g", "small_strip_count", "小条"),
        ):
            weight = getattr(self, weight_field)
            count = getattr(self, count_field)
            if (weight is None) != (count is None):
                errors[count_field if weight is not None else weight_field] = (
                    f"{label}重量和{label}数量必须同时填写或同时留空。"
                )
            if weight is not None and weight < 0:
                errors[weight_field] = f"{label}重量不能小于0。"
            if count is not None and count < 1:
                errors[count_field] = f"{label}数量必须大于0。"
        if self.small_strip_weight_g is not None and self.large_strip_weight_g is None:
            errors["small_strip_weight_g"] = "填写小条前必须先填写大条。"
        if self.small_strip_count is not None and self.large_strip_count is None:
            errors["small_strip_count"] = "填写小条前必须先填写大条数量。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("产品规格资料不能物理删除，请改为停用。")

    def __str__(self):
        return self.customer_product_no or self.specification or self.product_name

    @property
    def forming_material_weight_g(self):
        """Total pre-forming material weight for one mold, when complete."""

        total = Decimal("0")
        if self.large_strip_weight_g is not None and self.large_strip_count is not None:
            total += self.large_strip_weight_g * self.large_strip_count
        if self.small_strip_weight_g is not None and self.small_strip_count is not None:
            total += self.small_strip_weight_g * self.small_strip_count
        return total if total else None


def normalize_product_key(*values):
    return "|".join(" ".join(str(value or "").split()).casefold() for value in values)


class ProductMachineTemperature(TimeStampedModel):
    product = models.ForeignKey(ProductSpecification, on_delete=models.CASCADE, related_name="machine_temperatures")
    station = models.ForeignKey("production.ProductionStation", on_delete=models.PROTECT)
    temperature_c = models.DecimalField("建议设定模温（℃）", max_digits=6, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("product", "station"), name="one_temperature_per_product_station")]


class ProductInspectionCriterion(TimeStampedModel):
    product_specification = models.ForeignKey(
        ProductSpecification,
        related_name="inspection_criteria",
        on_delete=models.PROTECT,
    )
    order = models.ForeignKey(
        "quality.QualityOrder",
        related_name="inspection_criteria",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    item_no = models.CharField("项次", max_length=100, blank=True, default="")
    project_no = models.CharField("项目号", max_length=150, blank=True, default="")
    customer = models.CharField("客户", max_length=150, blank=True, default="")
    category = models.CharField("类别", max_length=100, blank=True, default="")
    version = models.CharField("版本", max_length=100, blank=True, default="")
    inspection_item = models.CharField("检验项目", max_length=200)
    lower_limit = models.CharField("下限", max_length=100, blank=True, default="")
    upper_limit = models.CharField("上限", max_length=100, blank=True, default="")
    unit = models.CharField("单位", max_length=100, blank=True, default="")
    source_batch = models.ForeignKey(
        BusinessImportBatch,
        related_name="inspection_criteria",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    source_sheet = models.CharField(max_length=100, blank=True, default="")
    source_row = models.PositiveIntegerField(null=True, blank=True)
    source_key = models.CharField(max_length=255, blank=True, default="", db_index=True)
    raw_data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["product_specification_id", "category", "inspection_item", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_key"],
                condition=~Q(source_key=""),
                name="uniq_inspection_criterion_source_key",
            )
        ]

    def clean(self):
        for field_name in (
            "item_no",
            "project_no",
            "customer",
            "category",
            "version",
            "inspection_item",
            "lower_limit",
            "upper_limit",
            "unit",
            "source_sheet",
            "source_key",
        ):
            setattr(self, field_name, str(getattr(self, field_name, "") or "").strip())
        if not self.inspection_item:
            raise ValidationError({"inspection_item": "检验项目不能为空。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class OrderInspectionSource(models.Model):
    """Order-scoped customer requirements, separate from the manufacturing route."""
    order = models.OneToOneField("quality.QualityOrder", on_delete=models.PROTECT, related_name="inspection_source")
    document = models.ForeignKey(BusinessImportBatch, on_delete=models.PROTECT, null=True)
    snapshot = models.JSONField(default=dict)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now=True)


class CustomerInspectionReview(models.Model):
    product = models.ForeignKey(ProductSpecification, on_delete=models.PROTECT)
    order = models.ForeignKey("quality.QualityOrder", on_delete=models.PROTECT)
    customer_code = models.CharField(max_length=150)
    project_no = models.CharField(max_length=150)
    digest = models.CharField(max_length=64)
    snapshot = models.JSONField(default=dict)
    is_current = models.BooleanField(default=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "digest"], name="customer_inspection_review_digest"),
            models.UniqueConstraint(fields=["product", "customer_code", "project_no"], condition=Q(is_current=True),
                                    name="customer_inspection_review_current"),
        ]


class MaterialReceipt(TimeStampedModel):
    order = models.ForeignKey(
        "quality.QualityOrder",
        related_name="material_receipts",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    order_no = models.CharField("订单号", max_length=100, db_index=True)
    item_no = models.CharField("项次", max_length=100, blank=True, default="")
    finished_product_name = models.CharField(
        "成品品名", max_length=300, blank=True, default=""
    )
    specification = models.CharField("规格", max_length=200, blank=True, default="")
    material = models.CharField("材质", max_length=100, blank=True, default="")
    batch_no = models.CharField("批号", max_length=150, blank=True, default="", db_index=True)
    sheet_size = models.CharField("出片尺寸", max_length=100, blank=True, default="")
    weight_kg = models.DecimalField(
        "重量(kg)",
        max_digits=14,
        decimal_places=3,
        validators=[MinValueValidator(0)],
    )
    issued_on = models.DateField("发料日期", null=True, blank=True, db_index=True)
    manufactured_on = models.DateField("制造日期", null=True, blank=True, db_index=True)
    source_batch = models.ForeignKey(
        BusinessImportBatch,
        related_name="material_receipts",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    last_source_batch = models.ForeignKey(
        BusinessImportBatch,
        related_name="latest_material_receipts",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    source_sheet = models.CharField(max_length=100, blank=True, default="")
    source_row = models.PositiveIntegerField(null=True, blank=True)
    source_key = models.CharField(max_length=255, blank=True, default="", db_index=True)
    source_system = models.CharField(max_length=100, blank=True, default="", db_index=True)
    external_key = models.CharField(max_length=500, blank=True, default="", db_index=True)
    source_document_at = models.DateTimeField(null=True, blank=True)
    last_imported_at = models.DateTimeField(null=True, blank=True)
    raw_data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-issued_on", "-manufactured_on", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(weight_kg__gte=0), name="material_receipt_weight_nonnegative"
            ),
            models.UniqueConstraint(
                fields=["source_key"],
                condition=~Q(source_key=""),
                name="uniq_material_receipt_source_key",
            ),
            models.UniqueConstraint(
                fields=["external_key"],
                condition=~Q(external_key=""),
                name="uniq_material_receipt_external_key",
            ),
        ]

    def clean(self):
        for field_name in (
            "order_no",
            "item_no",
            "finished_product_name",
            "specification",
            "material",
            "batch_no",
            "sheet_size",
            "source_sheet",
            "source_key",
            "source_system",
            "external_key",
        ):
            setattr(self, field_name, str(getattr(self, field_name, "") or "").strip())
        if not self.order_no:
            raise ValidationError({"order_no": "订单号不能为空。"})
        if self.weight_kg is None or self.weight_kg < 0:
            raise ValidationError({"weight_kg": "重量不能小于0。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class BusinessRecordRevision(models.Model):
    class RecordType(models.TextChoices):
        PRODUCT_SPECIFICATION = "PRODUCT_SPECIFICATION", "产品规格"
        ORDER = "ORDER", "订单"
        MATERIAL_RECEIPT = "MATERIAL_RECEIPT", "胶料收料"
        INSPECTION_CRITERION = "INSPECTION_CRITERION", "检验标准"

    class Action(models.TextChoices):
        CREATE = "CREATE", "新建"
        IMPORT = "IMPORT", "导入"
        UPDATE = "UPDATE", "修改"
        DEACTIVATE = "DEACTIVATE", "停用"

    record_type = models.CharField(max_length=40, choices=RecordType.choices, db_index=True)
    record_id = models.PositiveBigIntegerField(db_index=True)
    action = models.CharField(max_length=20, choices=Action.choices)
    snapshot = models.JSONField(default=dict)
    changes = models.JSONField(default=dict)
    source_batch = models.ForeignKey(
        BusinessImportBatch,
        related_name="record_revisions",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="business_record_revisions",
        on_delete=models.PROTECT,
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["record_type", "record_id", "created_at"],
                name="business_revision_record_idx",
            )
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("业务数据审计记录不可修改。")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("业务数据审计记录不可删除。")


class OrderStatusChange(models.Model):
    """Immutable explanation for every deliberate order-status transition."""

    class Source(models.TextChoices):
        MANUAL = "MANUAL", "人工调整"
        SHIPMENT = "SHIPMENT", "出货联动"
        CUSTOMER_RETURN = "CUSTOMER_RETURN", "退货联动"
        IMPORT = "IMPORT", "导入"
        SYSTEM = "SYSTEM", "系统联动"

    order = models.ForeignKey(
        "quality.QualityOrder",
        related_name="status_changes",
        on_delete=models.PROTECT,
    )
    from_status = models.CharField(max_length=20, blank=True, default="")
    to_status = models.CharField(max_length=20)
    source = models.CharField(
        max_length=30, choices=Source.choices, default=Source.MANUAL, db_index=True
    )
    reason = models.TextField()
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="order_status_changes",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["order", "created_at"], name="order_status_change_idx"
            )
        ]

    def clean(self):
        self.from_status = str(self.from_status or "").strip().upper()
        self.to_status = str(self.to_status or "").strip().upper()
        self.reason = str(self.reason or "").strip()
        if not self.to_status:
            raise ValidationError({"to_status": "新状态不能为空。"})
        if not self.reason:
            raise ValidationError({"reason": "状态变更原因不能为空。"})

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("订单状态变更记录不可修改。")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("订单状态变更记录不可删除。")


class OrderYieldRemainder(TimeStampedModel):
    """A manual remainder for one explicit order/production group, not stock."""

    group_key = models.CharField(max_length=64, unique=True)
    source_order_ids = models.JSONField(default=list)
    source_run_ids = models.JSONField(default=list)
    production_quantity_snapshot = models.PositiveBigIntegerField()
    shipped_quantity_snapshot = models.PositiveBigIntegerField()
    remaining_quantity = models.PositiveIntegerField(default=0)
    notes = models.CharField(max_length=500, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="order_yield_remainders",
    )


class SettlementImport(models.Model):
    """Private provenance. Public import history must never expose these uploads."""

    imported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    imported_at = models.DateTimeField(auto_now_add=True)
    scope_sha256 = models.CharField(max_length=64, blank=True)
    statement_sha256 = models.JSONField()


class SettlementPrice(models.Model):
    """Append-only monthly, pre-tax CNY per piece. No financial postings."""

    class Supply(models.TextChoices):
        UNKNOWN = "UNKNOWN", "待核"
        NORMAL = "NORMAL", "正常"
        SUPPLEMENT = "SUPPLEMENT", "补料"

    batch = models.ForeignKey(SettlementImport, on_delete=models.PROTECT)
    product = models.ForeignKey(ProductSpecification, on_delete=models.PROTECT, related_name="+")
    customer = models.CharField(max_length=100)
    month = models.CharField(max_length=7)
    code = models.CharField(max_length=8)
    project = models.CharField(max_length=200)
    spec = models.CharField(max_length=200)
    material = models.CharField(max_length=100)
    supply_type = models.CharField(max_length=12, choices=Supply.choices, default=Supply.UNKNOWN)
    price = models.DecimalField(max_digits=14, decimal_places=6)
    quantity = models.PositiveBigIntegerField("客户入库列账件数")
    source_rows = models.JSONField()
    order_ids = models.JSONField("产品身份核对依据")
    evidence = models.CharField(max_length=32)

    class Meta:
        ordering = ["-month", "code", "supply_type"]
        constraints = [
            models.UniqueConstraint(
                fields=("customer", "code", "month", "supply_type"),
                name="unique_settlement_month_price",
            ),
            models.CheckConstraint(
                condition=Q(price__gt=0, quantity__gt=0, supply_type__in=["UNKNOWN", "NORMAL", "SUPPLEMENT"]),
                name="valid_settlement_price",
            ),
        ]
