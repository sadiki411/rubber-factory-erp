"""Transactional commands. All business references are resolved again on the server."""
import hashlib
import json
from datetime import time

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from .board import cutoff_end, default_stage, expired, iso, source_for_log, sources_by_key, staff
from .models import BEIJING, DispatchEvent, DispatchRequest, SourceState, Stage, WorkLog

Process, Status = WorkLog.Process, WorkLog.Status


class Conflict(APIException):
    status_code = 409
    default_detail = "记录已变化，请刷新后核对。"


def require(condition, message):
    if not condition:
        raise ValidationError({"detail": message})


def snapshot(row):
    if row is None:
        return {}
    if isinstance(row, SourceState):
        return {"stage": row.stage, "version": row.version, "last_finish": row.last_finish_id}
    return {
        "id": row.pk, "version": row.version, "source_key": row.source_key,
        "product_id": row.product_id, "order_id": row.order_id, "run_id": row.run_id,
        "return_id": row.return_case_id, "piece_return_id": row.piece_return_id,
        "employee_id": row.employee_id, "temporary": row.temporary,
        "process": row.process, "status": row.status, "started_at": iso(row.started_at),
        "ended_at": iso(row.ended_at), "overtime": row.overtime, "notes": row.notes,
        "auto_paused": row.auto_paused,
        "pack_count": row.pack_count, "pieces_per_pack_snapshot": row.pieces_per_pack_snapshot,
        "output_pieces": row.output_pieces,
        "schedule": [str(t) if t else None for t in (row.shift_start, row.shift_end, row.rest_start, row.rest_end)],
    }


def assign(row, src):
    row.source_key = src["key"]
    row.customer = src["customer"]
    row.product_id = src["product_id"]
    row.order_id = src["order_id"]
    row.run_id = src["run_id"]
    row.return_case_id = src["return_id"]
    row.piece_return_id = src["piece_return_id"]


def personnel(row, employee_id, process):
    require(employee_id or process == Process.MACHINE, "先点一下做这件活的人。")
    if row.pk and row.employee_id == employee_id and row.process == process:
        return  # Corrections retain the original shift even after retirement.
    employee = staff().filter(pk=employee_id).first() if employee_id else None
    require(not employee_id or employee, "该员工已停用或不属于后道岗位，请重新选择。")
    if not row.pk or row.employee_id != employee_id or row.process != process:
        # The machine is timed independently of human meal breaks.
        if process == Process.MACHINE:
            schedule = (time.min, time.max, None, None)
        else:
            schedule = employee.work_schedule()
        row.shift_start, row.shift_end, row.rest_start, row.rest_end = schedule
    row.employee = employee
    row.process = process


def related_resource(row):
    q = Q(employee_id=row.employee_id) if row.employee_id else Q(pk__in=[])
    if row.process == Process.MACHINE:
        q |= Q(process=Process.MACHINE)
    return WorkLog.objects.filter(q).exclude(pk=row.pk).exclude(status=Status.VOID)


def check_overlap(row):
    others = related_resource(row).filter(Q(ended_at__isnull=True) | Q(ended_at__gt=row.started_at))
    if row.ended_at:
        others = others.filter(started_at__lt=row.ended_at)
    if others.exists():
        raise Conflict("与已有工时重叠，请核对人员和时间，原记录已保留。")


def compatible(stage, process):
    if process == Process.MACHINE:
        return stage == Stage.MACHINE
    # On the manual side the stage suggests the next step. Different workers
    # may inspect, trim and check whole molds on the same run in parallel.
    return stage in (Stage.WHOLE, Stage.MANUAL, Stage.CHOOSE)


def record_output(row, src, data, *, same_product=True):
    eligible = row.customer in ("B", "C") and row.process in (Process.CHECK, Process.TRIM, Process.REWORK)
    if not same_product or not eligible:
        row.pack_count = row.pieces_per_pack_snapshot = row.output_pieces = None
    if "pack_count" not in data and "output_pieces" not in data:
        return
    packs, pieces = data.get("pack_count"), data.get("output_pieces")
    rate = None
    if packs or pieces:
        require(eligible and row.ended_at, "仅已结束的华橡或艾斯霖人工检、修边、返工可填产出。")
        if packs:
            # A later product edit must never reprice an existing pack entry.
            rate = row.pieces_per_pack_snapshot or src["pieces_per_pack"]
            if data.get("expected_pieces_per_pack", rate) != rate:
                raise Conflict("每包件数已变更，未保存本次操作，请核对换算件数后再提交。")
            require(rate and rate > 0, "请先在产品规格设置每包固定件数，或先留空完工。")
            pieces = rate * packs
            require(pieces <= 2147483647, "换算件数过大，请核对每包件数和包数。")
        else:
            require(row.customer == "B", "艾斯霖请填写包数，件数由系统换算。")
    row.pack_count, row.pieces_per_pack_snapshot, row.output_pieces = packs, rate, pieces


