"""Receive confirmed whole physical returns without booking another return."""
import hashlib
import json

from django.db import transaction
from django.db.models import F, Prefetch
from django.utils import timezone

from orders.models import ProductSpecification
from quality.models import QualityReworkCase, QualityShipmentBatch, QualityShipmentLine
from quality.services import PENDING_RETURN_STATUSES, shipment_unit_allocations

from .models import InventoryBatch, InventoryLocation, InventoryProduct
from .services import create_inventory_receipt


def prepare_return_receipt(case_ids):
    ids = sorted(set(case_ids))
    cases = list(QualityReworkCase.objects.filter(pk__in=ids).select_related(
        "shipment_batch", "process_card",
    ).prefetch_related(
        Prefetch("shipment_batch__lines", queryset=QualityShipmentLine.objects.select_related(
            "order", "process_card__order",
        ).prefetch_related("order_allocations__order").order_by("id")),
        "shipment_allocations__shipment_order_allocation__order", "attempts",
    ).order_by("id"))
    if len(cases) != len(ids) or not cases:
        raise ValueError("至少一条退货记录不存在，请刷新核对。")
    existing = InventoryBatch.objects.filter(source_return_case__shipment_batch_id__in={c.shipment_batch_id for c in cases})
    received = set(existing.filter(source_return_case_id__in=ids)
                   .values_list("source_return_case_id", flat=True))
    receipts_by_unit = {(batch_id, unit): case_id for batch_id, unit, case_id in existing.values_list(
        "source_return_case__shipment_batch_id", "source_return_case__shipment_unit_no", "source_return_case_id")}
    products = set()
    units = set()
    rows = []
    for case in cases:
        package = (case.shipment_batch_id, case.shipment_unit_no)
        if (case.origin != QualityReworkCase.Origin.CUSTOMER_RETURN
                or case.status not in PENDING_RETURN_STATUSES
                or case.reshipment_batch_id or any(a.status != "CANCELLED" for a in case.attempts.all())
                or not all(package) or package in units or not case.affected_quantity
                or case.shipment_batch.status != QualityShipmentBatch.Status.CONFIRMED
                or case.shipment_batch.supplement_kind):
            raise ValueError(f"{case.case_no} 不是可原样入库的独立整批退货，请核对实际处理及包号。")
        units.add(package)
        if package in receipts_by_unit and receipts_by_unit[package] != case.pk:
            raise ValueError(f"{case.case_no} 对应的原实物包已经入库，不能重复登记。")
        group, source = shipment_unit_allocations(
            case.shipment_batch, case.shipment_unit_no, lines=list(case.shipment_batch.lines.all()),
        )
        identities = {(line.product_specification_id, line.specification_snapshot, line.material_snapshot)
                      for line in {entry["shipment_line"] for entry in source}}
        if (len(identities) != 1
                or case.affected_quantity != group["pieces_per_batch"]):
            raise ValueError(f"{case.case_no} 的产品或整包件数不明确，不能入库。")
        product_id, specification, material = identities.pop()
        if not all((product_id, specification, material)):
            raise ValueError(f"{case.case_no} 缺少明确的产品档案或规格材质快照。")
        products.add((product_id, specification, material))
        recorded = list(case.shipment_allocations.all())
        allocations = []
        for row in recorded:
            order = row.shipment_order_allocation.order if row.shipment_order_allocation_id else None
            allocations.append({"order_id": order.pk, "order_no": order.order_no, "item_no": order.item_no,
                                "quantity": row.piece_quantity} if order else {"quantity": row.piece_quantity})
        rows.append({
            "id": case.pk, "return_no": case.case_no, "date": str(case.opened_on),
            "shipment_no": case.shipment_batch.shipment_no, "unit_no": case.shipment_unit_no,
            "card_no": case.process_card.card_no if case.process_card_id else "",
            "quantity": case.affected_quantity, "product_id": product_id,
            "specification": specification, "material": material,
            "allocations": allocations,
            "received": case.pk in received,
        })
    if len(products) != 1:
        raise ValueError("本次批量入库必须是同一产品档案。")
    return rows, products.pop()


