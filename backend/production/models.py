import uuid
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from molds.models import Machine, MoldAsset, TimeStampedModel


ZERO = Decimal("0")
TWO_PLACES = Decimal("0.01")


def _decimal(value):
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


def _quantize(value, places=TWO_PLACES):
    return _decimal(value).quantize(places, rounding=ROUND_HALF_UP)


def _local_date(value):
    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return timezone.localtime(value).date()


def normalize_operator(value):
    """Normalize operator names so monthly performance groups are stable."""

    return " ".join(str(value or "").split())


PRODUCTION_STATION_LAYOUT = (
    ("A", 1, "1", "A01"),
    ("A", 2, "2", "A02"),
    ("B", 1, "3", "B01"),
    ("B", 2, "4", "B02"),
    ("C", 1, "5", "C01"),
    ("C", 2, "6", "C02"),
)
PRODUCTION_STATION_CODES = tuple(item[2] for item in PRODUCTION_STATION_LAYOUT)
LEGACY_PRODUCTION_STATION_ALIASES = {
    legacy_code: code for _, _, code, legacy_code in PRODUCTION_STATION_LAYOUT
}
LEGACY_PRODUCTION_STATION_ALIASES.update(
    {legacy_code.replace("0", "", 1): code for _, _, code, legacy_code in PRODUCTION_STATION_LAYOUT}
)


def canonical_production_station_code(group, position_no):
    """Return the reserved code for one of the six built-in stations."""

    normalized_group = str(group or "").strip().upper()
    normalized_position = int(position_no or 0)
    for layout_group, layout_position, code, _ in PRODUCTION_STATION_LAYOUT:
        if (normalized_group, normalized_position) == (layout_group, layout_position):
            return code
    raise ValueError("该分组和组内编号不属于默认六台机台。")


def normalize_production_station_code(value):
    """Normalize station codes while retaining arbitrary custom identifiers."""

    text = str(value or "").strip().upper().replace(" ", "")
    if text in LEGACY_PRODUCTION_STATION_ALIASES:
        return LEGACY_PRODUCTION_STATION_ALIASES[text]
    if text.isdigit() and 1 <= int(text) <= 6:
        return str(int(text))
    return text


