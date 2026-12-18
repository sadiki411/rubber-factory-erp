from __future__ import annotations

import time
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable

from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import Exists, Max, OuterRef, Prefetch, Q, Subquery, Sum
from django.utils import timezone
from orders.identities import can_auto_allocate_orders

from .models import (
    DefectReason,
    ProcessCard,
    ProcessCardUnitBinding,
    QualityEmployee,
    QualityOrder,
    QualityReworkCase,
    QualityReturnAllocation,
    QualityShipment,
    QualityShipmentBatch,
    QualityShipmentLine,
    QualityShipmentOrderAllocation,
    ShipmentSupplementDeliveryAdjustment,
)


PENDING_RETURN_STATUSES = (
    QualityReworkCase.Status.OPEN,
    QualityReworkCase.Status.PROCESSING,
    QualityReworkCase.Status.WAITING_REINSPECTION,
    QualityReworkCase.Status.WAITING_REWORK,
)


def is_sqlite_lock_error(exc):
    return connection.vendor == 'sqlite' and any(
        marker in str(exc).lower() for marker in ('database is locked', 'table is locked')
    )


def shipment_reporting_lines():
    """Load reporting facts without a forward-FK OR per physical card.

    Forward-FK prefetch on large periods can exceed SQLite's expression-depth
    limit. Join those single-valued relations and prefetch only reverse sets.
    """
    return QualityShipmentLine.objects.select_related(
        "order", "process_card__order", "process_card__product_specification",
    ).prefetch_related(Prefetch(
        "order_allocations",
        queryset=QualityShipmentOrderAllocation.objects.select_related("order"),
        to_attr="report_order_allocations",
    ))


def return_reporting_allocations():
    return QualityReturnAllocation.objects.select_related(
        "shipment_line__order", "shipment_line__process_card__order",
        "shipment_order_allocation__order",
    )


def reporting_related_rows(instance, relation):
    """Read reporting lists directly, falling back for ordinary business rows."""
    cached = getattr(instance, f"report_{relation}", None)
    if cached is not None:
        return cached
    manager = getattr(instance, relation, None)
    return list(manager.all()) if manager is not None else []


def shipment_card_references(batch, *, lines=None):
    """Trace stored card identities, including returns after a binding moved.

    These are group-level references, never inferred from product text and
    never multiplied into quantities. Historical returns keep the old source.
    """
    lines = lines if lines is not None else reporting_related_rows(batch, "lines")
    result = {line.pk: [] for line in lines}
    for line in lines:
        if line.process_card_id:
            result[line.pk].append({"id": line.process_card_id, "card_no": line.process_card.card_no, "source": "LINE"})
    groups = shipment_return_groups(batch, lines=lines)
    stored = [(binding.process_card, binding.shipment_unit_no, "CURRENT_BINDING")
        for binding in reporting_related_rows(batch, "process_card_bindings")]
    stored += [(case.process_card, case.shipment_unit_no, "RETURN_HISTORY")
        for case in reporting_related_rows(batch, "rework_cases") if case.process_card_id]
    for card, unit_no, source in stored:
        if unit_no is None:
            continue
        group = next((group for group in groups if group["first_unit_no"] <= unit_no <= group["last_unit_no"]), None)
        if group is None:
            continue
        for line in group["lines"]:
            if not any(ref["id"] == card.pk for ref in result[line.pk]):
                result[line.pk].append({"id": card.pk, "card_no": card.card_no, "shipment_unit_no": unit_no, "source": source})
    return result


def shipment_inspectors(batch: QualityShipmentBatch | None) -> list[QualityEmployee]:
    """Return the inspectors recorded on the source shipment in stable order.

    ``inspector`` is the legacy/primary column while ``inspectors`` is the
    newer multi-person relation.  Old rows can have either one populated, so
    every return path must use the same merged view instead of reading only
    one of the two fields.
    """

    if batch is None:
        return []
    people = list(reporting_related_rows(batch, "inspectors"))
    if batch.inspector_id:
        primary = batch.inspector
        people = [primary, *[person for person in people if person.pk != primary.pk]]
    unique: list[QualityEmployee] = []
    seen: set[int] = set()
    for person in people:
        if person.pk not in seen:
            seen.add(person.pk)
            unique.append(person)
    return unique


def set_return_case_inspectors(
    case: QualityReworkCase,
    source_batch: QualityShipmentBatch | None,
    *,
    fallback: Iterable[QualityEmployee] = (),
) -> list[QualityEmployee]:
    """Freeze the source shipment's inspectors onto a return case.

    A return must inherit responsibility from its corresponding shipment.  A
    manually entered inspector is only a fallback for shipments whose
    inspector was genuinely missing at the time of return registration.
    """

    source_people = shipment_inspectors(source_batch)
    fallback_people = list(fallback)
    people = source_people or fallback_people
    if not people and case.responsible_inspector_id:
        people = [case.responsible_inspector]
    if people:
        if case.responsible_inspector_id != people[0].pk:
            case.responsible_inspector = people[0]
            case.save(update_fields=["responsible_inspector", "updated_at"])
        # The create path has already validated this exact primary person.
        # Saving an unchanged FK re-ran full_clean and card status reads for
        # every card. Keep the M2M snapshot, but not a redundant model save.
        case.inspectors.set(people)
    return people


def legacy_reason_category(reason: DefectReason | None) -> str:
    if reason is None:
        return "OTHER"
    return {
        "STICKING": "STICKING",
        "DIMENSION": "DIMENSION",
        "MATERIAL": "MATERIAL",
        "MIXED": "MIXED",
        "PACKAGING": "PACKAGING",
    }.get(reason.code, "APPEARANCE" if reason.code != "OTHER" else "OTHER")


