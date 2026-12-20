"""Human-readable projection of dispatch events. The saved evidence stays intact."""
from collections import Counter
from typing import NamedTuple

from orders.models import ProductSpecification
from quality.models import QualityEmployee, QualityReworkCase, ReturnRework

from .board import iso
from .sources import customer_for, orders_with_identity


class Reference(NamedTuple):
    kind: str = ""
    order: int | None = None
    product: int | None = None
    returned: int | None = None
    piece: int | None = None
    customer: str = ""


def _reference(data, key=""):
    # Route events hold just a source key. Time edits also hold the exact
    # foreign keys on each side. Never follow the work log's *current* source.
    parts = (data.get("source_key") or key).split(":")
    kind = parts[0]
    product, order = data.get("product_id"), data.get("order_id")
    returned, piece = data.get("return_id"), data.get("piece_return_id")
    customer = ""
    if len(parts) == 3 and kind == "product" and parts[1].isdigit() and parts[2] in ("A", "B", "C"):
        product, customer = product or int(parts[1]), parts[2]
    elif ((kind == "order" and len(parts) == 2)
          or (kind in ("run", "return", "piece") and len(parts) == 3)) and all(p.isdigit() for p in parts[1:]):
        order = order or int(parts[-1]) or None
        if kind == "return":
            returned = returned or int(parts[1])
        elif kind == "piece":
            piece = piece or int(parts[1])
    return Reference(kind, order, product, returned, piece, customer)


def _source_labels(refs):
    """Resolve archived and active sources in batches, without matching by text."""
    orders = {o.pk: o for o in orders_with_identity().filter(pk__in={r.order for r in refs if r.order})}
    cases = {pk: (no, pid) for pk, no, pid in QualityReworkCase.objects.filter(
        pk__in={r.returned for r in refs if r.returned},
    ).values_list("pk", "case_no", "shipment_batch__product_specification_id")}
    pieces = {pk: (no, date) for pk, no, date in ReturnRework.objects.filter(
        pk__in={r.piece for r in refs if r.piece},
    ).values_list("pk", "shipment__shipment_no", "rework_date")}
    pids = {r.product for r in refs if r.product} | {pid for _, pid in cases.values() if pid}
    products = ProductSpecification.objects.only("specification", "material").in_bulk(pids)

    def label(ref):
        order = orders.get(ref.order)
        if order and not customer_for(order):
            return "原订单客户待核"
        customer = customer_for(order) if order else ref.customer
        parts = [{"A": "翔邦", "B": "华橡", "C": "艾斯霖"}.get(customer)]
        case_no, pid = cases.get(ref.returned, (None, None))
        if ref.returned:
            parts.append(f"退货单 {case_no}" if case_no else "原退货单待核")
        elif ref.piece:
            no, date = pieces.get(ref.piece, (None, None))
            parts.append(f"件数退货 {date:%m-%d} · 出货单 {no}" if no else "原件数退货待核")
        elif ref.kind == "run":
            parts.append("生产任务")
        elif ref.kind == "product":
            parts.append("无单派工" if customer == "B" else "临时返工")
        if order:
            parts.append(f"订单 {order.order_no}" + (f" / 项次 {order.item_no}" if order.item_no else ""))
        elif ref.order:
            parts.append("原订单待核")
        product = products.get(ref.product or pid) if ref.product or pid else order
        if product:
            parts.append(" / ".join(filter(None, [product.specification, product.material])))
        elif ref.product:
            parts.append("原产品待核")
        return " · ".join(filter(None, parts)) or "原任务待核"

    return {ref: label(ref) for ref in refs}


def audit_rows(events):
    events = list(events)
    states = [state for event in events for state in (event.before, event.after)]
    ids = {state["employee_id"] for state in states if state.get("employee_id")}
    staff = list(QualityEmployee.objects.filter(pk__in=ids).values_list("pk", "name", "employee_no"))
    names = Counter(name for _, name, _ in staff)
    people = {pk: f"{name}（{number}）" if names[name] > 1 and number else name for pk, name, number in staff}
    refs = {_reference(state) for state in states if state.get("source_key")}
    headings = [_reference(e.after, e.source_key) for e in events]
    labels = _source_labels(refs.union(headings))

    def project(state):
        result = {field: state[field] for field in (
            "process", "stage", "status", "started_at", "ended_at", "overtime", "notes", "auto_paused",
            "pack_count", "pieces_per_pack_snapshot", "output_pieces",
        ) if field in state}
        if state.get("source_key"):
            result["source_label"] = labels[_reference(state)]
        if state.get("employee_id"):
            result["employee_name"] = people.get(state["employee_id"], "原员工待核")
        return result

    return [{
        "at": iso(e.at), "actor": e.actor.get_full_name() or "操作员未设姓名",
        "action": e.action, "source_label": labels[ref],
        "before": project(e.before), "after": project(e.after),
    } for e, ref in zip(events, headings)]
