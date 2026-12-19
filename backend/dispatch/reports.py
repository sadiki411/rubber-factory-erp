"""Management-only dispatch measurements derived from existing fulfilment facts."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.utils import timezone

from orders.yields import order_yields
from quality.models import QualityShipment, QualityShipmentLine
from quality.services import delivered_quantities_by_order

from .models import WorkLog
from .sources import customer_for, orders_with_identity


def _attributed_output(shares):
    """Use one explicit inspector only. No inference from a name or shift."""
    sources = defaultdict(set)
    for _, kind, source_id in shares:
        sources[kind].add(source_id)
    owners = defaultdict(set)
    for kind, model, prefix in (
        ("PIECES", QualityShipment, ""), ("WEIGHTED", QualityShipmentLine, "batch__"),
    ):
        for source_id, primary, participant in model.objects.filter(pk__in=sources[kind]).order_by().values_list(
            "id", prefix + "inspector_id", prefix + "inspectors__id",
        ):
            owners[kind, source_id].update(pk for pk in (primary, participant) if pk)
    quantities = defaultdict(int)
    for (order_id, kind, source_id), pieces in shares.items():
        people = owners[kind, source_id]
        if len(people) == 1:
            quantities[order_id, next(iter(people))] += pieces
    return quantities


def _metric(log, *, by_order=False, by_employee=False):
    order = log.order if by_order else None
    worker = log.employee if by_employee else None
    return {
        "customer": log.customer, "product_id": log.product_id,
        "specification": log.product.specification, "material": log.product.material,
        "order_id": order.pk if order else None, "order_no": order.order_no if order else "",
        "item_no": order.item_no if order else "", "employee_id": worker.pk if worker else None,
        "employee_name": worker.name if worker else "", "employee_no": worker.employee_no if worker else "",
        "seconds": dict.fromkeys(WorkLog.Process.values, 0), "total_seconds": 0,
        "output": None, "per_hour": None, "note": "", "yield_percent": None, "combined": False,
    }


def _calculate(row, amount, basis):
    row["output"] = amount
    if not row["total_seconds"]:
        basis += " · 有效工时未登记"
    if amount is None:
        basis += " · 可计产出未登记"
    elif amount == 0:
        basis += " · 暂无净产出"
    elif row["total_seconds"]:
        rate = Decimal(amount) * 3600 / row["total_seconds"]
        row["per_hour"] = float(rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    row["note"] = basis


def build_report(records):
    """Whole-order lifetime. Never divide all-time shipments by a date-filtered shift."""
    now = timezone.now()
    logs = [r for r in records if r.status != WorkLog.Status.VOID and r.customer in ("A", "C")]
    ids = {r.order_id for r in logs if r.order_id}
    orders = {o.pk: o for o in orders_with_identity().filter(pk__in=ids).exclude(status="CANCELLED")
              if customer_for(o)}
    by_order, manual, machine = {}, {}, {}
    manual_orders, machine_orders = defaultdict(set), defaultdict(set)
    processes = defaultdict(set)
    for log in logs:
        oid, pid = log.order_id, log.product_id
        if oid and (oid not in orders or orders[oid].product_specification_id != pid
                    or customer_for(orders[oid]) != log.customer):
            continue
        elapsed = log.elapsed(now)
        if oid:
            processes[oid].add(log.process)
        key = (log.customer, pid, oid)
        if key not in by_order:
            by_order[key] = _metric(log, by_order=True)
        row = by_order[key]
        row["seconds"][log.process] += elapsed
        if log.process == WorkLog.Process.MACHINE:
            mp = (log.customer, pid)
            if mp not in machine:
                machine[mp] = _metric(log)
            machine_orders[mp].add(oid)
            machine[mp]["seconds"]["MACHINE"] += elapsed
            machine[mp]["total_seconds"] += elapsed
        else:
            row["total_seconds"] += elapsed
            if log.customer == "A":
                ep = (log.employee_id, pid)
                if ep not in manual:
                    manual[ep] = _metric(log, by_employee=True)
                manual_orders[ep].add(oid)
                manual[ep]["seconds"][log.process] += elapsed
                manual[ep]["total_seconds"] += elapsed

    shares = {}
    net = delivered_quantities_by_order(processes, attributed_shipments=shares)
    has_shipment = {oid for oid, _, _ in shares}
    attributed = _attributed_output(shares)
    yields = order_yields(processes, delivered=net)
    # OR-04 is an explicit production group, not a licence to transfer its
    # yield between customers or combine now-unrelated product archives.
    extra = {oid for data in yields.values() for oid in data["order_ids"]} - orders.keys()
    orders.update({o.pk: o for o in orders_with_identity().filter(pk__in=extra)})
    for (_, _, oid), row in by_order.items():
        if oid is None:
            row["note"] = "产品工时 · 未关联订单"
            continue
        data = yields[oid]
        row["combined"] = data["combined"]
        compatible_group = all(
            i in orders and customer_for(orders[i]) == row["customer"]
            and orders[i].product_specification_id == row["product_id"]
            for i in data["order_ids"]
        )
        if compatible_group:
            row["yield_percent"] = data["yield_percent"]
        if row["customer"] == "A":
            row["output"] = net[oid] if oid in has_shipment else None
            row["note"] = "本项次净交付 · 个人时效另列"
        elif "MACHINE" in processes[oid]:
            row["note"] = "含机检 · 不把整单出货分给人工"
        elif data["combined"] and (not compatible_group or data["remaining_quantity"]):
            row["note"] = "剩余合格件按合并组记录 · 不拆单计算团队时效"
        else:
            # Inventory receipts have no durable order FK. The OR-04 remaining
            # quantity is the explicit order fact, not a same-spec stock balance.
            amount = None
            if oid in has_shipment or data["remaining_recorded"]:
                amount = net[oid] + data["remaining_quantity"]
            shipped = net[oid] if oid in has_shipment else "未登记"
            remaining = data["remaining_quantity"] if data["remaining_recorded"] else "未填按 0"
            _calculate(row, amount, f"团队 · 净交付 {shipped} + 订单剩余合格 {remaining}")
        if not compatible_group:
            row["note"] += " · 合并组客户或产品不一致，良率待核"
        elif data["scope_changed"] or data["source_changed"]:
            row["note"] += " · 良率来源变动待核"
        elif data["over_100"]:
            row["note"] += " · 良率超过 100%，请核对"

    mixed = {oid for oid, stages in processes.items() if {"CHECK", "MACHINE"} <= stages}
    for key, row in manual.items():
        employee_id, _ = key
        order_ids = manual_orders[key]
        if mixed & order_ids:
            row["note"] = "同项次有人工初检和机检 · 产出归属待核"
            continue
        counts = [attributed[oid, employee_id] for oid in order_ids
                  if oid and "MACHINE" not in processes[oid] and (oid, employee_id) in attributed]
        _calculate(row, sum(counts) if counts else None, "仅本人明确归属的净交付 · 多人出货不均摊")
        if None in order_ids:
            row["note"] += " · 含未关联订单的工时"
        if any("MACHINE" in processes[i] for i in order_ids if i):
            row["note"] += " · 含机检项次的人工工时，机检产出另列"
    for key, row in machine.items():
        order_ids = machine_orders[key]
        if mixed & order_ids:
            row["note"] = "同项次有人工初检和机检 · 产出归属待核"
            continue
        counts = [net[oid] for oid in order_ids if oid in has_shipment]
        _calculate(row, sum(counts) if counts else None, "机检项次净交付 ÷ 机检工时")
    return {"orders": list(by_order.values()), "manual": list(manual.values()), "machine": list(machine.values())}
