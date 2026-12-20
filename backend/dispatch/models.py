"""Dispatch facts only. No shipment, stock or production quantities live here."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import models
from django.utils import timezone

BEIJING = ZoneInfo("Asia/Shanghai")


class Stage(models.TextChoices):
    WHOLE = "WHOLE", "待看整模"
    CHOOSE = "CHOOSE", "待分流"
    MANUAL = "MANUAL", "人工检"
    MACHINE = "MACHINE", "品检机"
    SKIP = "SKIP", "免人工返工"
    DONE = "DONE", "已安排完"


class SourceState(models.Model):
    key = models.CharField(max_length=100, unique=True)
    stage = models.CharField(max_length=12, choices=Stage.choices)
    version = models.PositiveIntegerField(default=1)
    # This makes undoing the latest finish independent of later explicit decisions.
    last_finish = models.ForeignKey("WorkLog", on_delete=models.PROTECT, null=True)
    previous_stage = models.CharField(max_length=12, blank=True)


class WorkLog(models.Model):
    class Process(models.TextChoices):
        WHOLE = "WHOLE", "看整模"
        CHECK = "CHECK", "初检"
        TRIM = "TRIM", "修边"
        REWORK = "REWORK", "返工"
        MACHINE = "MACHINE", "品检机"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "进行中"
        PAUSED = "PAUSED", "暂停"
        DONE = "DONE", "完工"
        VOID = "VOID", "已撤回"

    version = models.PositiveIntegerField(default=1)
    source_key = models.CharField(max_length=100, db_index=True)
    temporary = models.BooleanField(default=False)
    customer = models.CharField(max_length=1, choices=[("A", "翔邦"), ("B", "华橡"), ("C", "艾斯霖")])
    product = models.ForeignKey("orders.ProductSpecification", on_delete=models.PROTECT)
    order = models.ForeignKey("quality.QualityOrder", on_delete=models.PROTECT, null=True)
    run = models.ForeignKey("production.ProductionRun", on_delete=models.PROTECT, null=True)
    return_case = models.ForeignKey("quality.QualityReworkCase", on_delete=models.PROTECT, null=True)
    piece_return = models.ForeignKey("quality.ReturnRework", on_delete=models.PROTECT, null=True)
    employee = models.ForeignKey("quality.QualityEmployee", on_delete=models.PROTECT, null=True)
    process = models.CharField(max_length=10, choices=Process.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True)
    # A change to the employee directory must not change previously reported time.
    shift_start = models.TimeField(default=time(7, 30))
    shift_end = models.TimeField(default=time(19, 30))
    rest_start = models.TimeField(null=True)
    rest_end = models.TimeField(null=True)
    overtime = models.BooleanField(default=False)
    auto_paused = models.BooleanField(default=False)
    notes = models.CharField(max_length=500, blank=True)
    # Optional personal output for time reports only. Never a stock or shipment posting.
    pack_count = models.PositiveIntegerField(null=True, blank=True)
    pieces_per_pack_snapshot = models.PositiveIntegerField(null=True, blank=True)
    output_pieces = models.PositiveIntegerField(null=True, blank=True)
    # Exact, versioned predecessor of a switch, for safe immediate undo.
    switched_from = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    switched_version = models.PositiveIntegerField(null=True)
    before_void = models.CharField(max_length=10, blank=True)

    class Meta:
        ordering = ("-started_at", "-pk")
        constraints = [
            models.UniqueConstraint(fields=["employee"], condition=models.Q(status="ACTIVE"),
                                    name="dispatch_one_active_employee"),
            models.UniqueConstraint(fields=["process"], condition=models.Q(status="ACTIVE", process="MACHINE"),
                                    name="dispatch_one_active_machine"),
            models.CheckConstraint(condition=models.Q(ended_at__gte=models.F("started_at")) |
                                   models.Q(ended_at=None), name="dispatch_chronological"),
            models.CheckConstraint(condition=models.Q(employee__isnull=False) | models.Q(process="MACHINE"),
                                   name="dispatch_manual_requires_employee"),
        ]

    def at(self, wall_time):
        return datetime.combine(self.started_at.astimezone(BEIJING).date(), wall_time, BEIJING)

    @property
    def cutoff(self):
        # Confirmed overtime may run until Beijing midnight. The original
        # shift remains frozen, including its regular finishing time.
        if self.overtime:
            return self.at(time.min) + timedelta(days=1)
        return self.at(self.shift_end)

    def elapsed(self, now):
        start = max(self.started_at, self.at(self.shift_start))
        end = min(self.ended_at or now, self.cutoff)
        seconds = (end - start).total_seconds()
        if self.rest_start and self.rest_end:
            overlap = min(self.at(self.rest_end), end) - max(self.at(self.rest_start), start)
            seconds -= max(0, overlap.total_seconds())
        return max(0, int(seconds)) if self.status != self.Status.VOID else 0

    @property
    def effective_seconds(self):
        return self.elapsed(timezone.now())


class DispatchEvent(models.Model):
    at = models.DateTimeField(default=timezone.now, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=32)
    log = models.ForeignKey(WorkLog, on_delete=models.PROTECT, null=True)
    source_key = models.CharField(max_length=100)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    request_id = models.UUIDField(db_index=True)


class DispatchRequest(models.Model):
    """One transaction for changes, audit and a replayable receipt."""
    request_id = models.UUIDField(primary_key=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    digest = models.CharField(max_length=64)
    result = models.JSONField(default=dict)
