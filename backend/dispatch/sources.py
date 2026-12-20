"""Read-only, identity-based choices for dispatch and later corrections."""
from collections import defaultdict

from django.db.models import BigIntegerField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from flowcards.models import StandardRevision
from flowcards.preparation import applicable_standards
from orders import customer_inspection
from orders.identities import order_customer_key
from orders.models import ProductSpecification
from production.models import ProductionDailyLog, ProductionRun, ProductionRunOrder
from quality.models import (
    QualityOrder, QualityReturnAllocation, QualityReworkCase, QualityShipmentLine, ReturnRework,
)
from quality.services import PENDING_RETURN_STATUSES


CUSTOMERS = {"翔邦": "A", "华橡": "B", "艾斯霖": "C"}


def _explicit(value):
    label = (value or "").strip().upper()
    return "B" if label == "B" else CUSTOMERS.get(label)


def customer_for(order):
    # Keep the broader dispatch scope local. Never enable automatic allocation
    # of new customers in the order, warehouse or shipment applications.
    original = CUSTOMERS.get(order_customer_key(order))
    labels = {_explicit(order.source_system), _explicit(order.customer_code)} - {None}
    if "B" in labels:
        imported = any(batch and batch.source_type in ("FACTORY_WORK_CONTACT", "PURCHASE_ORDER_IMAGES")
                       for batch in (order.source_batch, order.last_source_batch))
        return "B" if not imported and labels == {"B"} else None
    if any("华橡" in (v or "") for v in (order.source_system, order.customer_code)):
        return None
    return original if not labels or labels == {original} else None


def orders_with_identity(*extra_fields):
    return QualityOrder.objects.select_related("source_batch", "last_source_batch").only(
        "id", "order_no", "item_no", "specification", "material", "customer_code",
        "product_specification_id", "source_system", "status", "source_batch__source_type",
        "last_source_batch__source_type", "due_date", *extra_fields,
    )


def _whole_mold(standards, product, order, run, snapshots):
    choices = standards.get(product.pk, [])
    if not order or not choices:
        return "UNKNOWN"
    inspections = {order.pk: snapshots[order.pk]} if order.pk in snapshots else {}
    active = applicable_standards(product, run, [order], inspections, candidates=choices)
    # Same priority as card preparation. Conflicting candidates need a decision.
    adopted = [s for s in active if s.snapshot.get("customer_reference")]
    selected = adopted[0] if len(adopted) == 1 else active[0] if len(active) == 1 else None
    return selected.whole_mold if selected and selected.whole_mold in ("REQUIRED", "NOT_REQUIRED") else "UNKNOWN"


def _runs(orders):
    from .models import SourceState, WorkLog

    # Keep the precise original run accessible when its order is subsequently closed.
    used = set(WorkLog.objects.filter(run_id__isnull=False).values_list("run_id", flat=True))
    for key in SourceState.objects.filter(key__startswith="run:").values_list("key", flat=True):
        if key.split(":")[1].isdigit():
            used.add(int(key.split(":")[1]))
    open_ids = [o.pk for o in orders.values() if o.status == QualityOrder.Status.OPEN]
    runs = list(ProductionRun.objects.filter(
        Q(order_id__in=open_ids) | Q(order_links__order_id__in=open_ids) | Q(pk__in=used),
        status__in=["COMPLETED", "RUNNING", "PAUSED_ON_MACHINE", "PAUSED_UNLOADED"],
    ).only("id", "status", "unloaded_at", "order_id", "mold_id", "station_id",
           "product_specification_id").distinct().order_by("-unloaded_at", "-id"))
    run_ids = [r.pk for r in runs]
    linked = defaultdict(list)
    for rid, oid in ProductionRunOrder.objects.filter(run_id__in=run_ids).values_list("run_id", "order_id"):
        linked[rid].append(oid)
    quantities = {r["run_id"]: r for r in ProductionDailyLog.objects.filter(
        run_id__in=run_ids, is_cancelled=False,
    ).order_by().values("run_id").annotate(
        molds=Sum("produced_mold_count"),
        pieces=Sum(F("produced_mold_count") * Coalesce(
            NullIf(F("cavities_snapshot"), Value(0)), F("run__cavities")
        ), output_field=BigIntegerField()),
    )}
    for run in runs:
        ids = linked[run.pk] or [run.order_id]
        if any(oid not in orders for oid in ids):
            continue  # Do not expose totals that include out-of-scope orders.
        if len({(customer_for(orders[oid]), orders[oid].product_specification_id) for oid in ids}) != 1:
            continue
        qty = quantities.get(run.pk, {})
        for oid in ids:
            order = orders[oid]
            if run.product_specification_id and run.product_specification_id != order.product_specification_id:
                continue
            done = run.status == "COMPLETED"
            yield dict(
                order=order, run=run, key=f"run:{run.pk}:{oid}", group="DONE" if done else "LIVE",
                queue=order.status == "OPEN", combined=len(ids) > 1,
                completed_at=timezone.localtime(run.unloaded_at).isoformat() if done and run.unloaded_at else None,
                molds=qty.get("molds"), pieces=qty.get("pieces"),
            )