def shipment_line_piece_quantity(line: QualityShipmentLine) -> int:
    """Return the immutable piece count, deriving legacy rows from weight."""

    quantity = line.piece_quantity
    unit = line.unit_weight_g_snapshot or (
        line.process_card.unit_weight_g if line.process_card_id else None
    )
    if quantity is None and unit and line.net_weight_kg:
        quantity = int(
            (
                Decimal(line.net_weight_kg)
                * Decimal("1000")
                / Decimal(unit)
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
    return max(0, int(quantity or 0))


def effective_supplement_adjustments():
    # The physical return of this exact package takes over its release. Do
    # not count the same release twice, including after reshipment or scrap.
    actual_return = QualityReworkCase.objects.filter(
        shipment_batch_id=OuterRef("origin__batch_id"), shipment_unit_no=OuterRef("unit_no"),
        origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
    ).exclude(status=QualityReworkCase.Status.CANCELLED)
    return ShipmentSupplementDeliveryAdjustment.objects.filter(~Exists(actual_return))


def delivered_quantities_by_order(
    order_ids: Iterable[int], *, exclude_batch_id: int | None = None,
    breakdown: dict | None = None, attributed_shipments: dict | None = None,
) -> dict[int, int]:
    """Use one delivery balance for candidates, orders and auto-allocation.

    Confirmed weighted rows and legacy quantity shipments both consume an
    order.  Valid customer returns release the corresponding quantity again;
    draft/void weighted batches and internal rework never affect the balance.
    If requested, also split the exact same net balance by
    (order id, source kind, legacy shipment id or weighted line id).
    """

    ids = {int(value) for value in order_ids if value is not None}
    delivered = {order_id: 0 for order_id in ids}
    if breakdown is not None:
        breakdown.update({order_id: {
            "all_effective_shipments": 0, "effective_returns": 0,
            "recorded_returns": 0, "return_clamp_difference": 0,
            "physical_shipments": 0,
        } for order_id in ids})

    def add_balance(order_id, gross, returned, physical, release=0, *, source_id, kind="WEIGHTED"):
        gross, returned = max(0, int(gross or 0)), max(0, int(returned or 0))
        after_return = max(0, gross - returned)
        release = min(after_return, int(release or 0))
        delivered[order_id] += after_return - release
        if attributed_shipments is not None:
            key = (order_id, kind, source_id)
            attributed_shipments[key] = attributed_shipments.get(key, 0) + after_return - release
        if breakdown is not None:
            row = breakdown[order_id]
            row["all_effective_shipments"] += gross
            row["effective_returns"] += gross - after_return
            if release:
                row["delivery_adjustments"] = row.get("delivery_adjustments", 0) + release
            row["recorded_returns"] += returned
            row["return_clamp_difference"] += max(returned - gross, 0)
            row["physical_shipments"] += physical

    if not ids:
        return delivered

    # Balances need scalar facts, not thousands of full order/card/case model
    # instances and per-instance related managers. Keep the same per-shipment
    # and per-share clamping rules while reading a bounded set of slim rows.
    legacy_shipments = (
        QualityShipment.objects.filter(order_id__in=ids)
        .order_by()
        .values("id", "order_id", "shipped_quantity")
        .annotate(returned=Sum("reworks__returned_quantity"))
    )
    for shipment in legacy_shipments:
        add_balance(shipment["order_id"], shipment["shipped_quantity"], shipment["returned"],
                    int(shipment["shipped_quantity"] or 0), source_id=shipment["id"], kind="PIECES")

    weighted_lines = (
        QualityShipmentLine.objects.filter(
            batch__status=QualityShipmentBatch.Status.CONFIRMED
        )
        .filter(
            Q(order_allocations__order_id__in=ids)
            | Q(order_id__in=ids)
            | Q(process_card__order_id__in=ids)
        )
        .order_by()
        .values(
            "id", "order_id", "piece_quantity", "net_weight_kg",
            "unit_weight_g_snapshot", "process_card__order_id",
            "process_card__unit_weight_g",
        )
        .distinct()
    )
    if exclude_batch_id is not None:
        weighted_lines = weighted_lines.exclude(batch_id=exclude_batch_id)

    lines = list(weighted_lines)
    line_ids = {line["id"] for line in lines}
    if not line_ids:
        return delivered
    allocations_by_line = {}
    allocation_ids = set()
    releases = (effective_supplement_adjustments().filter(allocation_id=OuterRef("pk"))
                .order_by().values("allocation_id").annotate(total=Sum("piece_quantity")).values("total"))
    for allocation in QualityShipmentOrderAllocation.objects.filter(
        shipment_line_id__in=line_ids
    ).annotate(release=Subquery(releases)).order_by().values("id", "shipment_line_id", "order_id", "piece_quantity", "release"):
        allocations_by_line.setdefault(allocation["shipment_line_id"], []).append(allocation)
        allocation_ids.add(allocation["id"])

    cases_by_line = {}
    case_ids = set()
    for case in QualityReworkCase.objects.filter(
        shipment_line_id__in=line_ids
    ).order_by().values(
        "id", "shipment_line_id", "origin", "status",
        "affected_quantity", "affected_weight_kg",
    ):
        cases_by_line.setdefault(case["shipment_line_id"], []).append(case)
        case_ids.add(case["id"])

    returned_by_share = {}
    returned_by_line = {}
    legacy_returned_by_line = {}
    allocated_case_ids = set()
    allocated_case_line_pairs = set()
    # Include all allocations of a directly linked case, not only those on
    # the current line, so the historical "has any allocation" guard remains
    # identical. Share FKs also retain their own immutable return association.
    return_rows = QualityReturnAllocation.objects.filter(
        Q(shipment_line_id__in=line_ids)
        | Q(case_id__in=case_ids)
        | Q(shipment_order_allocation_id__in=allocation_ids)
    ).order_by().values(
        "case_id", "shipment_line_id", "shipment_order_allocation_id",
        "piece_quantity", "case__origin", "case__status",
    )
    for item in return_rows:
        allocated_case_ids.add(item["case_id"])
        allocated_case_line_pairs.add((item["case_id"], item["shipment_line_id"]))
        if (
            item["case__origin"] != QualityReworkCase.Origin.CUSTOMER_RETURN
            or item["case__status"] == QualityReworkCase.Status.CANCELLED
        ):
            continue
        quantity = int(item["piece_quantity"] or 0)
        line_id = item["shipment_line_id"]
        share_id = item["shipment_order_allocation_id"]
        returned_by_line[line_id] = returned_by_line.get(line_id, 0) + quantity
        if share_id is None:
            legacy_returned_by_line[line_id] = legacy_returned_by_line.get(line_id, 0) + quantity
        else:
            returned_by_share[share_id] = returned_by_share.get(share_id, 0) + quantity

    def case_quantity(case, unit):
        if case["affected_quantity"] is not None:
            return int(case["affected_quantity"])
        if case["affected_weight_kg"] is not None and unit:
            return int((
                Decimal(case["affected_weight_kg"]) * Decimal("1000") / Decimal(unit)
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return 0

    for line in lines:
        line_id = line["id"]
        allocations = allocations_by_line.get(line_id, [])
        cases = cases_by_line.get(line_id, [])
        unit = line["unit_weight_g_snapshot"] or line["process_card__unit_weight_g"]
        quantity = line["piece_quantity"]
        if quantity is None and unit and line["net_weight_kg"]:
            quantity = int((
                Decimal(line["net_weight_kg"]) * Decimal("1000") / Decimal(unit)
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        physical_quantity = max(0, int(quantity or 0))
        if allocations:
            # New rows are charged to their immutable fulfilment shares.  Old
            # return rows did not carry a share FK; migration gives their line
            # exactly one share, so that unambiguous legacy quantity can still
            # be released without rewriting history.
            legacy_returned = 0
            if len(allocations) == 1:
                legacy_returned = legacy_returned_by_line.get(line_id, 0)
                for case in cases:
                    if (
                        case["origin"] != QualityReworkCase.Origin.CUSTOMER_RETURN
                        or case["status"] == QualityReworkCase.Status.CANCELLED
                        or case["id"] in allocated_case_ids
                    ):
                        continue
                    legacy_returned += case_quantity(case, unit)
            physical_seen = set()
            for allocation in allocations:
                if allocation["order_id"] not in delivered:
                    continue
                returned = returned_by_share.get(allocation["id"], 0)
                if len(allocations) == 1:
                    returned += legacy_returned
                order_id = allocation["order_id"]
                add_balance(order_id, allocation["piece_quantity"], returned,
                            0 if order_id in physical_seen else physical_quantity, allocation["release"], source_id=line_id)
                physical_seen.add(order_id)
            continue

        # Rolling-upgrade safety: a confirmed line created before the data
        # migration (or restored from an old partial backup) still counts by
        # its historical direct order until it is backfilled.
        order_id = line["order_id"] or line["process_card__order_id"]
        if order_id not in delivered:
            continue
        returned = returned_by_line.get(line_id, 0)
        for case in cases:
            if (
                case["origin"] != QualityReworkCase.Origin.CUSTOMER_RETURN
                or case["status"] == QualityReworkCase.Status.CANCELLED
                or (case["id"], line_id) in allocated_case_line_pairs
            ):
                continue
            returned += case_quantity(case, unit)
        add_balance(order_id, physical_quantity, returned, physical_quantity, source_id=line_id)
    return delivered


def _allocation_order_key(order: QualityOrder):
    return (
        order.due_date is None,
        order.due_date or date.max,
        order.order_date is None,
        order.order_date or date.max,
        order.pk,
    )


def build_order_allocation_plan(
    source_order: QualityOrder,
    requested_quantity: int,
    *,
    lock: bool = False,
) -> dict:
    """Allocate one direct-order shipment without changing the database.

    The source order is filled first.  Excess pieces fill open orders with the
    exact same specification and material.  After every matching order is
    full, any residue returns to the source order and is explicitly allowed to
    exceed its ordered quantity.
    """

    requested = int(requested_quantity or 0)
    if requested < 1:
        raise ValueError("出货数量必须大于0。")
    if source_order.status == QualityOrder.Status.CANCELLED:
        raise ValueError("所选订单已取消，不能再确认出货。")

    specification = str(source_order.specification or "").strip()
    material = str(source_order.material or "").strip()
    matching_query = QualityOrder.objects.none()
    # Empty values are not a product identity.  Treating every blank-material
    # or blank-specification order as interchangeable can cross-allocate
    # unrelated products, so those shipments may only overflow the source.
    if specification and material:
        matching_query = QualityOrder.objects.filter(
            status=QualityOrder.Status.OPEN,
            specification__iexact=specification,
            material__iexact=material,
        ).exclude(pk=source_order.pk)
    matching_ids = list(matching_query.values_list("pk", flat=True))
    all_ids = sorted({source_order.pk, *matching_ids})
    locked_query = QualityOrder.objects.filter(pk__in=all_ids).select_related(
        "product_specification", "source_batch", "last_source_batch"
    )
    if lock:
        locked_query = locked_query.select_for_update()
    # Always acquire locks in primary-key order.  Allocation order is applied
    # afterwards, preventing two simultaneous confirmations from deadlocking.
    orders_by_id = {
        order.pk: order for order in locked_query.order_by("pk")
    }
    source = orders_by_id[source_order.pk]
    if source.status == QualityOrder.Status.CANCELLED:
        raise ValueError("所选订单已取消，不能再确认出货。")
    locked_specification = str(source.specification or "").strip().casefold()
    locked_material = str(source.material or "").strip().casefold()
    # ``matching_ids`` is intentionally read before acquiring the stable lock
    # set.  Re-check every business predicate on the locked rows: an operator
    # may complete/cancel or edit a candidate while this confirmation waits.
    # A stale row must never receive an automatic allocation.
    candidates = sorted(
        (
            orders_by_id[order_id]
            for order_id in matching_ids
            if locked_specification
            and locked_material
            and order_id in orders_by_id
            and orders_by_id[order_id].status == QualityOrder.Status.OPEN
            and str(orders_by_id[order_id].specification or "").strip().casefold()
            == locked_specification
            and str(orders_by_id[order_id].material or "").strip().casefold()
            == locked_material
            and can_auto_allocate_orders(source, orders_by_id[order_id])
        ),
        key=_allocation_order_key,
    )
    delivered = delivered_quantities_by_order(all_ids)

    allocations: list[dict] = []
    source_remaining = (
        max(0, int(source.order_quantity or 0) - delivered.get(source.pk, 0))
        if source.status == QualityOrder.Status.OPEN
        else 0
    )
    source_base = min(requested, source_remaining)
    if source_base:
        allocations.append(
            {
                "order": source,
                "remaining_before": source_remaining,
                "allocated_quantity": source_base,
                "remaining_after": source_remaining - source_base,
                "is_source": True,
                "is_overflow": False,
            }
        )

    unallocated = requested - source_base
    matching_allocated = 0
    for order in candidates:
        if unallocated <= 0:
            break
        remaining = max(
            0, int(order.order_quantity or 0) - delivered.get(order.pk, 0)
        )
        if remaining <= 0:
            continue
        quantity = min(unallocated, remaining)
        allocations.append(
            {
                "order": order,
                "remaining_before": remaining,
                "allocated_quantity": quantity,
                "remaining_after": remaining - quantity,
                "is_source": False,
                "is_overflow": False,
            }
        )
        matching_allocated += quantity
        unallocated -= quantity

    overflow_quantity = unallocated
    if overflow_quantity:
        # Keep overflow as its own final segment.  The same physical line can
        # legitimately be source -> matching order(s) -> source overflow; a
        # merged source row would lose the package/order boundary ordering.
        allocations.append(
            {
                "order": source,
                "remaining_before": 0,
                "allocated_quantity": overflow_quantity,
                "remaining_after": 0,
                "is_source": True,
                "is_overflow": True,
            }
        )

    return {
        "source_order": source,
        "requested_quantity": requested,
        "specification": source.specification,
        "material": source.material,
        "allocations": allocations,
        "matching_allocated_quantity": matching_allocated,
        "overflow_quantity": overflow_quantity,
        "total_allocated_quantity": sum(
            item["allocated_quantity"] for item in allocations
        ),
    }


def serialize_order_allocation_plan(plan: dict) -> dict:
    """Return the public allocation-preview representation."""

    source = plan["source_order"]
    return {
        "source_order_id": source.pk,
        "requested_quantity": plan["requested_quantity"],
        "specification": plan["specification"],
        "material": plan["material"],
        "allocations": [
            {
                "order_id": item["order"].pk,
                "order_no": item["order"].order_no,
                "item_no": item["order"].item_no,
                "due_date": item["order"].due_date,
                "remaining_before": item["remaining_before"],
                "allocated_quantity": item["allocated_quantity"],
                "remaining_after": item["remaining_after"],
                "is_source": item["is_source"],
                "is_overflow": item["is_overflow"],
            }
            for item in plan["allocations"]
        ],
        "matching_allocated_quantity": plan["matching_allocated_quantity"],
        "overflow_quantity": plan["overflow_quantity"],
        "total_allocated_quantity": plan["total_allocated_quantity"],
    }


def split_allocation_weights(
    total_weight: Decimal, quantities: Iterable[int]
) -> list[Decimal]:
    """Split one physical three-decimal weight without changing its sum."""

    total = Decimal(total_weight).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )
    values = [int(value) for value in quantities]
    if not values or any(value < 1 for value in values):
        raise ValueError("自动分配件数必须全部大于0。")
    if len(values) == 1:
        return [total]
    quantum = Decimal("0.001")
    if total < quantum * len(values):
        raise ValueError("本次净重过小，无法按当前重量精度分配给多个订单。")
    total_pieces = sum(values)
    remaining_weight = total
    result = []
    for index, quantity in enumerate(values[:-1]):
        remaining_rows = len(values) - index - 1
        proportional = (
            total * Decimal(quantity) / Decimal(total_pieces)
        ).quantize(quantum, rounding=ROUND_HALF_UP)
        maximum = remaining_weight - quantum * remaining_rows
        allocated = min(max(proportional, quantum), maximum)
        result.append(allocated)
        remaining_weight -= allocated
    result.append(remaining_weight)
    return result


def build_shipment_line_allocation_plans(
    lines: Iterable[QualityShipmentLine], *, lock: bool = False,
    preserved_allocations: dict | None = None,
) -> list[dict]:
    """Allocate physical shipment lines while sharing one locked order balance.

    Every line keeps its package/scale identity.  Only fulfilment shares are
    returned.  Reservations from an earlier line are immediately visible to
    later lines in the same confirmation, preventing a multi-card or
    multi-weight shipment from consuming the same remaining order quantity
    more than once.
    """

    physical_lines = sorted(list(lines), key=lambda item: item.pk)
    if not physical_lines:
        return []
    source_ids = set()
    identities = set()
    for line in physical_lines:
        source = line.order or (
            line.process_card.order if line.process_card_id else None
        )
        if source is None:
            raise ValueError("每条出货明细必须关联流程卡或订单。")
        source_ids.add(source.pk)
        specification = str(source.specification or "").strip()
        material = str(source.material or "").strip()
        if specification and material:
            identities.add((specification, material))

    all_ids = set(source_ids)
    for shares in (preserved_allocations or {}).values():
        all_ids.update(share["order_id"] for share in shares)
    for specification, material in identities:
        all_ids.update(
            QualityOrder.objects.filter(
                status=QualityOrder.Status.OPEN,
                specification__iexact=specification,
                material__iexact=material,
            ).values_list("pk", flat=True)
        )
    order_query = QualityOrder.objects.filter(pk__in=all_ids).select_related(
        "product_specification", "source_batch", "last_source_batch"
    )
    if lock:
        order_query = order_query.select_for_update()
    orders = {item.pk: item for item in order_query.order_by("pk")}
    delivered = delivered_quantities_by_order(all_ids)
    reserved = {order_id: int(value) for order_id, value in delivered.items()}
    for shares in (preserved_allocations or {}).values():
        for share in shares:
            reserved[share["order_id"]] = reserved.get(share["order_id"], 0) + int(share["piece_quantity"])
    plans = []

    for line in physical_lines:
        source_id = line.order_id or (
            line.process_card.order_id if line.process_card_id else None
        )
        source = orders.get(source_id)
        if source is None:
            raise ValueError("出货订单不存在，请刷新后重新选择。")
        if source.status == QualityOrder.Status.CANCELLED:
            raise ValueError(
                f"订单 {source.order_no}/{source.item_no} 已取消，不能确认出货。"
            )
        requested = shipment_line_piece_quantity(line)
        if requested < 1:
            raise ValueError("本次出货件数必须大于0。")
        fixed = (preserved_allocations or {}).get(line.pk)
        if fixed:
            if sum(int(share["piece_quantity"]) for share in fixed) != requested:
                raise ValueError("原分摊与当前物理数量不一致，不能沿用。")
            weights = [Decimal(share["net_weight_kg"]) for share in fixed]
            if sum(weights, Decimal("0")) != line.net_weight_kg:
                weights = split_allocation_weights(line.net_weight_kg, [share["piece_quantity"] for share in fixed])
            segments = []
            cursor = 0
            for sequence, (share, weight) in enumerate(zip(fixed, weights), 1):
                quantity = int(share["piece_quantity"])
                order = orders[share["order_id"]]
                segments.append({
                    "order": order, "sequence": sequence, "piece_start": cursor,
                    "piece_end": cursor + quantity, "piece_quantity": quantity,
                    "net_weight_kg": weight, "is_overflow": share["is_overflow"],
                    "is_source": order.pk == source.pk,
                    "snapshots": {field: share[field] for field in (
                        "order_no_snapshot", "item_no_snapshot", "specification_snapshot", "material_snapshot",
                    ) if field in share},
                })
                cursor += quantity
            plans.append({
                "shipment_line": line, "source_order": source,
                "requested_quantity": requested, "allocations": segments,
                "matching_allocated_quantity": sum(item["piece_quantity"] for item in segments if not item["is_source"]),
                "overflow_quantity": sum(item["piece_quantity"] for item in segments if item["is_overflow"]),
                "total_allocated_quantity": cursor,
            })
            continue
        specification = str(source.specification or "").strip().casefold()
        material = str(source.material or "").strip().casefold()
        candidates = sorted(
            (
                item
                for item in orders.values()
                if item.pk != source.pk
                and item.status == QualityOrder.Status.OPEN
                and specification
                and material
                and str(item.specification or "").strip().casefold()
                == specification
                and str(item.material or "").strip().casefold() == material
                and can_auto_allocate_orders(source, item)
            ),
            key=_allocation_order_key,
        )
        segments = []
        unallocated = requested
        source_remaining = (
            max(
                0,
                int(source.order_quantity or 0)
                - int(reserved.get(source.pk, 0)),
            )
            if source.status == QualityOrder.Status.OPEN
            else 0
        )
        source_quantity = min(unallocated, source_remaining)
        if source_quantity:
            segments.append(
                {
                    "order": source,
                    "piece_quantity": source_quantity,
                    "remaining_before": source_remaining,
                    "remaining_after": source_remaining - source_quantity,
                    "is_source": True,
                    "is_overflow": False,
                }
            )
            reserved[source.pk] = reserved.get(source.pk, 0) + source_quantity
            unallocated -= source_quantity

        for candidate in candidates:
            if unallocated <= 0:
                break
            remaining = max(
                0,
                int(candidate.order_quantity or 0)
                - int(reserved.get(candidate.pk, 0)),
            )
            if remaining <= 0:
                continue
            quantity = min(unallocated, remaining)
            segments.append(
                {
                    "order": candidate,
                    "piece_quantity": quantity,
                    "remaining_before": remaining,
                    "remaining_after": remaining - quantity,
                    "is_source": False,
                    "is_overflow": False,
                }
            )
            reserved[candidate.pk] = reserved.get(candidate.pk, 0) + quantity
            unallocated -= quantity

        overflow = unallocated
        if overflow:
            segments.append(
                {
                    "order": source,
                    "piece_quantity": overflow,
                    "remaining_before": 0,
                    "remaining_after": 0,
                    "is_source": True,
                    "is_overflow": True,
                }
            )
            reserved[source.pk] = reserved.get(source.pk, 0) + overflow

        weights = split_allocation_weights(
            line.net_weight_kg,
            [item["piece_quantity"] for item in segments],
        )
        cursor = 0
        for sequence, (item, weight) in enumerate(
            zip(segments, weights), start=1
        ):
            item["sequence"] = sequence
            item["piece_start"] = cursor
            cursor += int(item["piece_quantity"])
            item["piece_end"] = cursor
            item["net_weight_kg"] = weight
        if cursor != requested or sum(weights, Decimal("0")) != Decimal(
            line.net_weight_kg
        ):
            raise ValueError("自动分配结果与原出货明细不一致。")
        plans.append(
            {
                "shipment_line": line,
                "source_order": source,
                "requested_quantity": requested,
                "allocations": segments,
                "matching_allocated_quantity": sum(
                    item["piece_quantity"]
                    for item in segments
                    if not item["is_source"]
                ),
                "overflow_quantity": overflow,
                "total_allocated_quantity": cursor,
            }
        )
    return plans


def _unique(values) -> list:
    result = []
    seen = set()
    for value in values:
        if value in (None, "") or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _return_group(
    batch: QualityShipmentBatch,
    lines: list[QualityShipmentLine],
    *,
    first_unit_no: int,
    repeat_count: int,
    single_weight: Decimal,
    pieces_per_batch: int,
) -> dict:
    return {
        "batch": batch,
        "lines": lines,
        "first_unit_no": first_unit_no,
        "last_unit_no": first_unit_no + repeat_count - 1,
        "total_batches": repeat_count,
        "single_batch_net_weight_kg": Decimal(single_weight).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        ),
        "pieces_per_batch": int(pieces_per_batch),
    }


def shipment_return_groups(
    batch: QualityShipmentBatch,
    *,
    lines: list[QualityShipmentLine] | None = None,
) -> list[dict]:
    """Describe the physical equal-weight units represented by a shipment.

    A direct-order shipment may have been split into several logical order
    lines during automatic allocation.  Batch-header repeat facts remain the
    authoritative description of its physical scale readings, so those lines
    stay in one group.  Other multi-line documents are represented line by
    line with globally unique unit numbers inside the shipment.
    """

    if batch.supplement_kind:
        # These facts can be count-only or weight-only. The normal weighted
        # return grouping requires both; the supplement service uses unit 1.
        return []
    if lines is None:
        prefetched = getattr(batch, '_prefetched_objects_cache', {}).get('lines')
        if prefetched is not None:
            lines = sorted(prefetched, key=lambda item: item.pk)
        else:
            lines = list(
                batch.lines.select_related(
                    "order", "process_card__order", "product_specification"
                )
                .prefetch_related("order_allocations__order")
                .order_by("id")
            )
    else:
        lines = sorted(lines, key=lambda item: item.pk)
    if not lines:
        return []

    header_repeat = int(batch.product_batch_count or 0)
    header_weight = batch.single_batch_net_weight_kg
    header_is_physical_group = bool(
        header_repeat > 0
        and header_weight
        and (
            len(lines) == 1
            or all(not line.process_card_id for line in lines)
        )
    )
    if header_is_physical_group:
        total_pieces = sum(shipment_line_piece_quantity(line) for line in lines)
        pieces = int(batch.pieces_per_batch or 0)
        if pieces < 1 and total_pieces and total_pieces % header_repeat == 0:
            pieces = total_pieces // header_repeat
        if pieces < 1 and batch.unit_weight_g:
            pieces = int(
                (
                    Decimal(header_weight)
                    * Decimal("1000")
                    / Decimal(batch.unit_weight_g)
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
        if pieces > 0 and total_pieces == pieces * header_repeat:
            return [
                _return_group(
                    batch,
                    lines,
                    first_unit_no=1,
                    repeat_count=header_repeat,
                    single_weight=Decimal(header_weight),
                    pieces_per_batch=pieces,
                )
            ]

    groups = []
    next_unit = 1
    for line in lines:
        repeat_count = int(line.product_batch_count or 1)
        total_pieces = shipment_line_piece_quantity(line)
        pieces = int(line.pieces_per_batch or 0)
        if pieces < 1 and total_pieces and total_pieces % repeat_count == 0:
            pieces = total_pieces // repeat_count
        single_weight = line.single_batch_net_weight_kg
        if single_weight is None and repeat_count == 1:
            single_weight = line.net_weight_kg
        if single_weight is None and line.net_weight_kg is not None and repeat_count > 0:
            single_weight = (
                Decimal(line.net_weight_kg) / Decimal(repeat_count)
            ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        if pieces < 1 or not single_weight or Decimal(single_weight) <= 0:
            continue
        if total_pieces != pieces * repeat_count:
            # Historical rows without reliable repeat snapshots are exposed as
            # one whole-line unit instead of inventing physical sub-batches.
            repeat_count = 1
            pieces = total_pieces
            single_weight = line.net_weight_kg
        if pieces < 1:
            continue
        groups.append(
            _return_group(
                batch,
                [line],
                first_unit_no=next_unit,
                repeat_count=repeat_count,
                single_weight=Decimal(single_weight),
                pieces_per_batch=pieces,
            )
        )
        next_unit += repeat_count
    return groups


def shipment_unit_allocations(
    batch: QualityShipmentBatch,
    unit_no: int,
    *,
    lines: list[QualityShipmentLine] | None = None,
) -> tuple[dict, list[dict]]:
    """Return the physical group and accounting shares for one package."""

    groups = shipment_return_groups(batch, lines=lines)
    group = next(
        (
            item
            for item in groups
            if item["first_unit_no"] <= int(unit_no) <= item["last_unit_no"]
        ),
        None,
    )
    if group is None:
        raise ValueError("所选整批序号不存在，请刷新后重新选择。")
    return group, _unit_allocations(group, int(unit_no))


def _reserved_return_units(
    batch: QualityShipmentBatch,
    groups: list[dict],
    *,
    cases: list[QualityReworkCase] | None = None,
) -> dict[int, QualityReworkCase]:
    """Reserve explicit units and safely infer legacy whole-batch returns.

    Pre-upgrade cases have no physical unit number.  If their quantity or
    weight is an exact multiple of a group's one-batch facts, reserve that many
    lowest free slots.  Ambiguous history is fail-safe: reserve the entire
    source group so it cannot be selected and returned twice after upgrade.
    """

    valid_units = [
        value
        for group in groups
        for value in range(group["first_unit_no"], group["last_unit_no"] + 1)
    ]
    if cases is None:
        cases = list(
            batch.rework_cases.filter(
                origin=QualityReworkCase.Origin.CUSTOMER_RETURN
            )
            .exclude(status=QualityReworkCase.Status.CANCELLED)
            .order_by("id")
        )
    else:
        cases = sorted(
            (
                case
                for case in cases
                if case.origin == QualityReworkCase.Origin.CUSTOMER_RETURN
                and case.status != QualityReworkCase.Status.CANCELLED
            ),
            key=lambda case: case.pk,
        )
    reserved: dict[int, QualityReworkCase] = {}
    historical = []
    valid_set = set(valid_units)
    for case in cases:
        unit_no = case.shipment_unit_no
        if unit_no is not None and unit_no in valid_set and unit_no not in reserved:
            reserved[unit_no] = case
        elif unit_no is None:
            historical.append(case)
    for case in historical:
        source_group = next(
            (
                group
                for group in groups
                if case.shipment_line_id
                and any(
                    line.pk == case.shipment_line_id for line in group["lines"]
                )
            ),
            groups[0] if len(groups) == 1 else None,
        )
        if source_group is None:
            # With no reliable group identity, fail closed for all units.
            target_units = valid_units
        else:
            group_units = list(
                range(
                    source_group["first_unit_no"],
                    source_group["last_unit_no"] + 1,
                )
            )
            inferred_counts = []
            affected_quantity = case.affected_quantity
            per_batch_quantity = int(source_group["pieces_per_batch"] or 0)
            if affected_quantity is not None and per_batch_quantity > 0:
                quotient, remainder = divmod(
                    int(affected_quantity), per_batch_quantity
                )
                if quotient > 0 and remainder == 0:
                    inferred_counts.append(quotient)
                else:
                    inferred_counts.append(None)
            affected_weight = case.affected_weight_kg
            per_batch_weight = Decimal(source_group["single_batch_net_weight_kg"])
            if affected_weight is not None and per_batch_weight > 0:
                ratio = Decimal(affected_weight) / per_batch_weight
                nearest = int(ratio.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                # Both stored values have three-decimal precision.  One gram
                # tolerance covers harmless historical rounding but never a
                # genuinely partial returned batch.
                if nearest > 0 and abs(
                    Decimal(affected_weight) - per_batch_weight * nearest
                ) <= Decimal("0.001"):
                    inferred_counts.append(nearest)
                else:
                    inferred_counts.append(None)
            reliable = (
                bool(inferred_counts)
                and None not in inferred_counts
                and len(set(inferred_counts)) == 1
                and 1 <= inferred_counts[0] <= len(group_units)
            )
            if reliable:
                target_units = [
                    value for value in group_units if value not in reserved
                ][: inferred_counts[0]]
            else:
                target_units = group_units
        for value in target_units:
            if value not in reserved:
                reserved[value] = case
    return reserved


def _group_orders(group: dict) -> list[QualityOrder]:
    orders = []
    seen = set()
    for line in group["lines"]:
        allocations = list(line.order_allocations.all())
        line_orders = [item.order for item in allocations]
        if not line_orders:
            fallback = line.order or (
                line.process_card.order if line.process_card_id else None
            )
            line_orders = [fallback] if fallback is not None else []
        for order in line_orders:
            if order.pk not in seen:
                seen.add(order.pk)
                orders.append(order)
    return orders


def serialize_returnable_group(
    group: dict,
    *,
    reserved: dict[int, QualityReworkCase],
) -> dict | None:
    batch = group["batch"]
    available = [
        value
        for value in range(group["first_unit_no"], group["last_unit_no"] + 1)
        if value not in reserved
    ]
    if not available:
        return None
    lines = group["lines"]
    orders = _group_orders(group)
    inspectors = shipment_inspectors(batch)
    product_names = _unique(
        (line.order.product_name if line.order_id else "")
        or (
            line.process_card.product_name_snapshot
            if line.process_card_id
            else ""
        )
        or batch.product_name_snapshot
        for line in lines
    )
    specifications = _unique(
        line.specification_snapshot
        or (line.order.specification if line.order_id else "")
        or (
            line.process_card.specification_snapshot
            if line.process_card_id
            else ""
        )
        or batch.specification_snapshot
        for line in lines
    )
    materials = _unique(
        line.material_snapshot
        or (line.order.material if line.order_id else "")
        or (
            line.process_card.material_snapshot
            if line.process_card_id
            else ""
        )
        or batch.material_snapshot
        for line in lines
    )
    line_rows = []
    for line in lines:
        order = line.order or (
            line.process_card.order if line.process_card_id else None
        )
        line_rows.append(
            {
                "id": line.pk,
                "shipment_line_id": line.pk,
                "order_id": order.pk if order else None,
                "order_no": order.order_no if order else "",
                "item_no": order.item_no if order else "",
                "process_card_id": line.process_card_id,
                "process_card_no": (
                    line.process_card.card_no if line.process_card_id else ""
                ),
                "card_no": (
                    line.process_card.card_no if line.process_card_id else ""
                ),
                "piece_quantity": shipment_line_piece_quantity(line),
                "net_weight_kg": format(Decimal(line.net_weight_kg), ".3f"),
                "order_allocations": [
                    {
                        "id": allocation.pk,
                        "order_id": allocation.order_id,
                        "order_no": allocation.order_no_snapshot,
                        "item_no": allocation.item_no_snapshot,
                        "piece_quantity": allocation.piece_quantity,
                        "net_weight_kg": format(
                            Decimal(allocation.net_weight_kg), ".3f"
                        ),
                        "sequence": allocation.sequence,
                        "is_overflow": allocation.is_overflow,
                    }
                    for allocation in line.order_allocations.all()
                ],
            }
        )
    returned_in_group = [
        value
        for value in range(group["first_unit_no"], group["last_unit_no"] + 1)
        if value in reserved
    ]
    group_cases = {
        reserved[value].pk: reserved[value]
        for value in returned_in_group
    }.values()
    rework_count = 0
    for case in group_cases:
        prefetched_attempts = getattr(case, "_prefetched_objects_cache", {}).get(
            "attempts"
        )
        attempt_count = (
            len(prefetched_attempts)
            if prefetched_attempts is not None
            else case.attempts.count()
        )
        rework_count += max(1, attempt_count)
    order_nos = _unique(order.order_no for order in orders)
    item_nos = _unique(order.item_no for order in orders)
    return {
        "key": f"WEIGHTED:{batch.pk}:{group['first_unit_no']}",
        "source_type": "WEIGHTED",
        "shipment_batch_id": batch.pk,
        "shipment_line_id": lines[0].pk if lines else None,
        "shipment_no": batch.shipment_no,
        "shipment_date": (
            batch.shipment_date.isoformat() if batch.shipment_date else None
        ),
        "order_ids": [order.pk for order in orders],
        "order_no": " / ".join(order_nos),
        "order_nos": order_nos,
        "item_no": " / ".join(item_nos),
        "item_nos": item_nos,
        "product_name": " / ".join(product_names),
        "product_names": product_names,
        "specification": " / ".join(specifications),
        "specifications": specifications,
        "material": " / ".join(materials),
        "materials": materials,
        "single_batch_net_weight_kg": format(
            group["single_batch_net_weight_kg"], ".3f"
        ),
        "pieces_per_batch": group["pieces_per_batch"],
        "total_batches": group["total_batches"],
        "available_batches": len(available),
        "available_batch_numbers": available,
        "returned_batches": len(returned_in_group),
        "returned_batch_numbers": returned_in_group,
        "rework_count": rework_count,
        "next_return_no": available[0],
        "inspectors": [
            {
                "id": inspector.pk,
                "employee_no": inspector.employee_no,
                "name": inspector.name,
            }
            for inspector in inspectors
        ],
        "lines": line_rows,
    }


def returnable_groups_for_batch(
    batch: QualityShipmentBatch,
    *,
    lines: list[QualityShipmentLine] | None = None,
    cases: list[QualityReworkCase] | None = None,
) -> list[dict]:
    groups = shipment_return_groups(batch, lines=lines)
    reserved = _reserved_return_units(batch, groups, cases=cases)
    result = []
    for group in groups:
        row = serialize_returnable_group(group, reserved=reserved)
        if row is not None:
            result.append(row)
    return result


def _unit_allocations(group: dict, unit_no: int) -> list[dict]:
    if not (group["first_unit_no"] <= unit_no <= group["last_unit_no"]):
        raise ValueError("所选整批序号不属于该出货记录。")
    local_index = unit_no - group["first_unit_no"]
    pieces = int(group["pieces_per_batch"])
    start = local_index * pieces
    end = start + pieces
    cursor = 0
    allocations = []
    for line in group["lines"]:
        line_pieces = shipment_line_piece_quantity(line)
        line_start = cursor
        line_end = cursor + line_pieces
        overlap_start = max(start, line_start)
        overlap_end = min(end, line_end)
        overlap = max(0, overlap_end - overlap_start)
        if overlap:
            local_start = overlap_start - line_start
            local_end = overlap_end - line_start
            order_allocations = list(line.order_allocations.all())
            if order_allocations:
                for order_allocation in order_allocations:
                    order_overlap = max(
                        0,
                        min(local_end, order_allocation.piece_end)
                        - max(local_start, order_allocation.piece_start),
                    )
                    if order_overlap:
                        allocations.append(
                            {
                                "shipment_line": line,
                                "shipment_order_allocation": order_allocation,
                                "order": order_allocation.order,
                                "piece_quantity": int(order_overlap),
                            }
                        )
            else:
                fallback_order = line.order or (
                    line.process_card.order if line.process_card_id else None
                )
                allocations.append(
                    {
                        "shipment_line": line,
                        "shipment_order_allocation": None,
                        "order": fallback_order,
                        "piece_quantity": int(overlap),
                    }
                )
        cursor = line_end
    if sum(item["piece_quantity"] for item in allocations) != pieces:
        raise ValueError("原出货明细无法还原该整批件数，请先补录正确的出货记录。")
    single_weight = Decimal(group["single_batch_net_weight_kg"])
    weights = split_allocation_weights(
        single_weight, [item["piece_quantity"] for item in allocations]
    )
    for item, weight in zip(allocations, weights):
        item["net_weight_kg"] = weight
    return allocations


def _create_whole_batch_return_case_once(
    validated_data: dict,
    *,
    fallback_inspectors: Iterable[QualityEmployee] = (),
) -> QualityReworkCase:
    """Create one return case from a locked, confirmed physical shipment unit."""

    fallback_inspectors = list(fallback_inspectors)

    supplied_batch = validated_data.get("shipment_batch")
    unit_no = validated_data.get("shipment_unit_no")
    if supplied_batch is None or unit_no is None:
        raise ValueError("请选择原出货记录和要退回的整批序号。")
    with transaction.atomic():
        batch = (
            QualityShipmentBatch.objects.select_for_update()
            .select_related("inspector")
            .prefetch_related("inspectors")
            .get(pk=supplied_batch.pk)
        )
        if batch.status != QualityShipmentBatch.Status.CONFIRMED:
            raise ValueError("退货只能选择已确认的出货记录。")
        lines = list(
            QualityShipmentLine.objects.select_for_update()
            .select_related(
                "order", "process_card__order", "product_specification"
            )
            .prefetch_related("order_allocations__order")
            .filter(batch=batch)
            .order_by("id")
        )
        active_cases = list(
            QualityReworkCase.objects.select_for_update()
            .filter(
                shipment_batch=batch,
                origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
            )
            .exclude(status=QualityReworkCase.Status.CANCELLED)
            .order_by("id")
        )
        groups = shipment_return_groups(batch, lines=lines)
        group = next(
            (
                item
                for item in groups
                if item["first_unit_no"] <= int(unit_no) <= item["last_unit_no"]
            ),
            None,
        )
        if group is None:
            raise ValueError("所选整批序号不存在，请刷新后重新选择。")
        reserved = _reserved_return_units(batch, groups, cases=active_cases)
        if int(unit_no) in reserved:
            raise ValueError("该整批已经登记退货，请选择其他可退批次。")
        allocations = _unit_allocations(group, int(unit_no))
        representative = allocations[0]["shipment_line"]
        process_card_ids = {
            item["shipment_line"].process_card_id
            for item in allocations
            if item["shipment_line"].process_card_id
        }
        process_card_id = (
            next(iter(process_card_ids)) if len(process_card_ids) == 1 else None
        )
        supplied_process_card = validated_data.get("process_card")
        values = dict(validated_data)
        values.pop("shipment_line", None)
        values.pop("process_card", None)
        values.update(
            {
                "origin": QualityReworkCase.Origin.CUSTOMER_RETURN,
                "shipment_batch": batch,
                "shipment_unit_no": int(unit_no),
                "shipment_line": representative,
                # A card scanned for an originally unbound quick-entry unit
                # is authoritative even though the aggregate shipment line
                # itself has no process_card FK.
                "process_card_id": (
                    supplied_process_card.pk
                    if supplied_process_card is not None
                    else process_card_id
                ),
                "affected_quantity": group["pieces_per_batch"],
                "affected_weight_kg": group["single_batch_net_weight_kg"],
            }
        )
        source_inspectors = shipment_inspectors(batch)
        if source_inspectors:
            # The original shipment is authoritative.  A return form must
            # never replace that responsibility with a second selection.
            values["responsible_inspector"] = source_inspectors[0]
        elif values.get("responsible_inspector") is None:
            values["responsible_inspector"] = next(
                iter(fallback_inspectors), None
            )
        try:
            case = QualityReworkCase.objects.create(**values)
            set_return_case_inspectors(
                case,
                batch,
                fallback=fallback_inspectors,
            )
            for item in allocations:
                QualityReturnAllocation.objects.create(
                    case=case,
                    shipment_line=item["shipment_line"],
                    shipment_order_allocation=item.get(
                        "shipment_order_allocation"
                    ),
                    piece_quantity=item["piece_quantity"],
                    net_weight_kg=item["net_weight_kg"],
                )
        except IntegrityError as exc:
            raise ValueError("该整批已被其他登记占用，请刷新后重新选择。") from exc
        if supplied_process_card is not None:
            process_card_ids.add(supplied_process_card.pk)
        for card_id in process_card_ids:
            ProcessCard.objects.get(pk=card_id).refresh_shipping_status()
        affected_order_ids = {
            item["order"].pk if item.get("order") is not None else None
            for item in allocations
        }
        sync_order_status_from_delivery(
            affected_order_ids,
            source="CUSTOMER_RETURN",
            operator=values.get("created_by"),
            reason_prefix=f"登记客户退货 {case.case_no}。",
        )
        return case


def create_whole_batch_return_case(
    validated_data: dict,
    *,
    fallback_inspectors: Iterable[QualityEmployee] = (),
) -> QualityReworkCase:
    """Create a physical-batch return with a bounded SQLite lock retry.

    Two phones can submit the same scan at nearly the same time.  The batch
    row lock and the unique active-return constraint still make the operation
    single-writer, but SQLite can surface the brief writer collision as an
    ``OperationalError`` before the second request reaches the constraint.
    Retry the complete transaction so the losing request can observe the
    committed active return and receive the normal occupied-batch validation.
    Other database errors are not swallowed.
    """

    inspectors = list(fallback_inspectors)
    # A nested savepoint cannot release the outer transaction's read snapshot.
    # Let the endpoint retry its complete transaction instead of retrying a
    # doomed inner write (notably the multi-card scan path).
    if connection.in_atomic_block:
        return _create_whole_batch_return_case_once(validated_data, fallback_inspectors=inspectors)
    for attempt in range(4):
        try:
            return _create_whole_batch_return_case_once(
                validated_data,
                fallback_inspectors=inspectors,
            )
        except OperationalError as exc:
            if not is_sqlite_lock_error(exc) or attempt == 3:
                raise
            time.sleep(0.05 * (attempt + 1))


def serialize_rework_source(case: QualityReworkCase) -> dict | None:
    batch = case.shipment_batch or (
        case.shipment_line.batch if case.shipment_line_id else None
    )
    if batch is None:
        return None
    if batch.supplement_kind:
        supplement = batch.supplement
        return {
            "shipment_batch_id": batch.pk, "shipment_no": batch.shipment_no,
            "supplement_kind": batch.supplement_kind,
            "shipment_date": batch.shipment_date, "shipment_unit_no": 1,
            "total_batches": 1, "returned_batches": int(case.status != "CANCELLED"),
            "product_name": batch.product_name_snapshot, "specification": batch.specification_snapshot,
            "material": batch.material_snapshot, "pieces_per_batch": case.affected_quantity,
            "single_batch_net_weight_kg": case.affected_weight_kg,
            "lines": [{"card_no": supplement.customer_card_no}] if supplement.customer_card_no else [],
        }
    prefetched_lines = getattr(batch, "_prefetched_objects_cache", {}).get("lines")
    if prefetched_lines is not None:
        lines = sorted(prefetched_lines, key=lambda line: line.pk)
    else:
        lines = list(
            batch.lines.select_related(
                "order", "process_card__order", "product_specification"
            )
            .prefetch_related("order_allocations__order")
            .order_by("id")
        )
    groups = shipment_return_groups(batch, lines=lines)
    group = next(
        (
            item
            for item in groups
            if case.shipment_unit_no is not None
            and item["first_unit_no"]
            <= case.shipment_unit_no
            <= item["last_unit_no"]
        ),
        None,
    )
    if group is None:
        source_lines = [case.shipment_line] if case.shipment_line_id else lines
        source_lines = [line for line in source_lines if line is not None]
        if not source_lines:
            return None
        group = _return_group(
            batch,
            source_lines,
            first_unit_no=1,
            repeat_count=1,
            single_weight=Decimal(case.affected_weight_kg or source_lines[0].net_weight_kg),
            pieces_per_batch=int(
                case.affected_quantity
                or shipment_line_piece_quantity(source_lines[0])
            ),
        )
    prefetched_cases = getattr(batch, "_prefetched_objects_cache", {}).get(
        "rework_cases"
    )
    reserved = _reserved_return_units(
        batch,
        groups or [group],
        cases=list(prefetched_cases) if prefetched_cases is not None else None,
    )
    row = serialize_returnable_group(group, reserved={})
    if row is None:
        return None
    row["shipment_unit_no"] = case.shipment_unit_no
    row["returned_batches"] = len(
        [
            value
            for value in range(group["first_unit_no"], group["last_unit_no"] + 1)
            if value in reserved
        ]
    )
    return row


# ---------------------------------------------------------------------------
# Scanned process-card / physical return workflow
# ---------------------------------------------------------------------------


def normalize_process_card_code(value: str) -> str:
    """Normalize the literal QR payload used by the customer's process card."""

    return str(value or "").strip().upper()


def active_process_card(card: ProcessCard) -> ProcessCard:
    """Follow an audited replacement chain to its current printable card."""

    seen = set()
    current = card
    while current.pk not in seen:
        seen.add(current.pk)
        try:
            replacement = current.replaced_by
        except ProcessCard.DoesNotExist:
            replacement = (
                ProcessCard.objects.filter(replaces_id=current.pk)
                .order_by("id")
                .first()
            )
        if replacement is None:
            return current
        current = replacement
    raise ValueError("流程卡补卡关系存在循环，请联系管理员检查数据。")


def find_process_card(code: str, *, lock: bool = False) -> tuple[ProcessCard, ProcessCard]:
    """Return the scanned historical card and its current replacement."""

    normalized = normalize_process_card_code(code)
    if normalized.startswith(("ERPFC:", "FC-")) or "/FLOW-CARDS/" in normalized:
        raise ValueError("这是内部工序流转卡，请在生产来源卡区域查看，不是客户流程卡。")
    if not normalized:
        raise ValueError("请扫描或输入流程卡单号。")
    queryset = ProcessCard.objects.select_related(
        "order", "replaces", "replaced_by", "unit_binding__shipment_batch"
    ).prefetch_related("unit_binding__shipment_batch__inspectors")
    if lock:
        queryset = queryset.select_for_update()
    card = queryset.filter(card_no__iexact=normalized).first()
    if card is None:
        raise ValueError("该流程卡尚未登记。")
    current = active_process_card(card)
    if current.status == ProcessCard.Status.CANCELLED:
        raise ValueError("该流程卡已作废，且没有可用补卡。")
    return card, current


def _group_for_unit(batch, unit_no, *, lines=None):
    groups = shipment_return_groups(batch, lines=lines)
    group = next(
        (
            value
            for value in groups
            if value["first_unit_no"] <= int(unit_no) <= value["last_unit_no"]
        ),
        None,
    )
    if group is None:
        raise ValueError("所选物理批号不属于该出货记录。")
    return group


def _unit_order_and_weight(group, unit_no, *, requested_order_id=None):
    allocations = _unit_allocations(group, int(unit_no))
    orders = {}
    for item in allocations:
        order = item.get("order")
        if order is None:
            line = item["shipment_line"]
            order = line.order or (
                line.process_card.order if line.process_card_id else None
            )
        if order is not None:
            orders[order.pk] = order
    if requested_order_id is not None:
        try:
            requested_id = int(requested_order_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("所选订单格式无效。") from exc
        order = orders.get(requested_id)
        if order is None:
            requested = QualityOrder.objects.filter(pk=requested_id).first()
            requested_identity = (
                str(requested.specification or "").strip().casefold(),
                str(requested.material or "").strip().casefold(),
            ) if requested is not None else ("", "")
            allocation_identities = {
                (
                    str(item.specification or "").strip().casefold(),
                    str(item.material or "").strip().casefold(),
                )
                for item in orders.values()
            }
            # A printed card stays owned by its original unique order even
            # when every piece in this physical package fulfils the next
            # same-spec/material order.  Permit that tracking owner without
            # changing the immutable fulfilment allocations.
            if (
                requested is None
                or not all(requested_identity)
                or any(
                    identity != requested_identity
                    for identity in allocation_identities
                )
            ):
                raise ValueError("所选订单不属于该物理出货批次。")
            order = requested
    elif orders:
        # Automatic order allocation can place one physical package across an
        # order boundary (for example, the current order needs 500 pieces but
        # the package contains 1,000).  The quantity ledger already preserves
        # both order allocations.  A single process card still needs one
        # tracking owner, so use the first allocation in fulfilment order
        # instead of blocking confirmation and forcing the operator to split
        # a package that physically remains whole.
        order = next(iter(orders.values()))
    else:
        raise ValueError("原出货批次没有可识别订单，请先补录订单。")
    unit_weight = None
    for item in allocations:
        line = item["shipment_line"]
        if line.unit_weight_g_snapshot:
            unit_weight = line.unit_weight_g_snapshot
            break
        if line.process_card_id and line.process_card.unit_weight_g:
            unit_weight = line.process_card.unit_weight_g
            break
    if unit_weight is None and group["pieces_per_batch"]:
        unit_weight = (
            Decimal(group["single_batch_net_weight_kg"])
            * Decimal("1000")
            / Decimal(group["pieces_per_batch"])
        ).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    return order, unit_weight


def bind_process_cards_to_batch(
    batch: QualityShipmentBatch,
    card_entries: list[dict],
    *,
    created_by,
) -> list[ProcessCardUnitBinding]:
    """Bind selected physical units while leaving all omitted units unbound.

    The operation is idempotent for the same card/unit pair and transactional
    for continuous mobile scans.  It never guesses a unit number.
    """

    if not isinstance(card_entries, list) or not card_entries:
        raise ValueError("请提交至少一张流程卡。")
    with transaction.atomic():
        locked_batch = (
            QualityShipmentBatch.objects.select_for_update()
            .get(pk=batch.pk)
        )
        if locked_batch.status != QualityShipmentBatch.Status.CONFIRMED:
            raise ValueError("流程卡只能绑定已确认的出货记录。")
        lines = list(
            QualityShipmentLine.objects.select_for_update()
            .select_related("order", "process_card__order")
            .prefetch_related("order_allocations__order")
            .filter(batch=locked_batch)
            .order_by("id")
        )
        normalized_entries = []
        seen_codes = set()
        seen_units = set()
        for raw in card_entries:
            if isinstance(raw, str):
                raise ValueError("每张流程卡都必须明确填写 shipment_unit_no。")
            code = normalize_process_card_code(raw.get("card_no") or raw.get("code"))
            try:
                unit_no = int(raw.get("shipment_unit_no"))
            except (TypeError, ValueError) as exc:
                raise ValueError("每张流程卡都必须明确填写有效物理批号。") from exc
            if not code:
                raise ValueError("流程卡单号不能为空。")
            if code in seen_codes:
                raise ValueError(f"流程卡 {code} 在本次扫描中重复。")
            if unit_no in seen_units:
                raise ValueError(f"物理批号 {unit_no} 在本次扫描中重复。")
            seen_codes.add(code)
            seen_units.add(unit_no)
            group = _group_for_unit(locked_batch, unit_no, lines=lines)
            order, unit_weight = _unit_order_and_weight(
                group,
                unit_no,
                requested_order_id=raw.get("order_id"),
            )
            normalized_entries.append((raw, code, unit_no, group, order, unit_weight))

        results = []
        for raw, code, unit_no, group, order, unit_weight in normalized_entries:
            card = (
                ProcessCard.objects.select_for_update()
                .select_related("order")
                .filter(card_no__iexact=code)
                .first()
            )
            if card is not None:
                card = active_process_card(card)
                if card.card_no != code:
                    raise ValueError(
                        f"旧流程卡 {code} 已由 {card.card_no} 替代，请扫描新卡。"
                    )
                if card.status == ProcessCard.Status.CANCELLED:
                    raise ValueError(f"流程卡 {code} 已作废。")
                if card.order_id != order.pk:
                    card_identity = (
                        str(card.order.specification or "").strip().casefold(),
                        str(card.order.material or "").strip().casefold(),
                    )
                    allocation_identity = (
                        str(order.specification or "").strip().casefold(),
                        str(order.material or "").strip().casefold(),
                    )
                    if (
                        not all(card_identity)
                        or card_identity != allocation_identity
                    ):
                        raise ValueError(
                            f"流程卡 {code} 所属订单的规格或材质与本次出货不一致。"
                        )
                    # The printed card remains owned by its original unique
                    # order.  Logical fulfilment can still spill into the next
                    # same-spec/material order; the shipment lines and later
                    # return allocations retain that accounting split.
            else:
                card = ProcessCard.objects.create(
                    card_no=code,
                    qr_text=code,
                    order=order,
                    source_order_no=order.order_no,
                    source_item_no=order.item_no,
                    product_specification_id=order.product_specification_id,
                    product_name_snapshot=order.product_name,
                    product_code_snapshot=order.product_code,
                    specification_snapshot=order.specification,
                    material_snapshot=order.material,
                    quantity=int(group["pieces_per_batch"]),
                    unit_weight_g=unit_weight,
                    received_on=timezone.localdate(),
                    created_by=created_by,
                )
            existing_for_card = (
                ProcessCardUnitBinding.objects.select_for_update()
                .filter(process_card=card)
                .first()
            )
            existing_for_unit = (
                ProcessCardUnitBinding.objects.select_for_update()
                .filter(shipment_batch=locked_batch, shipment_unit_no=unit_no)
                .first()
            )
            if existing_for_card or existing_for_unit:
                if (
                    existing_for_card is not None
                    and existing_for_unit is not None
                    and existing_for_card.pk == existing_for_unit.pk
                ):
                    results.append(existing_for_card)
                    continue
                if existing_for_card:
                    raise ValueError(f"流程卡 {code} 已绑定其他物理批次。")
                raise ValueError(
                    f"物理批号 {unit_no} 已绑定流程卡 {existing_for_unit.process_card.card_no}。"
                )
            try:
                binding = ProcessCardUnitBinding.objects.create(
                        process_card=card,
                        shipment_batch=locked_batch,
                        shipment_unit_no=unit_no,
                        piece_quantity=int(group["pieces_per_batch"]),
                        net_weight_kg=Decimal(group["single_batch_net_weight_kg"]),
                        created_by=created_by,
                    )
                results.append(binding)
                card.refresh_shipping_status()
            except IntegrityError as exc:
                raise ValueError("流程卡或物理批次刚被其他操作绑定，请刷新后重试。") from exc
        return results


def replace_process_card(card: ProcessCard, new_card_no: str, *, created_by, notes=""):
    """Replace a lost card while keeping one physical tracking history."""

    code = normalize_process_card_code(new_card_no)
    if not code:
        raise ValueError("新流程卡单号不能为空。")
    with transaction.atomic():
        cards = list(
            ProcessCard.objects.select_for_update()
            .filter(tracking_id=card.tracking_id)
            .select_related("order")
            .order_by("id")
        )
        if not cards:
            raise ValueError("原流程卡不存在。")
        current = active_process_card(cards[0])
        if current.pk != card.pk:
            raise ValueError(f"该流程卡已由 {current.card_no} 替代，请从当前卡继续补卡。")
        if current.status == ProcessCard.Status.CANCELLED:
            raise ValueError("已作废流程卡不能补卡。")
        if ProcessCard.objects.filter(card_no__iexact=code).exists():
            raise ValueError("新流程卡单号已存在。")
        replacement = ProcessCard.objects.create(
            card_no=code,
            qr_text=code,
            tracking_id=current.tracking_id,
            replaces=current,
            order=current.order,
            source_item_no=current.source_item_no,
            source_order_no=current.source_order_no,
            product_specification=current.product_specification,
            product_name_snapshot=current.product_name_snapshot,
            product_code_snapshot=current.product_code_snapshot,
            formula_code_snapshot=current.formula_code_snapshot,
            specification_snapshot=current.specification_snapshot,
            material_snapshot=current.material_snapshot,
            customer_snapshot=current.customer_snapshot,
            department_snapshot=current.department_snapshot,
            special_requirements=current.special_requirements,
            material_issue_weight_kg=current.material_issue_weight_kg,
            reprint_count=current.reprint_count + 1,
            demand_date=current.demand_date,
            quantity=current.quantity,
            unit_weight_config=current.unit_weight_config,
            unit_weight_g=current.unit_weight_g,
            sample_count_snapshot=current.sample_count_snapshot,
            sample_total_weight_g_snapshot=current.sample_total_weight_g_snapshot,
            measured_on_snapshot=current.measured_on_snapshot,
            mold_model_code_snapshot=current.mold_model_code_snapshot,
            received_on=timezone.localdate(),
            notes="\n".join(value for value in (current.notes, str(notes or "").strip()) if value),
            raw_data={**(current.raw_data or {}), "replacement_of": current.card_no},
            created_by=created_by,
        )
        ProcessCard.objects.filter(pk=current.pk).update(
            status=ProcessCard.Status.REPLACED,
            updated_at=timezone.now(),
        )
        binding = (
            ProcessCardUnitBinding.objects.select_for_update()
            .filter(process_card=current)
            .first()
        )
        if binding:
            binding.process_card = replacement
            binding.save(update_fields=["process_card", "updated_at"])
        replacement.refresh_shipping_status()
        return replacement


def create_scanned_return(
    *,
    card_no: str,
    created_by,
    shipment_batch_id=None,
    shipment_unit_no=None,
    order_id=None,
    **case_values,
) -> QualityReworkCase:
    """Scan one card and create the next return of that physical batch."""

    code = normalize_process_card_code(card_no)
    if not code:
        raise ValueError("请扫描流程卡二维码。")
    with transaction.atomic():
        card = (
            ProcessCard.objects.select_for_update()
            .filter(card_no__iexact=code)
            .first()
        )
        if card is None:
            if shipment_batch_id in (None, "") or shipment_unit_no in (None, ""):
                raise ValueError("该流程卡尚未绑定，请先选择一次原出货记录和物理批号。")
            try:
                batch = QualityShipmentBatch.objects.get(pk=int(shipment_batch_id))
            except (QualityShipmentBatch.DoesNotExist, TypeError, ValueError) as exc:
                raise ValueError("所选原出货记录不存在。") from exc
            bindings = bind_process_cards_to_batch(
                batch,
                [{
                    "card_no": code,
                    "shipment_unit_no": shipment_unit_no,
                    "order_id": order_id,
                }],
                created_by=created_by,
            )
            card = bindings[0].process_card
        else:
            card = active_process_card(card)
            if card.card_no != code:
                raise ValueError(f"旧流程卡已作废，请改扫补卡 {card.card_no}。")
        binding = (
            ProcessCardUnitBinding.objects.select_for_update()
            .select_related("shipment_batch")
            .filter(process_card=card)
            .first()
        )
        if binding is None:
            if shipment_batch_id in (None, "") or shipment_unit_no in (None, ""):
                raise ValueError("该流程卡尚未绑定，请先选择一次原出货记录和物理批号。")
            batch = QualityShipmentBatch.objects.get(pk=int(shipment_batch_id))
            binding = bind_process_cards_to_batch(
                batch,
                [{
                    "card_no": code,
                    "shipment_unit_no": shipment_unit_no,
                    "order_id": order_id,
                }],
                created_by=created_by,
            )[0]
        pending = (
            QualityReworkCase.objects.select_for_update()
            .filter(
                process_card__tracking_id=card.tracking_id,
                origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
                status__in=PENDING_RETURN_STATUSES,
            )
            .first()
        )
        if pending:
            raise ValueError(
                f"该流程卡已有待处理退货（第{pending.return_round or 1}次），不能重复扫码。"
            )
        previous_round = (
            QualityReworkCase.objects.select_for_update()
            .filter(
                process_card__tracking_id=card.tracking_id,
                origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
            )
            .exclude(status=QualityReworkCase.Status.CANCELLED)
            .aggregate(value=Max("return_round"))["value"]
            or 0
        )
        QualityReworkCase.objects.filter(
            process_card__tracking_id=card.tracking_id,
            origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
            is_current_return=True,
        ).update(is_current_return=False, updated_at=timezone.now())
        values = {
            "origin": QualityReworkCase.Origin.CUSTOMER_RETURN,
            "process_card": card,
            "shipment_batch": binding.shipment_batch,
            "shipment_unit_no": binding.shipment_unit_no,
            "status": QualityReworkCase.Status.WAITING_REWORK,
            "return_round": int(previous_round) + 1,
            "is_current_return": True,
            "created_by": created_by,
            **case_values,
        }
        primary_reason = values.pop("primary_reason", None)
        secondary_reasons = values.pop("secondary_reasons", [])
        inspectors = values.pop("inspectors", [])
        if primary_reason is None:
            requested_category = values.get("reason_category")
            reason_code = {
                "STICKING": "STICKING",
                "DIMENSION": "DIMENSION",
                "MATERIAL": "MATERIAL",
                "MIXED": "MIXED",
                "PACKAGING": "PACKAGING",
            }.get(requested_category, "OTHER")
            primary_reason = DefectReason.objects.filter(
                code=reason_code, is_active=True
            ).first()
        if primary_reason and any(
            item.pk == primary_reason.pk for item in secondary_reasons
        ):
            raise ValueError("主要原因不能同时作为次要问题标签。")
        if primary_reason is not None and "reason_category" not in values:
            values["reason_category"] = legacy_reason_category(primary_reason)
        # Validate/freeze the selected reason in the initial model create.
        # A second save of the same new case repeated all physical quantity,
        # FK and status validation without changing the business result.
        if primary_reason is not None:
            values["primary_reason"] = primary_reason
        try:
            case = create_whole_batch_return_case(
                values,
                fallback_inspectors=inspectors,
            )
        except IntegrityError as exc:
            raise ValueError("该流程卡刚被其他操作登记退货，请刷新后重试。") from exc
        if secondary_reasons:
            case.secondary_reasons.set(secondary_reasons)
        return case


def bind_existing_return_to_card(case, card_no, *, created_by, order_id=None):
    """Explicitly bind preserved no-card history; never infer a source unit."""

    with transaction.atomic():
        locked = QualityReworkCase.objects.select_for_update().get(pk=case.pk)
        if locked.process_card_id:
            scanned, current = find_process_card(card_no, lock=True)
            if current.tracking_id != locked.process_card.tracking_id:
                raise ValueError("该退货记录已经绑定其他流程卡。")
            return locked
        if not locked.shipment_batch_id or not locked.shipment_unit_no:
            raise ValueError("该历史记录缺少明确物理批号，不能自动猜测绑定。")
        bindings = bind_process_cards_to_batch(
            locked.shipment_batch,
            [{
                "card_no": card_no,
                "shipment_unit_no": locked.shipment_unit_no,
                "order_id": order_id,
            }],
            created_by=created_by,
        )
        card = bindings[0].process_card
        prior = list(
            QualityReworkCase.objects.select_for_update()
            .filter(
                process_card__tracking_id=card.tracking_id,
                origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
            )
            .exclude(status=QualityReworkCase.Status.CANCELLED)
            .order_by("opened_on", "id")
        )
        locked.process_card = card
        locked.return_round = len(prior) + 1
        QualityReworkCase.objects.filter(
            process_card__tracking_id=card.tracking_id,
            is_current_return=True,
        ).update(is_current_return=False, updated_at=timezone.now())
        locked.is_current_return = True
        locked.save(update_fields=["process_card", "return_round", "is_current_return", "updated_at"])
        return locked


def return_reship_context(case, *, lock=False):
    """Resolve only evidence for THIS original physical unit; never spec-match.

    This is read-only, including for old unlinked returns. Applying a unique
    association happens in the explicit reship transaction, not on page load.
    """
    result = {"eligible": False, "state": "NEEDS_CHECK", "cards": [],
              "message": "原实物包的客户流程卡关联不明确，请核对原出货及物理批号；不会另开首次出货。"}
    if (case.origin != QualityReworkCase.Origin.CUSTOMER_RETURN
            or not case.shipment_batch_id or not case.shipment_unit_no):
        return result
    if case.status not in PENDING_RETURN_STATUSES:
        return {**result, "message": "这条退货当前不能再次出货，请核对是否已经再发、作废或报废。"}
    from inventory.models import InventoryBatch
    if InventoryBatch.objects.filter(source_return_case_id=case.pk, customer_only__gt="").exists():
        return {**result, "message": "原退货包已经登记为限定客户库存，不能沿原订单再发；换新请用独立实物包。"}
    batch = case.shipment_batch
    if ShipmentSupplementDeliveryAdjustment.objects.filter(origin__batch=batch, unit_no=case.shipment_unit_no).exists():
        return {**result, "message": "该原包有不抵交付记录，实退可保留，但不能按旧订单直接再次出货；请核对补发事项。"}
    if batch.supplement_kind:
        return {**result, "message": "这是无单补货实退；保留原包记录，不走普通订单的原卡再发。"}
    if batch.status != QualityShipmentBatch.Status.CONFIRMED:
        return {**result, "message": "原出货不再有效，请先核对；不会生成新的首次出货。"}
    bindings = ProcessCardUnitBinding.objects.select_related("process_card")
    if lock:
        bindings = bindings.select_for_update()
    original_binding = bindings.filter(shipment_batch=batch, shipment_unit_no=case.shipment_unit_no).first()
    candidates = [original_binding.process_card] if original_binding else []
    # Retain direct-card evidence too: a contradictory direct line must not be
    # ignored merely because one current unit binding happens to exist.
    try:
        group = _group_for_unit(batch, case.shipment_unit_no)
        direct = {row["shipment_line"].process_card_id for row in _unit_allocations(group, case.shipment_unit_no)} - {None}
        cards = ProcessCard.objects.filter(pk__in=direct)
        if lock:
            cards = cards.select_for_update()
        candidates.extend(cards)
    except ValueError as exc:
        return {**result, "message": str(exc)}
    if case.process_card_id:
        candidates.append(case.process_card)
    active = {}
    for card in candidates:
        current = active_process_card(card)
        if current.status not in (ProcessCard.Status.CANCELLED, ProcessCard.Status.REPLACED):
            active[current.pk] = current
    result["cards"] = [{"id": c.pk, "card_no": c.card_no} for c in active.values()]
    if len(active) != 1:
        return {**result, "state": "MULTIPLE" if active else "MISSING",
                "message": "原实物包对应多张有效客户流程卡，请核对后补齐唯一实物关联。" if active else "查不到原实物包的有效客户流程卡，请核对原出货绑定；不按规格或日期猜配。"}
    card = next(iter(active.values()))
    binding = bindings.filter(process_card=card).first()
    if binding and (binding.shipment_batch_id, binding.shipment_unit_no) != (case.shipment_batch_id, case.shipment_unit_no):
        return {**result, "message": "客户流程卡未绑定此原实物包，或已移到其他出货轮次，请核对原绑定后重试。"}
    pending = QualityReworkCase.objects.filter(process_card__tracking_id=card.tracking_id,
        origin=QualityReworkCase.Origin.CUSTOMER_RETURN, status__in=PENDING_RETURN_STATUSES).exclude(pk=case.pk)
    if pending.exists():
        return {**result, "message": "这张客户流程卡还有另一条待处理退货，请先核对，不能串到另一轮再发。"}
    return {**result, "eligible": True, "state": "UNIQUE", "card_id": card.pk,
            "message": "仅沿用原出货该实物包唯一有效的客户流程卡；沿本退货单再发，不新增首次出货、不重复回冲。"}


def reship_return_case(
    case: QualityReworkCase,
    *,
    created_by,
    shipment_date=None,
    net_weight_kg=None,
    piece_quantity=None,
    inspectors=None,
    notes="",
) -> QualityShipmentBatch:
    """Re-ship one returned card using its previous immutable facts by default."""

    inspectors = list(inspectors or [])
    with transaction.atomic():
        locked = (
            QualityReworkCase.objects.select_for_update()
            .select_related("process_card__order", "shipment_line")
            .get(pk=case.pk)
        )
        if locked.status == QualityReworkCase.Status.RESHIPPED and locked.reshipment_batch_id:
            # A lost response / repeated click for the same original return
            # must never create a second outbound occurrence.
            existing = locked.reshipment_batch
            if ((piece_quantity is not None and int(piece_quantity) != existing.shipped_quantity)
                    or (net_weight_kg is not None and Decimal(net_weight_kg) != existing.net_weight_kg)
                    or (shipment_date is not None and shipment_date != existing.shipment_date)
                    or (inspectors and {i.pk for i in inspectors} != set(existing.inspectors.values_list("pk", flat=True)))):
                raise ValueError("本退货单已经重新出货；本次数据不同，请查看原再发记录，不会重复生成出货。")
            return existing
        if locked.status in PENDING_RETURN_STATUSES and locked.origin == QualityReworkCase.Origin.CUSTOMER_RETURN:
            context = return_reship_context(locked, lock=True)
            if not context["eligible"]:
                raise ValueError(context["message"])
            card = ProcessCard.objects.select_for_update().get(pk=context["card_id"])
            if not ProcessCardUnitBinding.objects.filter(process_card=card).exists():
                # A preserved direct line is also explicit evidence for this
                # physical unit. Restore only its missing current binding.
                bind_process_cards_to_batch(locked.shipment_batch,
                    [{"card_no": card.card_no, "shipment_unit_no": locked.shipment_unit_no}], created_by=created_by)
            if not locked.process_card_id or not locked.return_round:
                previous_round = QualityReworkCase.objects.filter(
                    process_card__tracking_id=card.tracking_id,
                    origin=QualityReworkCase.Origin.CUSTOMER_RETURN,
                ).exclude(pk=locked.pk).exclude(status=QualityReworkCase.Status.CANCELLED).aggregate(value=Max("return_round"))["value"] or 0
                if not locked.process_card_id:
                    locked.process_card = card
                if not locked.return_round:
                    locked.return_round = int(previous_round) + 1
            QualityReworkCase.objects.filter(process_card__tracking_id=card.tracking_id,
                is_current_return=True).exclude(pk=locked.pk).update(is_current_return=False, updated_at=timezone.now())
            locked.is_current_return = True
            locked.status = QualityReworkCase.Status.WAITING_REWORK
            # Only attach the known identity. Do NOT recreate return allocations
            # or invoke the return service: the original quantity was reversed.
            locked.save(update_fields=["process_card", "return_round", "is_current_return", "status", "updated_at"])
        if locked.status != QualityReworkCase.Status.WAITING_REWORK:
            raise ValueError("只有待返工记录可以重新出货。")
        if not locked.process_card_id:
            raise ValueError("请先为该退货记录绑定流程卡。")
        card = active_process_card(locked.process_card)
        if card.status == ProcessCard.Status.CANCELLED:
            raise ValueError("当前流程卡已作废，不能重新出货。")
        binding = (
            ProcessCardUnitBinding.objects.select_for_update()
            .filter(process_card=card)
            .first()
        )
        if binding is None:
            raise ValueError("流程卡缺少物理批次绑定，请先补齐。")
        quantity = int(piece_quantity or locked.affected_quantity or binding.piece_quantity)
        weight = Decimal(net_weight_kg or locked.affected_weight_kg or binding.net_weight_kg)
        if quantity < 1 or weight <= 0:
            raise ValueError("重新出货数量和净重必须大于0。")
        actual_date = shipment_date if shipment_date is not None else timezone.localdate()
        backfill_reason = str(notes or "").strip() if actual_date and actual_date < timezone.localdate() else ""
        batch = QualityShipmentBatch.objects.create(
            shipment_date=actual_date,
            order=card.order,
            product_specification=card.product_specification,
            product_name_snapshot=card.product_name_snapshot or card.order.product_name,
            specification_snapshot=card.specification_snapshot or card.order.specification,
            material_snapshot=card.material_snapshot or card.order.material,
            unit_weight_g=card.unit_weight_g,
            single_batch_net_weight_kg=weight,
            process_card_shipment_quantity=quantity,
            product_batch_count=1,
            pieces_per_batch=quantity,
            backfill_reason=backfill_reason,
            notes=str(notes or "").strip(),
            created_by=created_by,
        )
        source_allocations = list(
            locked.shipment_allocations.select_related(
                "shipment_line__order",
                "shipment_line__process_card__order",
                "shipment_order_allocation__order",
            ).order_by(
                "shipment_line_id",
                "shipment_order_allocation__sequence",
                "id",
            )
        )
        if source_allocations:
            source_rows = []
            for allocation in source_allocations:
                source_line = allocation.shipment_line
                shipment_order_allocation = (
                    allocation.shipment_order_allocation
                )
                source_order = (
                    shipment_order_allocation.order
                    if shipment_order_allocation is not None
                    else source_line.order
                    or (
                        source_line.process_card.order
                        if source_line.process_card_id
                        else None
                    )
                )
                if source_order is not None:
                    source_rows.append(
                        {
                            "order": source_order,
                            "piece_quantity": int(allocation.piece_quantity),
                            "is_overflow": bool(
                                shipment_order_allocation
                                and shipment_order_allocation.is_overflow
                            ),
                        }
                    )
        else:
            source_rows = [
                {
                    "order": card.order,
                    "piece_quantity": int(
                        locked.affected_quantity or quantity
                    ),
                    "is_overflow": False,
                }
            ]
        if not source_rows:
            source_rows = [
                {
                    "order": card.order,
                    "piece_quantity": quantity,
                    "is_overflow": False,
                }
            ]
        if quantity < len(source_rows):
            raise ValueError("重新出货数量过小，无法保持原订单分配。")
        original_total = sum(item["piece_quantity"] for item in source_rows)
        remaining_quantity = quantity
        allocated_quantities = []
        for index, item in enumerate(source_rows):
            source_quantity = item["piece_quantity"]
            if index == len(source_rows) - 1:
                allocated = remaining_quantity
            else:
                allocated = max(
                    1,
                    int(
                        (
                            Decimal(quantity)
                            * Decimal(source_quantity)
                            / Decimal(original_total)
                        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    ),
                )
                allocated = min(
                    allocated,
                    remaining_quantity - (len(source_rows) - index - 1),
                )
            allocated_quantities.append(allocated)
            remaining_quantity -= allocated
        allocated_weights = split_allocation_weights(
            weight, allocated_quantities
        )
        unit_weight = card.unit_weight_g or (
            weight * Decimal("1000") / Decimal(quantity)
        ).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
        created_line = QualityShipmentLine.objects.create(
            batch=batch,
            process_card=card,
            order=card.order,
            product_specification=(
                card.product_specification or card.order.product_specification
            ),
            specification_snapshot=(
                card.specification_snapshot or card.order.specification
            ),
            material_snapshot=(card.material_snapshot or card.order.material),
            net_weight_kg=weight,
            piece_quantity=quantity,
            unit_weight_g_snapshot=unit_weight,
            single_batch_net_weight_kg=weight,
            process_card_shipment_quantity=quantity,
            product_batch_count=1,
            pieces_per_batch=quantity,
            notes=(
                f"退货返工 {locked.case_no} "
                f"第{locked.return_round or 1}次重新出货"
            ),
        )
        # Model validation may derive pieces from rounded kg/g.  The return
        # quantity is the immutable physical fact and must remain exact.
        if created_line.piece_quantity != quantity:
            QualityShipmentLine.objects.filter(pk=created_line.pk).update(
                piece_quantity=quantity, updated_at=timezone.now()
            )
            created_line.piece_quantity = quantity
        cursor = 0
        reship_order_ids = set()
        for sequence, (source_row, allocated, allocated_weight) in enumerate(
            zip(source_rows, allocated_quantities, allocated_weights), start=1
        ):
            target_order = source_row["order"]
            QualityShipmentOrderAllocation.objects.create(
                shipment_line=created_line,
                order=target_order,
                sequence=sequence,
                piece_start=cursor,
                piece_end=cursor + allocated,
                piece_quantity=allocated,
                net_weight_kg=allocated_weight,
                is_overflow=source_row["is_overflow"],
                order_no_snapshot=target_order.order_no,
                item_no_snapshot=target_order.item_no,
                specification_snapshot=target_order.specification,
                material_snapshot=target_order.material,
            )
            cursor += allocated
            reship_order_ids.add(target_order.pk)
        QualityShipmentBatch.objects.filter(pk=batch.pk).update(
            status=QualityShipmentBatch.Status.CONFIRMED,
            updated_at=timezone.now(),
        )
        batch.status = QualityShipmentBatch.Status.CONFIRMED
        if inspectors:
            batch.inspectors.set(inspectors)
            batch.inspector = inspectors[0]
            batch.save(update_fields=["inspector", "updated_at"])
        binding.shipment_batch = batch
        binding.shipment_unit_no = 1
        binding.piece_quantity = quantity
        binding.net_weight_kg = weight
        binding.save(
            update_fields=[
                "shipment_batch", "shipment_unit_no", "piece_quantity",
                "net_weight_kg", "updated_at",
            ]
        )
        locked.status = QualityReworkCase.Status.RESHIPPED
        locked.closed_on = actual_date
        locked.reshipment_batch = batch
        locked.save(
            update_fields=[
                "status", "closed_on", "reshipment_batch", "updated_at",
            ]
        )
        card.refresh_shipping_status()
        sync_order_status_from_delivery(
            reship_order_ids,
            source="SHIPMENT",
            operator=created_by,
            reason_prefix=f"退货返工 {locked.case_no} 已重新出货。",
        )
        return batch


def order_delivery_totals(order_ids: Iterable[int]) -> dict[int, dict[str, int]]:
    """Expose gross transport work and current effective delivered quantities."""

    ids = {int(value) for value in order_ids if value is not None}
    breakdown = {}
    effective = delivered_quantities_by_order(ids, breakdown=breakdown)
    result = {
        order_id: {
            "gross_shipped_quantity": 0,
            "returned_quantity": 0,
            "effective_delivered_quantity": effective.get(order_id, 0),
        }
        for order_id in ids
    }
    allocation_totals = (
        QualityShipmentOrderAllocation.objects.filter(
            shipment_line__batch__status=QualityShipmentBatch.Status.CONFIRMED,
            order_id__in=ids,
        )
        .values("order_id")
        .annotate(total=Sum("piece_quantity"))
    )
    for row in allocation_totals:
        result[row["order_id"]]["gross_shipped_quantity"] += int(
            row["total"] or 0
        )
    # Safe rolling-upgrade fallback for a confirmed historical line that has
    # not yet received its migration allocation.
    lines = (
        QualityShipmentLine.objects.filter(
            batch__status=QualityShipmentBatch.Status.CONFIRMED,
            order_allocations__isnull=True,
        )
        .filter(Q(order_id__in=ids) | Q(process_card__order_id__in=ids))
        .select_related("process_card")
    )
    for line in lines:
        order_id = line.order_id or (line.process_card.order_id if line.process_card_id else None)
        if order_id in result:
            result[order_id]["gross_shipped_quantity"] += shipment_line_piece_quantity(line)
    for shipment in QualityShipment.objects.filter(order_id__in=ids).only(
        "order_id", "shipped_quantity"
    ):
        result[shipment.order_id]["gross_shipped_quantity"] += int(
            shipment.shipped_quantity or 0
        )
    for order_id, values in result.items():
        values["returned_quantity"] = breakdown[order_id]["effective_returns"]
    return result


def sync_order_status_from_delivery(
    order_ids: Iterable[int],
    *,
    source: str,
    operator=None,
    reason_prefix: str = "",
) -> dict[int, str]:
    """Synchronize completed/reopened states from the net effective delivery.

    Cancelled orders are deliberately never changed.  Every real transition
    goes through the orders audit service; unchanged states create no noise.
    """

    from orders.models import OrderStatusChange
    from orders.services import transition_order_status

    ids = sorted({int(value) for value in order_ids if value is not None})
    if not ids:
        return {}
    if source not in OrderStatusChange.Source.values:
        raise ValueError("无效的订单状态联动来源。")
    orders = {
        item.pk: item
        for item in QualityOrder.objects.select_for_update()
        .filter(pk__in=ids)
        .order_by("pk")
    }
    delivered = delivered_quantities_by_order(ids)
    result = {}
    for order_id in ids:
        order = orders.get(order_id)
        if order is None or order.status == QualityOrder.Status.CANCELLED:
            continue
        effective = int(delivered.get(order_id, 0))
        required = int(order.order_quantity or 0)
        target = (
            QualityOrder.Status.COMPLETED
            if effective >= required
            else QualityOrder.Status.OPEN
        )
        if target == QualityOrder.Status.OPEN and order.status != QualityOrder.Status.COMPLETED:
            result[order_id] = order.status
            continue
        if target == order.status:
            result[order_id] = order.status
            continue
        prefix = str(reason_prefix or "").strip()
        detail = (
            f"有效出货 {effective} 件，订单数量 {required} 件，"
            + ("已达到订单数量。" if target == QualityOrder.Status.COMPLETED else
               "有效交付不足，订单重新进入进行中。" if source == OrderStatusChange.Source.SYSTEM else
               "因退货回落，订单重新进入进行中。")
        )
        updated = transition_order_status(
            order,
            target,
            source=source,
            reason=" ".join(value for value in (prefix, detail) if value),
            operator=operator,
        )
        result[order_id] = updated.status
    return result