class ProductionStation(TimeStampedModel):
    class Group(models.TextChoices):
        A = "A", "一组"
        B = "B", "二组"
        C = "C", "三组"

    code = models.CharField("机台编号", max_length=50, unique=True)
    group = models.CharField("机台组", max_length=20)
    position_no = models.PositiveIntegerField("组内编号")
    machine = models.OneToOneField(
        Machine,
        verbose_name="关联机台",
        related_name="production_station",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        ordering = ["group", "position_no"]
        constraints = [
            models.UniqueConstraint(
                fields=["group", "position_no"], name="uniq_production_group_position"
            ),
            models.CheckConstraint(
                condition=Q(position_no__gte=1),
                name="production_station_position_valid",
            ),
        ]

    def clean(self):
        self.group = str(self.group or "").strip().upper()
        self.code = str(self.code or "").strip().upper()
        if not self.group:
            raise ValidationError({"group": "机台组不能为空。"})
        if not self.code:
            raise ValidationError({"code": "机台编号不能为空。"})
        position_no = int(self.position_no or 0)
        if position_no < 1:
            raise ValidationError({"position_no": "组内编号必须大于0。"})

    def save(self, *args, **kwargs):
        self.group = str(self.group or "").strip().upper()
        self.code = str(self.code or "").strip().upper()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.code


class ProductionEmployee(TimeStampedModel):
    """Legacy production-local directory retained for migration compatibility.

    New production records use the shared ``quality.QualityEmployee`` master
    through ``ProductionDailyLog.employee``.  This table deliberately remains
    in place so old foreign keys and rollback migrations stay readable.
    """

    name = models.CharField("姓名", max_length=100)
    is_active = models.BooleanField("在职/启用", default=True)
    notes = models.TextField("备注", blank=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="uniq_production_employee_name_ci")
        ]

    def clean(self):
        self.name = normalize_operator(self.name)
        if not self.name:
            raise ValidationError({"name": "员工姓名不能为空。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class ProductionEmployeeIdentityMatch(TimeStampedModel):
    """A historical production name that could not be merged without guessing."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "待确认"
        RESOLVED = "RESOLVED", "已确认"

    source_employee_id = models.PositiveIntegerField(
        "原生产员工ID", null=True, blank=True
    )
    source_name = models.CharField("原生产姓名", max_length=100)
    temporary_employee = models.ForeignKey(
        "quality.QualityEmployee",
        verbose_name="迁移后临时员工档案",
        related_name="production_identity_matches",
        on_delete=models.PROTECT,
    )
    candidates = models.ManyToManyField(
        "quality.QualityEmployee",
        verbose_name="可能匹配的员工",
        related_name="production_identity_candidates",
        blank=True,
    )
    status = models.CharField(
        "状态", max_length=20, choices=Status.choices, default=Status.PENDING
    )
    resolved_employee = models.ForeignKey(
        "quality.QualityEmployee",
        verbose_name="确认后的员工",
        related_name="resolved_production_identities",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    resolved_at = models.DateTimeField("确认时间", null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="确认人",
        related_name="resolved_production_employee_identities",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["status", "source_name", "id"]

    def __str__(self):
        return f"{self.source_name} - {self.get_status_display()}"


PRODUCTION_FINANCIAL_INPUT_FIELDS = frozenset({
    "unit_price",
    "material_unit_price",
    "actual_good_quantity",
    "actual_defective_quantity",
    "total_material_kg",
    "labor_cost",
    "energy_cost",
    "other_cost",
    "settlement_notes",
})
PRODUCTION_FINANCIAL_FIELDS = PRODUCTION_FINANCIAL_INPUT_FIELDS | {
    "is_settled",
    "settled_at",
    "settled_by",
    "settled_by_id",
    "settled_by_name",
    "good_quantity",
    "defective_quantity",
    "material_kg",
    "revenue",
    "total_cost",
    "profit",
}


class ProductionRun(TimeStampedModel):
    class Status(models.TextChoices):
        PLANNED = "PLANNED", "待上机"
        RUNNING = "RUNNING", "生产中"
        PAUSED_ON_MACHINE = "PAUSED_ON_MACHINE", "暂停（模具保留在机台）"
        PAUSED_UNLOADED = "PAUSED_UNLOADED", "暂停（已下机）"
        COMPLETED = "COMPLETED", "已完成"
        CANCELLED = "CANCELLED", "已取消"

    class DefectEstimateMode(models.TextChoices):
        RATE = "RATE", "按比例"
        QUANTITY = "QUANTITY", "按件数"

    ACTIVE_STATUSES = (Status.PLANNED, Status.RUNNING, Status.PAUSED_ON_MACHINE)

    station = models.ForeignKey(
        ProductionStation,
        verbose_name="生产站位",
        related_name="runs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    order = models.ForeignKey(
        "quality.QualityOrder",
        verbose_name="关联订单明细",
        related_name="production_runs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    product_specification = models.ForeignKey(
        "orders.ProductSpecification",
        verbose_name="关联产品规格",
        related_name="production_runs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    order_no = models.CharField("订单号", max_length=100, db_index=True)
    specification = models.CharField("规格", max_length=200)
    material = models.CharField("材质", max_length=100, blank=True)
    mold = models.ForeignKey(
        MoldAsset,
        verbose_name="模具",
        related_name="production_runs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    order_quantity = models.PositiveIntegerField(
        "订单数量", validators=[MinValueValidator(1)]
    )
    cavities = models.PositiveSmallIntegerField(
        "模具孔数", default=6, validators=[MinValueValidator(1)]
    )
    estimated_defect_rate = models.DecimalField(
        "预估不良率(%)",
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    estimated_defect_mode = models.CharField(
        "预估不良方式",
        max_length=20,
        choices=DefectEstimateMode.choices,
        default=DefectEstimateMode.RATE,
    )
    estimated_defect_quantity = models.PositiveIntegerField(
        "预估不良件数", default=0
    )
    planned_mold_count = models.PositiveIntegerField(
        "计划生产模数", validators=[MinValueValidator(1)]
    )
    compound_size = models.CharField("胶料尺寸", max_length=100, blank=True)
    large_strip_weight_g = models.DecimalField(
        "大条条重(g)",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="成型前排料记录，不代表成品重量或库存重量。",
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
        help_text="成型前补料记录，不代表成品重量或库存重量。",
    )
    small_strip_count = models.PositiveIntegerField(
        "小条数量",
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    # Kept for backward compatibility with existing imports and historical
    # rows. New UI writes the explicit gram fields above.
    strip_weight_kg = models.DecimalField(
        "条重(kg)",
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
    )
    strips_per_batch = models.PositiveIntegerField(
        "每批条数", null=True, blank=True, validators=[MinValueValidator(1)]
    )
    curing_seconds = models.PositiveIntegerField("硫化时间(秒)", default=0)
    estimated_hours = models.DecimalField(
        "预计生产工时",
        max_digits=10,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    loaded_at = models.DateTimeField("上模时间", null=True, blank=True, db_index=True)
    expected_change_at = models.DateTimeField(
        "预计换模时间", null=True, blank=True, db_index=True
    )
    material_changed_at = models.DateTimeField(
        "换料时间", null=True, blank=True, db_index=True
    )
    unloaded_at = models.DateTimeField("下机时间", null=True, blank=True)
    status = models.CharField(
        "生产状态", max_length=20, choices=Status.choices, default=Status.PLANNED, db_index=True
    )
    operator = models.CharField("作业员", max_length=100, blank=True)
    unit_price = models.DecimalField(
        "产品单价",
        max_digits=14,
        decimal_places=4,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    material_unit_price = models.DecimalField(
        "材料单价(元/kg)",
        max_digits=14,
        decimal_places=4,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    actual_good_quantity = models.PositiveIntegerField("实际良品数量", default=0)
    actual_defective_quantity = models.PositiveIntegerField("实际不良数量", default=0)
    total_material_kg = models.DecimalField(
        "总材料用量(kg)",
        max_digits=14,
        decimal_places=3,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    labor_cost = models.DecimalField(
        "人工成本",
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    energy_cost = models.DecimalField(
        "能耗成本",
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    other_cost = models.DecimalField(
        "其他成本",
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    settlement_notes = models.TextField("结算备注", blank=True)
    settled_at = models.DateTimeField("结算时间", null=True, blank=True, db_index=True)
    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="结算人",
        related_name="settled_production_runs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    notes = models.TextField("备注", blank=True)
    continuation_of = models.ForeignKey(
        "self",
        verbose_name="接续的上一生产段",
        related_name="continuations",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    segment_no = models.PositiveIntegerField("生产段序号", default=1)
    counter_segment = models.PositiveIntegerField("计数器分段", default=1)
    paused_at = models.DateTimeField("暂停时间", null=True, blank=True)
    pause_note = models.TextField("暂停/恢复说明", blank=True)
    is_ledger_only = models.BooleanField(
        "仅手工账补录",
        default=False,
        db_index=True,
        help_text="不占用实时机台或模具；用于历史纸质账及缺少现场状态的补录。",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="创建人",
        related_name="production_runs",
        on_delete=models.PROTECT,
    )

    class Meta:
        ordering = ["-loaded_at", "-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        status="PLANNED",
                        loaded_at__isnull=True,
                        expected_change_at__isnull=True,
                        unloaded_at__isnull=True,
                    )
                    | Q(
                        status="RUNNING",
                        loaded_at__isnull=False,
                        unloaded_at__isnull=True,
                    )
                    | Q(
                        status="PAUSED_ON_MACHINE",
                        loaded_at__isnull=False,
                        unloaded_at__isnull=True,
                    )
                    | Q(
                        status="PAUSED_UNLOADED",
                        loaded_at__isnull=False,
                        unloaded_at__isnull=False,
                    )
                    | Q(
                        status="COMPLETED",
                        is_ledger_only=True,
                    )
                    | Q(
                        status="COMPLETED",
                        is_ledger_only=False,
                        loaded_at__isnull=False,
                        unloaded_at__isnull=False,
                    )
                    | Q(
                        status="CANCELLED",
                        loaded_at__isnull=True,
                        expected_change_at__isnull=True,
                        unloaded_at__isnull=True,
                    )
                    | Q(
                        status="CANCELLED",
                        loaded_at__isnull=False,
                        unloaded_at__isnull=False,
                    )
                ),
                name="prod_run_status_time_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(unloaded_at__isnull=True)
                    | Q(
                        loaded_at__isnull=False,
                        unloaded_at__gte=models.F("loaded_at"),
                    )
                ),
                name="prod_run_unload_order_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(expected_change_at__isnull=True)
                    | Q(
                        loaded_at__isnull=False,
                        expected_change_at__gte=models.F("loaded_at"),
                    )
                ),
                name="prod_run_expected_order_ck",
            ),
            models.UniqueConstraint(
                fields=["station", "order_no", "segment_no"],
                name="uniq_run_station_order",
            ),
            models.UniqueConstraint(
                fields=["station"],
                condition=Q(
                    status__in=["PLANNED", "RUNNING", "PAUSED_ON_MACHINE"],
                    station__isnull=False,
                    is_ledger_only=False,
                ),
                name="uniq_active_run_per_station",
            ),
            models.UniqueConstraint(
                fields=["mold"],
                condition=Q(
                    status__in=["PLANNED", "RUNNING", "PAUSED_ON_MACHINE"],
                    mold__isnull=False,
                    is_ledger_only=False,
                ),
                name="uniq_active_run_per_mold",
            ),
        ]

    def clean(self):
        errors = {}
        if not self.order_quantity or self.order_quantity < 1:
            errors["order_quantity"] = "订单数量必须大于0。"
        if not self.cavities or self.cavities < 1:
            errors["cavities"] = "模具孔数必须大于0。"
        if not self.planned_mold_count or self.planned_mold_count < 1:
            errors["planned_mold_count"] = "计划生产模数必须大于0。"
        if not ZERO <= _decimal(self.estimated_defect_rate) <= Decimal("100"):
            errors["estimated_defect_rate"] = "预估不良率必须在0至100之间。"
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
        if self.status == self.Status.PLANNED:
            if self.loaded_at:
                errors["loaded_at"] = "待上机订单不能填写上模时间。"
            if self.expected_change_at:
                errors["expected_change_at"] = "待上机订单不能填写预计换模时间。"
            if self.unloaded_at:
                errors["unloaded_at"] = "待上机订单不能填写下机时间。"
        elif self.status == self.Status.RUNNING:
            if not self.loaded_at:
                errors["loaded_at"] = "生产中订单必须填写上模时间。"
            if self.unloaded_at:
                errors["unloaded_at"] = "生产中订单不能填写下机时间。"
        elif self.status == self.Status.PAUSED_ON_MACHINE:
            if not self.loaded_at or self.unloaded_at:
                errors["status"] = "保留模具的暂停任务必须已经上机且不能填写下机时间。"
        elif self.status == self.Status.PAUSED_UNLOADED:
            if not self.loaded_at or not self.unloaded_at:
                errors["status"] = "已下机的暂停任务必须保留上模和下机时间。"
        elif self.status == self.Status.COMPLETED:
            if not self.is_ledger_only and not self.loaded_at:
                errors["loaded_at"] = "完成订单必须填写上模时间。"
            if not self.is_ledger_only and not self.unloaded_at:
                errors["unloaded_at"] = "完成订单必须填写下机时间。"
        elif self.status == self.Status.CANCELLED:
            if bool(self.loaded_at) != bool(self.unloaded_at):
                errors["unloaded_at"] = "已开机的取消订单必须同时保留上模和下机时间。"
            if not self.loaded_at and self.expected_change_at:
                errors["expected_change_at"] = "未开机的取消订单不能填写预计换模时间。"
        if self.settled_at:
            may_settle = self.status == self.Status.COMPLETED or (
                self.status == self.Status.CANCELLED and self.loaded_at is not None
            )
            if not may_settle:
                errors["settled_at"] = "只有已完成或已上模后取消的订单可以结算。"
            if not self.settled_by_id:
                errors["settled_by"] = "已结算订单必须保留结算人。"
            expected_quantity = self.produced_mold_count * int(self.cavities or 0) if self.pk else 0
            actual_quantity = self.actual_good_quantity + self.actual_defective_quantity
            if actual_quantity != expected_quantity:
                errors["actual_good_quantity"] = (
                    "实际良品与实际不良之和必须等于累计生产模数乘以模具孔数。"
                )
        elif self.settled_by_id:
            errors["settled_by"] = "未结算订单不能填写结算人。"
        if (
            self.pk
            and self.status == self.Status.PLANNED
            and not self.is_ledger_only
            and self.daily_logs.exists()
        ):
            errors["status"] = "待上机订单不能保留生产日报。"
        if (
            self.pk
            and self.status == self.Status.CANCELLED
            and not self.loaded_at
            and self.daily_logs.filter(is_cancelled=False).exists()
        ):
            errors["status"] = "未上模即取消的订单不能保留有效生产日报。"
        if self.loaded_at and self.unloaded_at and self.unloaded_at < self.loaded_at:
            errors["unloaded_at"] = "下机时间不能早于上模时间。"
        if self.loaded_at and self.expected_change_at and self.expected_change_at < self.loaded_at:
            errors["expected_change_at"] = "预计换模时间不能早于上模时间。"
        if self.material_changed_at:
            if not self.loaded_at:
                errors["material_changed_at"] = "未上模的生产记录不能填写换料时间。"
            elif self.material_changed_at < self.loaded_at:
                errors["material_changed_at"] = "换料时间不能早于上模时间。"
            elif self.unloaded_at and self.material_changed_at > self.unloaded_at:
                errors["material_changed_at"] = "换料时间不能晚于生产结束时间。"

        if self.status in (self.Status.RUNNING, self.Status.PAUSED_ON_MACHINE) and not self.mold_id:
            errors["mold"] = "生产中或保留在机台的任务必须关联具体模具。"
        if self.estimated_defect_mode == self.DefectEstimateMode.QUANTITY:
            if self.estimated_defect_quantity < 0:
                errors["estimated_defect_quantity"] = "预估不良件数不能小于0。"
        if self.status in self.ACTIVE_STATUSES and self.mold_id and not self.is_ledger_only:
            station_machine_id = (
                ProductionStation.objects.filter(pk=self.station_id)
                .values_list("machine_id", flat=True)
                .first()
                if self.station_id
                else None
            )
            mold_state = MoldAsset.objects.filter(pk=self.mold_id).values_list(
                "status", "current_machine_id", "is_active"
            ).first()
            mold_status, mold_machine_id, mold_is_active = mold_state or (
                None,
                None,
                False,
            )
            if not mold_is_active:
                errors["mold"] = "待上机或生产中的订单不能关联已删除的模具。"
            elif mold_status == MoldAsset.Status.OUTSOURCED:
                errors["mold"] = "待上机或生产中的订单不能关联客户收回的模具。"
            elif self.status in (self.Status.RUNNING, self.Status.PAUSED_ON_MACHINE):
                if station_machine_id is None:
                    errors["station"] = "该生产机台尚未关联模具台账机台，不能登记为生产中。"
                elif (
                    mold_status != MoldAsset.Status.ON_MACHINE
                    or mold_machine_id != station_machine_id
                ):
                    errors["mold"] = "生产中的模具必须已上到该生产机台关联的模具台账机台。"
            elif (
                mold_status == MoldAsset.Status.ON_MACHINE
                and station_machine_id is not None
                and mold_machine_id != station_machine_id
            ):
                errors["mold"] = "待上机订单中的模具不能占用其他机台。"

        has_production_interval = bool(
            self.loaded_at
            and (self.unloaded_at is None or self.unloaded_at > self.loaded_at)
        )
        if self.station_id and has_production_interval:
            overlaps = ProductionRun.objects.filter(
                station_id=self.station_id,
                loaded_at__isnull=False,
            )
            if self.pk:
                overlaps = overlaps.exclude(pk=self.pk)
            if self.unloaded_at and self.unloaded_at > self.loaded_at:
                overlaps = overlaps.filter(loaded_at__lt=self.unloaded_at)
            overlaps = overlaps.filter(
                Q(unloaded_at__isnull=True) | Q(unloaded_at__gt=self.loaded_at)
            )
            if overlaps.exists():
                errors["station"] = "该机台在所填生产时段内已有其他订单。"
        if errors:
            raise ValidationError(errors)

    def calculated_expected_change_at(self):
        if not self.loaded_at:
            return None
        return self.loaded_at + timedelta(
            seconds=float(_decimal(self.estimated_hours) * Decimal("3600"))
        )

    def save(self, *args, **kwargs):
        previous = None
        if self.pk:
            previous = ProductionRun.objects.filter(pk=self.pk).only(
                "loaded_at", "estimated_hours", "expected_change_at"
            ).first()
        expected_changed = bool(
            previous and self.expected_change_at != previous.expected_change_at
        )
        drivers_changed = bool(
            previous
            and (
                self.loaded_at != previous.loaded_at
                or self.estimated_hours != previous.estimated_hours
            )
        )
        preserve_override = bool(
            getattr(self, "_preserve_expected_change", False) or expected_changed
        )
        previous_expected = self.expected_change_at
        if not self.loaded_at:
            self.expected_change_at = None
        elif self.expected_change_at is None or (drivers_changed and not preserve_override):
            self.expected_change_at = self.calculated_expected_change_at()

        update_fields = kwargs.get("update_fields")
        if update_fields is not None and self.expected_change_at != previous_expected:
            kwargs["update_fields"] = set(update_fields) | {"expected_change_at"}
        self.full_clean()
        return super().save(*args, **kwargs)

    def _logs(self):
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get("daily_logs")
        if prefetched is not None:
            return [log for log in prefetched if not log.is_cancelled]
        return list(self.daily_logs.filter(is_cancelled=False))

    @property
    def produced_mold_count(self):
        return sum(log.produced_mold_count for log in self._logs())

    @property
    def good_quantity(self):
        return self.actual_good_quantity

    @property
    def defective_quantity(self):
        return self.actual_defective_quantity

    @property
    def material_kg(self):
        return _quantize(self.total_material_kg, Decimal("0.001"))

    @property
    def forming_material_weight_g(self):
        """Pre-forming material weight represented by the explicit strip rows."""

        total = Decimal("0")
        if self.large_strip_weight_g is not None and self.large_strip_count is not None:
            total += self.large_strip_weight_g * self.large_strip_count
        if self.small_strip_weight_g is not None and self.small_strip_count is not None:
            total += self.small_strip_weight_g * self.small_strip_count
        if total:
            return _quantize(total)
        # Old rows only had a single kg field; expose it as a converted
        # per-batch reference without treating it as finished-product weight.
        if self.strip_weight_kg is not None and self.strips_per_batch:
            return _quantize(self.strip_weight_kg * Decimal("1000") * self.strips_per_batch)
        return None

    @property
    def is_settled(self):
        return self.settled_at is not None

    @property
    def actual_hours(self):
        if not self.loaded_at:
            return ZERO
        end = self.unloaded_at or timezone.now()
        seconds = max((end - self.loaded_at).total_seconds(), 0)
        return _quantize(Decimal(str(seconds)) / Decimal("3600"))

    @property
    def progress_percent(self):
        if not self.planned_mold_count:
            return ZERO
        return _quantize(
            Decimal(self.produced_mold_count) / Decimal(self.planned_mold_count) * Decimal("100")
        )

    @property
    def remaining_mold_count(self):
        return max(self.planned_mold_count - self.produced_mold_count, 0)

    @property
    def target_reached(self):
        return self.produced_mold_count >= self.planned_mold_count

    @property
    def theoretical_quantity(self):
        return sum(
            log.produced_mold_count * (log.cavities_snapshot or self.cavities)
            for log in self._logs()
        )

    @property
    def recorded_defective_quantity(self):
        return sum(log.defective_quantity for log in self._logs())

    @property
    def qualified_production_quantity(self):
        return max(self.theoretical_quantity - self.recorded_defective_quantity, 0)

    @property
    def overproduction_quantity(self):
        return max(self.qualified_production_quantity - self.order_quantity, 0)

    @property
    def revenue(self):
        if not self.is_settled:
            return ZERO.quantize(TWO_PLACES)
        return _quantize(Decimal(self.actual_good_quantity) * _decimal(self.unit_price))

    @property
    def total_cost(self):
        if not self.is_settled:
            return ZERO.quantize(TWO_PLACES)
        direct_cost = self.labor_cost + self.energy_cost + self.other_cost
        material_cost = self.total_material_kg * _decimal(self.material_unit_price)
        return _quantize(direct_cost + material_cost)

    @property
    def profit(self):
        return _quantize(self.revenue - self.total_cost)

    @property
    def hourly_efficiency(self):
        actual = self.actual_hours
        if actual <= 0 or self.planned_mold_count <= 0 or _decimal(self.estimated_hours) <= 0:
            return ZERO
        earned_hours = (
            _decimal(self.estimated_hours)
            * Decimal(self.produced_mold_count)
            / Decimal(self.planned_mold_count)
        )
        return _quantize(earned_hours / actual * Decimal("100"))

    def order_distribution(self):
        """Allocate qualified output to selected orders by due date.

        Each link stores the remaining quantity that was selected for this
        production task.  Output fills the earliest due order first.  When
        every selected target is satisfied, any deliberate overproduction is
        retained on the last selected order so it is never assigned to an
        order the operator did not choose.
        """

        prefetched = getattr(self, "_prefetched_objects_cache", {}).get(
            "order_links"
        )
        if prefetched is None:
            links = list(self.order_links.select_related("order"))
        else:
            links = list(prefetched)
        links = sorted(
            links,
            key=lambda link: (
                link.due_date_snapshot is None,
                link.due_date_snapshot or date.max,
                link.sequence,
                link.pk,
            ),
        )
        if not links:
            return []
        remaining = max(int(self.qualified_production_quantity or 0), 0)
        distribution = []
        for link in links:
            allocated = min(remaining, int(link.planned_quantity or 0))
            distribution.append((link, allocated))
            remaining -= allocated
        if remaining > 0:
            link, allocated = distribution[-1]
            distribution[-1] = (link, allocated + remaining)
        return distribution

    def __str__(self):
        station_code = self.station.code if self.station_id else "未指定机台"
        return f"{self.order_no} - {station_code}"


class ProductionRunOrder(TimeStampedModel):
    """One explicitly selected order inside a combined production task."""

    run = models.ForeignKey(
        ProductionRun,
        verbose_name="生产任务",
        related_name="order_links",
        on_delete=models.CASCADE,
    )
    order = models.ForeignKey(
        "quality.QualityOrder",
        verbose_name="订单明细",
        related_name="production_run_links",
        on_delete=models.PROTECT,
    )
    planned_quantity = models.PositiveIntegerField(
        "本次计划数量", validators=[MinValueValidator(1)]
    )
    due_date_snapshot = models.DateField("交期快照", null=True, blank=True)
    sequence = models.PositiveIntegerField("显示顺序", default=1)

    class Meta:
        ordering = ["due_date_snapshot", "sequence", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "order"], name="uniq_production_run_order"
            ),
            models.CheckConstraint(
                condition=Q(planned_quantity__gt=0),
                name="production_run_order_quantity_gt_zero",
            ),
        ]

    def clean(self):
        errors = {}
        if self.planned_quantity < 1:
            errors["planned_quantity"] = "本次计划数量必须大于0。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.order_id and self.due_date_snapshot is None:
            self.due_date_snapshot = self.order.due_date
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductionYieldRecord(TimeStampedModel):
    """One manual final-yield confirmation for a completed production task.

    The record intentionally snapshots the effective shipped quantity and the
    machine-based production quantity at confirmation time.  This keeps a
    historical calculation stable when a later shipment correction occurs,
    while leaving inventory as a separate future module.
    """

    run = models.OneToOneField(
        ProductionRun,
        verbose_name="生产任务",
        related_name="final_yield_record",
        on_delete=models.PROTECT,
    )
    source_order_ids = models.JSONField("计算订单ID", default=list, blank=True)
    production_quantity = models.PositiveIntegerField("实际生产件数")
    effective_shipped_quantity = models.PositiveIntegerField("有效出货数量")
    remaining_quantity = models.PositiveIntegerField("人工确认剩余数量", default=0)
    yield_percent = models.DecimalField(
        "最终良率(%)",
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
    )
    notes = models.TextField("说明", blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="确认人",
        related_name="confirmed_production_yields",
        on_delete=models.PROTECT,
    )
    confirmed_at = models.DateTimeField("确认时间", auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-confirmed_at", "-id"]

    def clean(self):
        errors = {}
        if self.production_quantity < 1:
            errors["production_quantity"] = "实际生产件数必须大于0。"
        if self.effective_shipped_quantity < 0:
            errors["effective_shipped_quantity"] = "有效出货数量不能小于0。"
        if self.remaining_quantity < 0:
            errors["remaining_quantity"] = "人工确认剩余数量不能小于0。"
        numerator = int(self.effective_shipped_quantity or 0) + int(
            self.remaining_quantity or 0
        )
        if self.production_quantity:
            self.yield_percent = (
                Decimal(numerator)
                * Decimal("100")
                / Decimal(self.production_quantity)
            ).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        else:
            self.yield_percent = None
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductionDailyLog(TimeStampedModel):
    class Shift(models.TextChoices):
        DAY = "DAY", "白班"
        NIGHT = "NIGHT", "夜班"

    run = models.ForeignKey(
        ProductionRun,
        verbose_name="生产订单",
        related_name="daily_logs",
        on_delete=models.CASCADE,
    )
    production_date = models.DateField("生产日期", db_index=True, null=True, blank=True)
    operator = models.CharField("作业员", max_length=100, blank=True)
    operator_employee = models.ForeignKey(
        ProductionEmployee,
        verbose_name="主要作业员",
        related_name="production_logs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    employee = models.ForeignKey(
        "quality.QualityEmployee",
        verbose_name="统一员工档案（主要作业员）",
        related_name="production_logs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    assistant_operators = models.ManyToManyField(
        ProductionEmployee,
        verbose_name="协助人员",
        related_name="assisted_production_logs",
        blank=True,
    )
    assistant_employees = models.ManyToManyField(
        "quality.QualityEmployee",
        verbose_name="统一员工档案（协助人员）",
        related_name="assisted_production_logs",
        blank=True,
    )
    shift = models.CharField("班次", max_length=10, choices=Shift.choices, blank=True)
    sequence_no = models.PositiveIntegerField("交接顺序", default=0)
    counter_segment = models.PositiveIntegerField("计数器分段", default=1)
    cumulative_mold_count = models.PositiveIntegerField(
        "累计模数读数", null=True, blank=True
    )
    produced_mold_count = models.PositiveIntegerField(
        "生产模数", validators=[MinValueValidator(1)]
    )
    cavities_snapshot = models.PositiveSmallIntegerField(
        "本次有效孔数快照", default=1, validators=[MinValueValidator(1)]
    )
    defective_quantity = models.PositiveIntegerField("不良/报废数量", default=0)
    defective_quantity_recorded = models.BooleanField("不良数量是否明确登记", null=True, blank=True, default=None)

    @property
    def defective_quantity_status(self):
        if self.defective_quantity_recorded is True or self.defective_quantity > 0:
            return "RECORDED"
        return "UNRECORDED" if self.defective_quantity_recorded is False else "HISTORICAL_ZERO_UNCONFIRMED"
    is_cancelled = models.BooleanField("已取消", default=False, db_index=True)
    cancelled_at = models.DateTimeField("取消时间", null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="取消人",
        related_name="cancelled_production_logs",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    curing_seconds_snapshot = models.PositiveIntegerField(
        "硫化时间快照(秒)", default=0, editable=False
    )
    # These legacy columns retain pre-refactor per-day accounting detail for audit
    # only. New API and imports never write them; order settlement lives on the run.
    legacy_good_quantity = models.PositiveIntegerField(
        "历史良品数量", default=0, editable=False
    )
    legacy_defective_quantity = models.PositiveIntegerField(
        "历史不良数量", default=0, editable=False
    )
    legacy_material_kg = models.DecimalField(
        "历史材料用量(kg)", max_digits=12, decimal_places=3, default=0, editable=False
    )
    legacy_labor_cost = models.DecimalField(
        "历史人工成本", max_digits=14, decimal_places=2, default=0, editable=False
    )
    legacy_energy_cost = models.DecimalField(
        "历史能耗成本", max_digits=14, decimal_places=2, default=0, editable=False
    )
    legacy_other_cost = models.DecimalField(
        "历史其他成本", max_digits=14, decimal_places=2, default=0, editable=False
    )
    notes = models.TextField("备注", blank=True)

    class Meta:
        ordering = ["run_id", "sequence_no", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "sequence_no"], name="uniq_prod_log_run_sequence"
            ),
            models.CheckConstraint(
                condition=Q(produced_mold_count__gte=1),
                name="prod_daily_molds_positive_ck",
            ),
        ]

    def clean(self):
        errors = {}
        if self.run_id:
            run_state = ProductionRun.objects.filter(pk=self.run_id).values_list(
                "status", "loaded_at", "unloaded_at", "is_ledger_only"
            ).first()
            run_status, loaded_at, unloaded_at, is_ledger_only = run_state or (
                None,
                None,
                None,
                False,
            )
            if (
                run_status == ProductionRun.Status.PLANNED
                and not is_ledger_only
                and not getattr(self, "_allow_planned_counter", False)
            ):
                errors["run"] = "待上机订单不能填写生产日报。"
            elif run_status == ProductionRun.Status.CANCELLED and not loaded_at:
                errors["run"] = "未上模即取消的订单不能填写生产日报。"
            loaded_date = _local_date(loaded_at)
            unloaded_date = _local_date(unloaded_at)
            if self.production_date and loaded_date and self.production_date < loaded_date:
                errors["production_date"] = "生产日期不能早于上模日期。"
            if (
                self.production_date
                and run_status == ProductionRun.Status.RUNNING
                and self.production_date > timezone.localdate()
            ):
                errors["production_date"] = "生产中订单的日报日期不能晚于今天。"
            if (
                self.production_date
                and run_status
                in (ProductionRun.Status.COMPLETED, ProductionRun.Status.CANCELLED)
                and unloaded_date
                and self.production_date > unloaded_date
            ):
                errors["production_date"] = "生产日期不能晚于下机日期。"
        self.operator = normalize_operator(self.operator)
        if not self.operator and self.cumulative_mold_count is None:
            errors["operator"] = "作业员不能为空。"
        if not self.produced_mold_count or self.produced_mold_count < 1:
            errors["produced_mold_count"] = "生产模数必须大于0。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.operator = normalize_operator(self.operator)
        if self.employee_id:
            self.operator = self.employee.name
        elif self.operator_employee_id:
            self.operator = self.operator_employee.name
        if not self.pk and self.run_id:
            self.curing_seconds_snapshot = self.run.curing_seconds
            if not self.cavities_snapshot or self.cavities_snapshot == 1:
                self.cavities_snapshot = self.run.cavities
            if not self.sequence_no:
                previous = self.run.daily_logs.order_by("-sequence_no", "-id").first()
                self.sequence_no = (previous.sequence_no if previous else 0) + 1
            if self.cumulative_mold_count is None:
                previous = (
                    self.run.daily_logs.filter(
                        counter_segment=self.counter_segment,
                        is_cancelled=False,
                    )
                    .order_by("-sequence_no", "-id")
                    .first()
                )
                self.cumulative_mold_count = (
                    (previous.cumulative_mold_count or 0) if previous else 0
                ) + int(self.produced_mold_count or 0)
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def theoretical_quantity(self):
        return self.produced_mold_count * self.cavities_snapshot

    @property
    def qualified_quantity(self):
        return max(self.theoretical_quantity - self.defective_quantity, 0)

    @property
    def operator_pending(self):
        return not bool(self.employee_id)

    def __str__(self):
        date_text = self.production_date.isoformat() if self.production_date else "日期未记录"
        return f"{self.run.order_no} - {date_text} - {self.operator}"


class ProductionRecordAudit(models.Model):
    class Action(models.TextChoices):
        CREATED = "CREATED", "新增"
        UPDATED = "UPDATED", "修改"
        CANCELLED = "CANCELLED", "取消"
        COUNTER_RESET = "COUNTER_RESET", "计数清零"
        PAUSED = "PAUSED", "暂停"
        RESUMED = "RESUMED", "恢复"

    run = models.ForeignKey(
        ProductionRun, related_name="record_audits", on_delete=models.PROTECT
    )
    daily_log = models.ForeignKey(
        ProductionDailyLog,
        related_name="audits",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=30, choices=Action.choices)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="production_record_audits",
        on_delete=models.PROTECT,
    )
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-changed_at", "-id"]


class ProductionSettlementRevision(models.Model):
    class Action(models.TextChoices):
        SETTLED = "SETTLED", "结算"
        INVALIDATED = "INVALIDATED", "日报变更后失效"

    run = models.ForeignKey(
        ProductionRun,
        verbose_name="生产订单",
        related_name="settlement_revisions",
        on_delete=models.PROTECT,
    )
    revision_no = models.PositiveIntegerField("修订号")
    action = models.CharField("操作", max_length=20, choices=Action.choices)
    cavities = models.PositiveSmallIntegerField("结算孔数")
    produced_mold_count = models.PositiveIntegerField("累计生产模数")
    unit_price = models.DecimalField("产品单价", max_digits=14, decimal_places=4)
    material_unit_price = models.DecimalField(
        "材料单价(元/kg)", max_digits=14, decimal_places=4
    )
    actual_good_quantity = models.PositiveIntegerField("实际良品数量", default=0)
    actual_defective_quantity = models.PositiveIntegerField("实际不良数量", default=0)
    total_material_kg = models.DecimalField(
        "总材料用量(kg)", max_digits=14, decimal_places=3, default=0
    )
    labor_cost = models.DecimalField("人工成本", max_digits=14, decimal_places=2, default=0)
    energy_cost = models.DecimalField("能耗成本", max_digits=14, decimal_places=2, default=0)
    other_cost = models.DecimalField("其他成本", max_digits=14, decimal_places=2, default=0)
    settlement_notes = models.TextField("结算备注", blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="操作人",
        related_name="production_settlement_revisions",
        on_delete=models.PROTECT,
    )
    changed_at = models.DateTimeField("操作时间", auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-revision_no", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "revision_no"],
                name="uniq_production_settlement_revision",
            )
        ]

    def __str__(self):
        return f"{self.run.order_no} - #{self.revision_no}"


class ProductionImportBatch(models.Model):
    class Status(models.TextChoices):
        PREVIEWED = "PREVIEWED", "已预检"
        COMMITTING = "COMMITTING", "导入中"
        COMMITTED = "COMMITTED", "已导入"
        FAILED = "FAILED", "失败"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PREVIEWED
    )
    original_name = models.CharField(max_length=255)
    payload = models.JSONField(default=dict)
    errors = models.JSONField(default=list)
    warnings = models.JSONField(default=list)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="production_import_batches",
        on_delete=models.PROTECT,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    committed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
