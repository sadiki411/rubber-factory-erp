"""Read models for the shared tablet. A GET never starts, stops or creates work."""
from django.utils import timezone

from quality.models import QualityEmployee
from .models import BEIJING, SourceState, Stage, WorkLog
from .sources import catalog


def staff():
    return QualityEmployee.objects.filter(is_active=True).exclude(role="PRODUCTION")


def default_stage(src):
    if src["group"] in ("PRODUCT", "RETURN"):
        return Stage.MANUAL
    if src["whole_mold"] != "NOT_REQUIRED":
        return Stage.WHOLE
    return Stage.CHOOSE if src["mode"] == "UNSET" else Stage(src["mode"])


def sources_by_key():
    decisions = {s.key: s for s in SourceState.objects.all()}
    result = {}
    for row in catalog():
        state = decisions.get(row["key"])
        row.update(stage=state.stage if state else default_stage(row),
                   version=state.version if state else 0)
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
        "stage": Stage.DONE, "version": 0,
    }


def board(manager):
    now = timezone.now()
    items = sources_by_key()
    rows = log_query()
    if not manager:
        rows = rows.exclude(status="VOID").exclude(process="MACHINE")
    data = [public_log(row, source_for_log(row, items), now) for row in rows]
    return {"now": iso(now), "sources": list(items.values()), "logs": data,
            "employees": list(staff().values("id", "name", "employee_no"))}