def return_receipt_token(rows, location_code, customer_only, received_on):
    return hashlib.sha256(json.dumps(
        [rows, location_code, customer_only, str(received_on)], sort_keys=True,
    ).encode()).hexdigest()


@transaction.atomic
def receive_customer_returns(*, case_ids, customer_only, received_on, token, user):
    # Acquire the SQLite writer before recomputing the preview. Recheck all facts
    # in one transaction; no package is booked if any one has changed.
    InventoryLocation.objects.filter(pk=0).update(label=F("label"))
    source_ids = QualityReworkCase.objects.filter(pk__in=case_ids).order_by().values("shipment_batch_id")
    list(QualityShipmentBatch.objects.select_for_update().filter(pk__in=source_ids).order_by("id").values_list("id", flat=True))
    rows, (product_id, specification, material) = prepare_return_receipt(case_ids)
    if all(row["received"] for row in rows):
        raise ValueError("这些退货已入库，请查看已有库存批次；没有重复写入。")
    if any(row["received"] for row in rows):
        raise ValueError("部分退货已经入库，请重新选择未入库批次。")
    if return_receipt_token(rows, "K10", customer_only, received_on) != token:
        raise ValueError("预览已变化，请重新核对批次和件数。")
    if received_on > timezone.localdate():
        raise ValueError("实际入库日期不能在未来。")
    if any(str(received_on) < row["date"] for row in rows):
        raise ValueError("实际入库日期不能早于该批的实退日期。")
    location, _ = InventoryLocation.objects.select_for_update().get_or_create(code="K10", defaults={
        "rack_code": "K10", "rack_type": InventoryLocation.RackType.LARGE,
        "level_no": 1, "position_no": 1, "label": "K10 大铁框",
        "allows_basket": True, "allows_bag": True, "allows_multiple_containers": True,
    })
    if not location.is_active or not location.allows_multiple_containers or not location.allows_bag:
        raise ValueError("K10 不是启用的成品共享库位，不能写入。")
    spec = ProductSpecification.objects.filter(pk=product_id, is_active=True).first()
    def key(s, m):
        return (s.strip().casefold(), m.strip().casefold())
    if not spec or key(spec.specification, spec.material) != key(specification, material):
        raise ValueError("原包产品快照与现行档案不一致，不能自动入库。")
    if location.inventory_containers.exclude(
        batch__product__product_specification_id=product_id, batch__customer_only__iexact=customer_only,
    ).exists():
        raise ValueError("铁框内已有其他产品或不同限定客户的库存，请核对现场后再入库。")
    options = list(InventoryProduct.objects.filter(product_specification_id=product_id)[:2])
    if len(options) > 1 or (options and (not options[0].is_active or
            key(options[0].specification, options[0].material) != key(specification, material))):
        raise ValueError("该产品关联多个或停用的库存档案，不能自动合并。")
    if not options:
        if InventoryProduct.objects.filter(
            specification__iexact=specification, material__iexact=material,
        ).exists():
            raise ValueError("存在同规格材质但未明确关联的库存档案，不能猜配。")
        options = [InventoryProduct.objects.create(
            product_specification=spec, product_name=spec.product_name,
            specification=spec.specification, material=spec.material,
        )]
    receipts = []
    for row in rows:
        item = create_inventory_receipt({
            "product_id": options[0].pk, "location_id": location.pk,
            "container_type": "BAG", "quantity": row["quantity"], "received_on": received_on,
            "source_type": InventoryBatch.SourceType.CUSTOMER_RETURN,
            "source_return_case_id": row["id"],
            "source_note": f'{row["return_no"]} · {row["shipment_no"]}/{row["unit_no"]}',
            "quality_status": InventoryBatch.QualityStatus.FAILED, "customer_only": customer_only,
        }, created_by=user)
        receipts.append({"return_no": row["return_no"], "batch_no": item.batch.batch_no, "container": item.container_code, "quantity": item.quantity})
    return receipts