class Dispatch:
    def __init__(self, user, manager, data):
        self.user, self.manager, self.data = user, manager, data
        self.now = timezone.now()
        self.sources = sources_by_key()

    def source(self, key):
        src = self.sources.get(key)
        require(src, "来源已失效或客户未确认，请刷新后重新选择。")
        return src

    def check_version(self, version):
        if version != self.data["version"]:
            raise Conflict()

    def guard_machine(self, process):
        if process == Process.MACHINE and not self.manager:
            raise PermissionDenied("品检机计时仅限负责人。")

    def audit(self, action, key, before, after, log=None):
        DispatchEvent.objects.create(actor=self.user, at=self.now, action=action, log=log,
                                     request_id=self.data["request_id"], source_key=key,
                                     before=before, after=after)

    def save_log(self, row, action, before):
        if row.pk:
            row.version += 1
        row.save()
        self.audit(action, row.source_key, before, snapshot(row), row)

    def stage(self, src, target, action, finish=None):
        state = SourceState.objects.filter(key=src["key"]).first()
        before = snapshot(state) or {"stage": src["stage"], "version": 0}
        if not state:
            state = SourceState(key=src["key"], version=0)
        state.previous_stage = src["stage"]
        state.stage = target
        state.last_finish = finish
        state.version += 1
        state.save()
        src.update(stage=target, version=state.version)
        self.audit(action, src["key"], before, snapshot(state), finish)

    def expire(self):
        # Browsing a board is read-only. The very same cutoff is materialized
        # in the next successful command, without invalidating the displayed version.
        rows = WorkLog.objects.filter(status=Status.ACTIVE)
        if not self.manager:
            rows = rows.exclude(process=Process.MACHINE)
        for row in rows:
            if expired(row, self.now):
                before = snapshot(row)
                row.status, row.ended_at, row.auto_paused = Status.PAUSED, cutoff_end(row), True
                row.save(update_fields=["status", "ended_at", "auto_paused"])
                self.audit("shift_end", row.source_key, before, snapshot(row), row)

    def whole_complete(self, src, exclude=None):
        return WorkLog.objects.filter(source_key=src["key"], process=Process.WHOLE, customer=src["customer"],
                                      product_id=src["product_id"], status=Status.DONE,
                                      temporary=False).exclude(pk=exclude).exists()

    def route(self, src, choice):
        require(src["group"] != "PRODUCT" and (src["queue"] or src["version"]),
                "请选择待安排的任务。")
        target = default_stage(src) if choice == "RESET" else choice
        if target == Stage.SKIP:
            require(src["customer"] == "A" and src["group"] == "RETURN", "仅翔邦退货可以免人工返工。")
        if src["group"] == "RETURN":
            require(target not in (Stage.WHOLE, Stage.CHOOSE), "请直接安排退货返工。")
        elif target in (Stage.MACHINE, Stage.DONE) and src["whole_mold"] == "REQUIRED":
            require(self.whole_complete(src), "此产品需要先完成看整模。")
        for active in WorkLog.objects.filter(source_key=src["key"], status=Status.ACTIVE, temporary=False):
            if not compatible(target, active.process):
                self.guard_machine(active.process)
                self.stop(active, "route_pause")
        self.stage(src, target, "route")

    def stop(self, row, action, src=None):
        before = snapshot(row)
        require(row.started_at <= self.now, "开始时间不能晚于现在。")
        row.ended_at = self.now
        row.status = Status.DONE if action in ("finish", "switch") else Status.PAUSED
        # A switch ends the time segment, not the entire order or inspection.
        if action == "switch" and row.process == Process.WHOLE:
            row.status = Status.PAUSED
        if action == "finish":
            record_output(row, src, self.data)
        self.save_log(row, action, before)

    def start(self, src, employee_id, process, temporary=False, previous=None):
        self.guard_machine(process)
        if temporary:
            unlinked_b = src["customer"] == "B" and src["group"] == "PRODUCT" and process != Process.MACHINE
            require(previous or process == Process.REWORK or unlinked_b, "临时补检请选择返工。")
        else:
            require(src["group"] != "PRODUCT" and (src["queue"] or previous), "请从待安排的任务开始。")
            require(compatible(src["stage"], process), "请先核对整模要求和品检去向。")
            if src["group"] == "RETURN":
                require(process in (Process.REWORK, Process.MACHINE), "退货请按返工计时。")
            elif process == Process.MACHINE and src["whole_mold"] == "REQUIRED":
                require(self.whole_complete(src), "此产品需要先完成看整模。")
        row = WorkLog(started_at=self.now, temporary=temporary)
        assign(row, src)
        personnel(row, employee_id, process)
        # Validate before switching away from any current job. An old or
        # stale checkbox cannot turn a daytime start into an extended shift.
        if process != Process.MACHINE and self.now >= row.cutoff:
            require(self.data["overtime"],
                    f"已到下班时间（{row.shift_end:%H:%M}），请勾选「本次按加班计时」后再开始。")
            row.overtime = True
        current = list(related_resource(row).filter(status=Status.ACTIVE))
        require(len(current) <= 1, "人员和机检各有正在做的活，请先确认暂停。")
        if current:
            old = current[0]
            self.guard_machine(old.process)
            require((old.source_key, old.process, old.temporary) != (row.source_key, process, temporary),
                    "已经开始，不必再点。")
            self.stop(old, "switch")
            row.switched_from, row.switched_version = old, old.version
        check_overlap(row)
        self.save_log(row, self.data["action"], {})
        return row

    def complete_source(self, row, src):
        if (row.temporary or row.process == Process.TRIM or src.get("archived")
                or not compatible(src["stage"], row.process)):
            return
        if WorkLog.objects.filter(source_key=src["key"], status=Status.ACTIVE, temporary=False).exists():
            return
        # A completed portion cannot close a still-running or paused production
        # task. Keep its card available until the upstream run has finished.
        if row.process != Process.WHOLE and (
            (src["group"] == "LIVE" and src["run_id"])
            or (src["whole_mold"] == "REQUIRED" and not self.whole_complete(src))
        ):
            return
        next_stage = Stage.CHOOSE if row.process == Process.WHOLE else Stage.DONE
        self.stage(src, next_stage, "finish_stage", finish=row)

    def unwind(self, row, src):
        if row.temporary or src.get("archived"):
            return
        if (row.process == Process.WHOLE and row.status == Status.DONE
                and src["whole_mold"] == "REQUIRED" and src["stage"] != Stage.WHOLE
                and not self.whole_complete(src, exclude=row.pk)):
            self.route(src, Stage.WHOLE)
            return
        state = SourceState.objects.filter(key=src["key"], last_finish=row).first()
        if state:
            self.stage(src, state.previous_stage or default_stage(src), "undo_stage")

    def void(self, row, src):
        before = snapshot(row)
        self.unwind(row, src)
        row.before_void, row.status = row.status, Status.VOID
        row.ended_at = row.ended_at or self.now
        self.save_log(row, "void", before)
        # A mistaken switch can be undone without leaving a hole in the first job.
        old = row.switched_from
        if (old and row.before_void == Status.ACTIVE and old.version == row.switched_version
                and old.ended_at == row.started_at and old.cutoff > self.now
                and not source_for_log(old, self.sources).get("archived")
                and (self.manager or old.process != Process.MACHINE)
                and (old.temporary or compatible(self.sources[old.source_key]["stage"], old.process))
                and not related_resource(old).filter(Q(ended_at=None) | Q(ended_at__gt=old.ended_at)).exists()):
            before = snapshot(old)
            old.ended_at, old.status = None, Status.ACTIVE
            self.save_log(old, "undo_switch", before)

    def restore(self, row):
        before = snapshot(row)
        old = row.switched_from
        # Only re-close the exact predecessor reactivated by this void. An
        # intervening correction must cause a conflict rather than be overwritten.
        if (old and old.status == Status.ACTIVE and old.version == row.switched_version + 1
                and DispatchEvent.objects.filter(log=old, action="undo_switch", request_id__in=
                    DispatchEvent.objects.filter(log=row, action="void").values("request_id")).exists()):
            original = snapshot(old)
            old.status = Status.PAUSED if old.process == Process.WHOLE else Status.DONE
            old.ended_at = row.started_at
            self.save_log(old, "restore_switch", original)
        row.status = Status.DONE if row.before_void == Status.DONE else Status.PAUSED
        check_overlap(row)
        self.save_log(row, "restore", before)

    def edit(self, row, src):
        data = self.data
        self.guard_machine(data["process"])
        target = self.source(data["source_key"])
        require(target["group"] != "RETURN" or data["process"] in (Process.REWORK, Process.MACHINE),
                "退货请按返工计时。")
        same_product = (row.product_id, row.customer) == (target["product_id"], target["customer"])
        before = snapshot(row)
        start, end = data["started_at"], data["ended_at"]
        require(start <= self.now and (not end or start <= end <= self.now), "请核对起止时间，不可晚于现在。")
        require(end or row.status == Status.ACTIVE, "结束时间不能为空，继续做请点重新打开。")
        require(end or not data["overtime"] or row.overtime, "加班请明确填写实际结束时间。")
        identity_changed = src.get("archived") or target["key"] != src["key"] or row.process != data["process"]
        if identity_changed:
            self.unwind(row, src)
        personnel(row, data["employee_id"], data["process"])
        assign(row, target)
        row.temporary = target["group"] == "PRODUCT" or (
            row.temporary and target["group"] != "RETURN" and row.process == Process.REWORK)
        row.notes, row.overtime = data["notes"], data["overtime"]
        row.started_at, row.ended_at = start, end
        row.auto_paused = False
        # Midnight is the exclusive end of the original work day. Let the
        # operator correct a note on an automatically stopped segment.
        require(not end or start.astimezone(BEIJING).date() == end.astimezone(BEIJING).date()
                or (row.overtime and end == row.cutoff), "跨天请分段记录，不能自动算通宵。")
        # Do not silently reduce a real after-hours segment to zero when
        # changing its employee or unchecking overtime during a correction.
        require(row.overtime or start < row.cutoff or end == start,
                "此段在下班后开始，请确认加班或更正开始时间。")
        if not end and not row.temporary:
            require(compatible(target["stage"], row.process), "正在做的工序与去向不符，请先暂停或改分流。")
        if end and row.status == Status.ACTIVE:
            row.status = Status.PAUSED
        if (end or self.now) > row.cutoff or (not end and self.now == row.cutoff):
            row.ended_at, row.auto_paused = cutoff_end(row), True
            if row.status == Status.ACTIVE:
                row.status = Status.PAUSED
        check_overlap(row)
        record_output(row, target, data, same_product=same_product)
        self.save_log(row, "edit", before)
        return target

    def execute(self):
        d = self.data
        action = d["action"]
        self.expire()
        row = None
        if action in ("route", "start"):
            src = self.source(d["source_key"])
            self.check_version(src["version"])
            if action == "route":
                self.route(src, d["stage"])
            else:
                # One transaction, one timestamp and one replay receipt. Any
                # invalid selection rolls back every switch and audit event.
                people = d.get("employee_ids", [d["employee_id"]])
                started = [self.start(src, person, d["process"], d["temporary"]) for person in people]
                row = started[0]
        else:
            row = WorkLog.objects.filter(pk=d["log_id"]).first()
            require(row, "未找到派工记录。")
            self.guard_machine(row.process)
            self.check_version(row.version)
            src = source_for_log(row, self.sources)
            if action == "restore":
                if not self.manager:
                    raise PermissionDenied("仅管理者可恢复已撤回的记录。")
                require(row.status == Status.VOID, "这条记录没有撤回。")
                self.restore(row)
            else:
                require(row.status != Status.VOID, "这条记录已撤回。")
                if action == "void":
                    self.void(row, src)
                elif action == "edit":
                    src = self.edit(row, src)
                elif action in ("pause", "finish"):
                    if action == "finish" and row.status == Status.PAUSED:
                        before = snapshot(row)
                        row.status = Status.DONE
                        record_output(row, src, d)
                        self.save_log(row, action, before)
                    else:
                        require(row.status == Status.ACTIVE, "这段工时已经结束。")
                        self.stop(row, action, src)
                    if action == "finish":
                        self.complete_source(row, src)
                else:
                    require(not src.get("archived"), "原来源已停用，请先更正关联。")
                    require(row.status in (Status.PAUSED, Status.DONE), "这条记录已经开始。")
                    self.unwind(row, src)
                    if not row.temporary and not compatible(src["stage"], row.process):
                        target = {Process.WHOLE: Stage.WHOLE, Process.MACHINE: Stage.MACHINE}.get(
                            row.process, Stage.MANUAL)
                        self.route(src, target)
                    row = self.start(src, row.employee_id, row.process, row.temporary, previous=row)
        result = {"log_id": row.pk if row else None, "stage": src["stage"], "source_key": src["key"],
                  "auto_paused": bool(row and row.auto_paused)}
        if action == "start":
            result["log_ids"] = [log.pk for log in started]
        return result


@transaction.atomic
def dispatch(user, manager, data):
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    # Acquire SQLite's writer lock before reading live jobs. A retry either
    # replays the original result or fails without switching the same person twice.
    try:
        with transaction.atomic():
            receipt = DispatchRequest.objects.create(request_id=data["request_id"], actor=user, digest=digest)
    except IntegrityError:
        receipt = DispatchRequest.objects.get(pk=data["request_id"])
        if receipt.actor_id != user.pk or receipt.digest != digest:
            raise Conflict("操作编号已使用，请刷新后核对。")
        return receipt.result
    receipt.result = Dispatch(user, manager, data).execute()
    receipt.save(update_fields=["result"])
    return receipt.result