def _return_shares(cases, rows):
    """Prefer immutable shares. A legacy line may span several fulfilment orders."""
    facts = defaultdict(list)
    legacy_lines, legacy_batches = set(), set()
    for cid, lid, oid, pieces in QualityReturnAllocation.objects.filter(case__in=cases).values_list(
        "case_id", "shipment_line_id", "shipment_order_allocation__order_id", "piece_quantity",
    ):
        facts[cid].append((lid, oid, pieces))
        if oid is None:
            legacy_lines.add(lid)
    for row in rows:
        if not facts[row["id"]]:
            lid = row["shipment_line_id"]
            facts[row["id"]].append((lid, None, row["affected_quantity"]))
            if lid:
                legacy_lines.add(lid)
            else:
                legacy_batches.add(row["shipment_batch_id"])
    lines, batches = defaultdict(set), defaultdict(set)
    for lid, bid, share, direct, card in QualityShipmentLine.objects.filter(
        Q(id__in=legacy_lines) | Q(batch_id__in=legacy_batches),
    ).values_list("id", "batch_id", "order_allocations__order_id", "order_id", "process_card__order_id"):
        linked = {share} if share else {direct, card} - {None}
        lines[lid].update(linked)
        batches[bid].update(linked)
    for row in rows:
        shares, unresolved = defaultdict(int), set()
        for lid, oid, pieces in facts[row["id"]]:
            if not oid:
                ids = lines[lid] if lid else batches[row["shipment_batch_id"]]
                if not ids:
                    ids = {row["process_card__order_id"], row["shipment_batch__order_id"]} - {None}
                if len(ids) == 1:
                    oid = next(iter(ids))
                else:
                    unresolved.update(ids)
            if pieces is None:
                shares[oid] = None
            else:
                shares[oid] += pieces
        yield row, shares, unresolved


def _returns(orders, products):
    # Retain closed cases for explicit late linking. Never bind by matching text or date.
    cases = QualityReworkCase.objects.filter(origin="CUSTOMER_RETURN").exclude(status="CANCELLED")
    rows = list(cases.order_by("-opened_on", "-id").values(
        "id", "status", "case_no", "affected_quantity", "reshipment_batch_id", "shipment_line_id",
        "shipment_batch_id", "process_card__order_id", "shipment_batch__order_id",
        "shipment_batch__customer", "shipment_batch__supplement__issue__product_id",
        "shipment_batch__product_specification_id", "shipment_line__product_specification_id",
    ))
    for row, shares, unresolved in _return_shares(cases, rows):
        batch_customer = row["shipment_batch__customer"] or ""
        explicit = _explicit(batch_customer)
        case_id = row["id"]
        for oid, pieces in shares.items():
            order = orders.get(oid)
            customer, product = None, None
            if oid and not order:
                continue
            if not oid:
                # Without an exact share, keep only the common customer and product.
                # Do not count the whole physical return against the line's first order.
                if unresolved:
                    if not unresolved.issubset(orders):
                        continue
                    identities = {(customer_for(orders[i]), orders[i].product_specification_id) for i in unresolved}
                    if len(identities) != 1:
                        continue
                    customer, pid = identities.pop()
                    product = products[pid]
                elif explicit:
                    customer = explicit
                    pids = {row["shipment_batch__supplement__issue__product_id"],
                            row["shipment_batch__product_specification_id"],
                            row["shipment_line__product_specification_id"]} - {None}
                    if len(pids) == 1:
                        product = products.get(pids.pop())
                if not product:
                    continue
            if explicit and explicit != (customer_for(order) if order else customer):
                continue
            yield dict(
                order=order, product=product, customer=customer,
                key=f"return:{case_id}:{oid or 0}", group="RETURN",
                queue=row["status"] in PENDING_RETURN_STATUSES and not row["reshipment_batch_id"],
                return_id=case_id, return_no=row["case_no"], pieces=pieces, combined=bool(oid and len(shares) > 1),
            )
    for row in ReturnRework.objects.filter(shipment__order_id__in=orders).order_by("-rework_date", "-id").values(
        "id", "shipment__order_id", "shipment__shipment_no", "status", "returned_quantity",
    ):
        oid = row["shipment__order_id"]
        yield dict(
            order=orders[oid], key=f"piece:{row['id']}:{oid}", group="RETURN",
            queue=row["status"] in ("PENDING", "PROCESSING"), piece_return_id=row["id"],
            return_no=f"退回#{row['id']} / {row['shipment__shipment_no']}", pieces=row["returned_quantity"],
        )


