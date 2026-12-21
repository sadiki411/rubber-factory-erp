"""Read models for the shared tablet. A GET never starts, stops or creates work."""
from django.utils import timezone

from quality.models import QualityEmployee
from .models import BEIJING, SourceState, Stage, WorkLog
from .sources import catalog


def staff():
    return QualityEmployee.objects.filter(is_active=True).exclude(role="PRODUCTION")


def default_stage(src):
    # The product's mode is a suggestion when choosing a route, never a
    # decision to take a new job off the tablet.
    if src["group"] not in ("PRODUCT", "RETURN") and src["whole_mold"] == "REQUIRED":
        return Stage.WHOLE
    return Stage.MANUAL


def sources_by_key():
    decisions = {s.key: s for s in SourceState.objects.all()}
    # An old default could start a machine or whole-mold clock before the
    # first explicit route. Keep an unfinished clock on its original side.
    # Newest first, including done/void, so an old pause cannot reappear.
    previous = {}
    for key, product, customer, order, process, status in WorkLog.objects.filter(
        temporary=False, process__in=[WorkLog.Process.WHOLE, WorkLog.Process.MACHINE],
    ).exclude(source_key__in=SourceState.objects.values("key")).values_list(
        "source_key", "product_id", "customer", "order_id", "process", "status",
    ):
        previous.setdefault((key, product, customer, order), (process, status))
    result = {}
    for row in catalog():
        state = decisions.get(row["key"])
        stage = state.stage if state else default_stage(row)
        if not state and stage == Stage.MANUAL and row["group"] not in ("PRODUCT", "RETURN"):
            identity = (row["key"], row["product_id"], row["customer"], row["order_id"])
            process, status = previous.get(identity, (None, None))
            if status in (WorkLog.Status.ACTIVE, WorkLog.Status.PAUSED):
                stage = Stage(process)
        row.update(stage=stage, version=state.version if state else 0)
        result[row["key"]] = row
    return result


def iso(t):
    return t.astimezone(BEIJING).isoformat() if t else None


def expired(row, now):
    return row.status == "ACTIVE" and now >= row.cutoff


def cutoff_end(row):
    return max(row.started_at, row.cutoff)


def public_log(row, src, now):
    stopped = expired(row, now)
    return {
        "id": row.pk, "version": row.version, "source": src,
        "temporary": row.temporary, "employee_id": row.employee_id,
        "employee_name": row.employee.name if row.employee_id else "品检机",
        "process": row.process, "started_at": iso(row.started_at),
        "ended_at": iso(cutoff_end(row) if stopped else row.ended_at),
        "status": "PAUSED" if stopped else row.status,
        "effective_seconds": row.elapsed(now), "overtime": row.overtime,
        "auto_paused": stopped or row.auto_paused, "notes": row.notes,
        "pack_count": row.pack_count, "pieces_per_pack_snapshot": row.pieces_per_pack_snapshot,
        "output_pieces": row.output_pieces,
    }


def log_query():
    return WorkLog.objects.select_related("employee", "order", "product", "run", "return_case", "piece_return")


def source_for_log(row, items):
    src = items.get(row.source_key)
    if (src and src["product_id"] == row.product_id and src["customer"] == row.customer
            and src["order_id"] == row.order_id):
        return src
    # Keep the original clock recoverable, without exposing any changed order,
    # its totals or its new customer, or adding the stale key to the live queue.
    return {
        "key": row.source_key, "archived": True, "group": "PRODUCT", "queue": False,
        "customer": row.customer, "product_id": row.product_id, "order_id": row.order_id,
        "run_id": row.run_id, "return_id": row.return_case_id, "piece_return_id": row.piece_return_id,
        "order_no": "", "item_no": "", "return_no": "", "specification": f"原产品 #{row.product_id}",
        "material": "", "photo": "", "mode": "UNSET", "whole_mold": "UNKNOWN",
        "completed_at": None, "pieces": None, "molds": None, "combined": False,
        "pieces_per_pack": None,
        "stage": Stage.DONE, "version": 0,
    }


def board(manager):
    now = timezone.now()
    items = sources_by_key()
    rows = log_query()
    if not manager:
        rows = rows.exclude(status="VOID").exclude(process="MACHINE")
    data, machines = [], set()
    seen, continued = set(), set()
    for row in rows:
        src = source_for_log(row, items)
        record = public_log(row, src, now)
        # Newest start first (then newest id). Compare exact assignments, not
        # specifications. Use the displayed status so shift cutoffs work on GET.
        status = record["status"]
        record["pause_pending"] = record["pause_superseded"] = False
        if not row.temporary and status != WorkLog.Status.VOID:
            key = (row.employee_id, row.source_key, row.process)
            if status == WorkLog.Status.PAUSED:
                record["pause_pending"] = (
                    key not in seen and not src.get("archived") and src["stage"] not in (Stage.DONE, Stage.SKIP)
                )
                record["pause_superseded"] = key in continued
            elif status in (WorkLog.Status.ACTIVE, WorkLog.Status.DONE):
                continued.add(key)
            seen.add(key)

        # The machine queue is per source and a void still takes it off that queue.
        record["machine_pending"] = False
        if row.process == WorkLog.Process.MACHINE and not row.temporary:
            record["machine_pending"] = (
                row.source_key not in machines and src["stage"] == Stage.MACHINE
                and record["status"] == WorkLog.Status.PAUSED and not src.get("archived")
            )
            machines.add(row.source_key)
        data.append(record)
    employees = [
        {"id": employee.pk, "name": employee.name, "employee_no": employee.employee_no,
         "work_end_time": employee.work_schedule()[1].strftime("%H:%M")}
        for employee in staff().only(
            "id", "name", "employee_no", "work_start_time", "work_end_time", "lunch_start_time", "lunch_end_time",
        )
    ]
    return {"now": iso(now), "sources": list(items.values()), "logs": data,
            "employees": employees}