def catalog():
    """Publish only fields needed by the tablet. No financial, staff or shipment payloads."""
    products = ProductSpecification.objects.filter(is_active=True).only(
        "id", "customer_product_no", "specification", "material", "main_image", "default_inspection_mode",
        "pieces_per_pack",
    ).in_bulk()
    orders = {o.pk: o for o in orders_with_identity().exclude(status="CANCELLED").filter(
        product_specification_id__in=products,
    ).order_by("due_date", "id") if customer_for(o)}
    product_choices = {(o.product_specification_id, customer_for(o)) for o in orders.values()}
    # B may have no ERP order. These are choices for an explicit, unlinked
    # clock only, never an assertion that a product or an order belongs to B.
    product_choices.update((pid, "B") for pid in products)
    standards = defaultdict(list)
    for revision in StandardRevision.objects.filter(status="ACTIVE", product_id__in=products).order_by("-version"):
        standards[revision.product_id].append(revision)
        if not revision.applicable_order_id and revision.customer_key in CUSTOMERS:
            product_choices.add((revision.product_id, CUSTOMERS[revision.customer_key]))
    # Load the original import data only for standards that need a customer
    # inspection snapshot. The public catalogue never carries the source form.
    need_snapshot = {
        pid for pid, versions in standards.items()
        if any(s.customer_key or s.snapshot.get("customer_reference")
               or s.snapshot.get("applicability", {}).get("customer_product_no") for s in versions)
    }
    snapshot_ids = [o.pk for o in orders.values()
                    if o.product_specification_id in need_snapshot and customer_for(o) == "A"]
    snapshots = customer_inspection.get_order_snapshots(
        orders_with_identity("raw_data").filter(pk__in=snapshot_ids)
    )
    rows = []
    whole = {}

    def add(*, order=None, product=None, customer=None, run=None, **values):
        if order:
            product, customer = products[order.product_specification_id], customer_for(order)
        scope = (getattr(order, "pk", None), getattr(run, "pk", None))
        if scope not in whole:
            whole[scope] = _whole_mold(standards, product, order, run, snapshots)
        rows.append({
            "customer": customer, "product_id": product.pk, "order_id": scope[0], "run_id": scope[1],
            "return_id": None, "piece_return_id": None, "return_no": "",
            "order_no": order.order_no if order else "", "item_no": order.item_no if order else "",
            "specification": product.specification, "material": product.material,
            "pieces_per_pack": product.pieces_per_pack,
            "photo": product.main_image.url if product.main_image else "", "mode": product.default_inspection_mode,
            "whole_mold": whole[scope], "molds": None, "pieces": None, "completed_at": None,
            "combined": False, **values,
        })

    with_runs = set()
    for row in _runs(orders):
        with_runs.add(row["order"].pk)
        add(**row)
    for o in orders.values():
        add(order=o, key=f"order:{o.pk}", group="LIVE", queue=o.status == "OPEN" and o.pk not in with_runs)
    for row in _returns(orders, products):
        if not row["order"]:
            product_choices.add((row["product"].pk, row["customer"]))
        add(**row)
    for pid, customer in sorted(product_choices):
        add(product=products[pid], customer=customer, key=f"product:{pid}:{customer}", group="PRODUCT", queue=False)
    return rows
