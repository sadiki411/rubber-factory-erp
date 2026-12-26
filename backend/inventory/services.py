import hashlib
import json

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone

from orders.models import ProductSpecification
from quality.unit_weights import remember_confirmed_product_unit_weight

from .models import (
    InventoryBatch,
    InventoryContainer,
    InventoryLocation,
    InventoryOutbound,
    InventoryOutboundLine,
    InventoryProduct,
    InventoryTransaction,
    InventoryTopUp,
)


def bootstrap_inventory_locations():
    """Create the fixed physical positions requested for the nine shelves."""
    created = 0
    for rack_number in range(1, 10):
        rack_code = f"K{rack_number:02d}"
        if rack_number <= 6:
            rack_type = InventoryLocation.RackType.LARGE
            level_count, position_count = 4, 5
            allows_basket, allows_bag = True, True
        else:
            rack_type = InventoryLocation.RackType.SMALL
            level_count, position_count = 5, 2
            allows_basket, allows_bag = False, True
        for level_no in range(1, level_count + 1):
            for position_no in range(1, position_count + 1):
                code = f"{rack_code}-L{level_no:02d}-P{position_no:02d}"
                _, was_created = InventoryLocation.objects.get_or_create(
                    code=code,
                    defaults={
                        "rack_code": rack_code,
                        "rack_type": rack_type,
                        "level_no": level_no,
                        "position_no": position_no,
                        "label": f"{rack_code} 第{level_no}层 第{position_no}位",
                        "allows_basket": allows_basket,
                        "allows_bag": allows_bag,
                    },
                )
                created += int(was_created)
    InventoryLocation.objects.get_or_create(
        code="F01-FRIDGE",
        defaults={
            "rack_code": "F01",
            "rack_type": InventoryLocation.RackType.FRIDGE,
            "label": "冰箱",
            "allows_basket": False,
            "allows_bag": False,
        },
    )
    return created


def _make_batch_no():
    prefix = timezone.localdate().strftime("INV-%Y%m%d")
    last = InventoryBatch.objects.filter(batch_no__startswith=prefix).order_by("-batch_no").values_list("batch_no", flat=True).first()
    sequence = int(last.rsplit("-", 1)[-1]) + 1 if last else 1
    return f"{prefix}-{sequence:04d}"


def _make_container_code():
    prefix = timezone.localdate().strftime("CT-%Y%m%d")
    last = InventoryContainer.objects.filter(container_code__startswith=prefix).order_by("-container_code").values_list("container_code", flat=True).first()
    sequence = int(last.rsplit("-", 1)[-1]) + 1 if last else 1
    return f"{prefix}-{sequence:04d}"


def _matching_product_specification(product):
    specification = str(product.specification or "").strip()
    material = str(product.material or "").strip()
    if not specification or not material:
        return None
    queryset = ProductSpecification.objects.filter(
        is_active=True,
        specification__iexact=specification,
        material__iexact=material,
    )
    matches = list(queryset[:2])
    return matches[0] if len(matches) == 1 else None


def _product_from_payload(data):
    product_id = data.get("product_id")
    if product_id:
        product = InventoryProduct.objects.get(pk=product_id, is_active=True)
    else:
        product_data = data.get("product") or {}
        identity = {
            field: str(product_data.get(field) or "").strip()
            for field in ("product_code", "specification", "material")
        }
        defaults = dict(
            product_name=product_data.get("product_name", ""),
            unit_weight_g=product_data.get("unit_weight_g"),
            product_specification=product_data.get("product_specification"),
            notes=product_data.get("notes", ""),
        )
        if identity["product_code"] or identity["specification"]:
            # A repeat receipt creates another batch/container, not another
            # product. Match the database's exact three-field identity only;
            # never merge different materials/codes or rewrite old metadata.
            product, _ = InventoryProduct.objects.get_or_create(**identity, defaults=defaults)
        else:
            # Name-only temporary products have no unique identity to reuse.
            product = InventoryProduct.objects.create(**identity, **defaults)
        if not product.is_active:
            raise ValueError("相同产品资料已停用，请先确认产品资料后再入库。")

    fields = []
    if not product.product_specification_id:
        matched = _matching_product_specification(product)
        if matched:
            product.product_specification = matched
            fields.append("product_specification")
    unit_weight_g = data.get("unit_weight_g")
    if unit_weight_g is None:
        unit_weight_g = (data.get("product") or {}).get("unit_weight_g")
    if unit_weight_g is not None and product.unit_weight_g != unit_weight_g:
        product.unit_weight_g = unit_weight_g
        fields.append("unit_weight_g")
    if fields:
        product.save(update_fields=[*fields, "updated_at"])
    return product, unit_weight_g


@transaction.atomic
def create_inventory_receipt(data, *, created_by):
    location = InventoryLocation.objects.select_for_update().get(pk=data["location_id"])
    if not location.is_active:
        raise ValueError("目标库位已停用。")
    if location.code == "K10" and not data.get("source_return_case_id"):
        raise ValueError("K10 专用于已核对的客户实退，请使用退货分批入库。")
    container_type = data["container_type"]
    if container_type == InventoryContainer.ContainerType.BASKET and not location.allows_basket:
        raise ValueError("小货架固定为袋位，不允许放筐。")
    if container_type == InventoryContainer.ContainerType.BAG and not location.allows_bag:
        raise ValueError("该库位不允许放袋。")
    if (
        not location.allows_multiple_containers
        and InventoryContainer.objects.filter(location=location, status=InventoryContainer.Status.ACTIVE).exists()
    ):
        raise ValueError("目标库位已经有在用容器。")
    product, entered_unit_weight_g = _product_from_payload(data)
    received_on = data.get("received_on") or timezone.localdate()
    if entered_unit_weight_g is not None and product.product_specification_id:
        remember_confirmed_product_unit_weight(
            product_specification_id=product.product_specification_id,
            unit_weight_g=entered_unit_weight_g,
            created_by=created_by,
            measured_on=received_on,
            note="由库存入库确认自动保存的产品单重",
            backfill_reason="库存入库记录",
        )
    batch = InventoryBatch.objects.create(
        batch_no=data.get("batch_no") or _make_batch_no(),
        product=product,
        received_on=received_on,
        source_type=data.get("source_type") or InventoryBatch.SourceType.MANUAL,
        source_note=str(data.get("source_note") or "").strip(),
        source_return_case_id=data.get("source_return_case_id"),
        customer_only=data.get("customer_only", ""),
        quality_status=data.get("quality_status") or InventoryBatch.QualityStatus.WAITING,
        inspector_id=data.get("inspector_id"),
        inspected_on=data.get("inspected_on"),
        notes=str(data.get("notes") or "").strip(),
    )
    container = InventoryContainer.objects.create(
        container_code=data.get("container_code") or _make_container_code(),
        batch=batch,
        container_type=container_type,
        location=location,
        bag_count=data.get("bag_count") or 1,
        pieces_per_bag=data.get("pieces_per_bag"),
        quantity=data["quantity"],
        notes=str(data.get("notes") or "").strip(),
    )
    InventoryTransaction.objects.create(
        transaction_type=InventoryTransaction.TransactionType.RECEIPT,
        batch=batch,
        container=container,
        quantity=container.quantity,
        to_location=location,
        reason="客户实退批次入库（不再次回冲）" if batch.source_return_case_id else "库存直接入库",
        created_by=created_by,
    )
    return container


def _inventory_product_snapshot(product):
    return " / ".join(filter(None, [
        str(product.product_code or "").strip(),
        str(product.product_name or "").strip(),
        str(product.specification or "").strip(),
        str(product.material or "").strip(),
        f"{product.unit_weight_g}g" if product.unit_weight_g is not None else "",
    ])) or f"产品#{product.pk}"


class InventoryTopUpConflict(ValueError):
    pass


def top_up_product_identity(product):
    return {"id": product.pk, **{field: getattr(product, field) for field in ("product_code", "product_name", "specification", "material")}}


@transaction.atomic
def top_up_inventory_container(container_id, data, *, created_by):
    """Increase one existing balance and retain an independent receipt fact."""
    payload = {key: value for key, value in data.items() if key != "request_id"}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    previous = InventoryTopUp.objects.select_related("transaction").filter(request_id=data["request_id"]).first()
    if previous:
        if previous.transaction.container_id != container_id or previous.transaction.created_by_id != created_by.pk or previous.payload_hash != digest:
            raise InventoryTopUpConflict("这次提交编号已用于其他内容，请刷新后重新核对，不能重复增加库存。")
        return InventoryContainer.objects.get(pk=container_id), previous, True

    container = InventoryContainer.objects.select_for_update().select_related("batch__product", "location").get(pk=container_id)
    batch = InventoryBatch.objects.select_for_update().select_related("product").get(pk=container.batch_id)
    if batch.source_return_case_id:
        raise ValueError("此容器对应独立退货批次，其他货物请单独登记入库。")
    if container.status != InventoryContainer.Status.ACTIVE or container.quantity <= 0 or not container.location_id:
        raise ValueError("只能给当前在库的筐或袋追加入库；已空、已关闭的容器请重新办理直接入库。")
    if not container.location.is_active or not batch.product.is_active:
        raise ValueError("库位或产品资料已停用，请先核对后再追加。")
    if (container.updated_at != data["expected_updated_at"] or container.quantity != data["expected_quantity"]
            or container.location_id != data["expected_location_id"]
            or top_up_product_identity(batch.product) != data["product_identity"]):
        raise InventoryTopUpConflict("原库存数量、库位或产品资料已变化，请关闭窗口刷新后重新核对；本次未追加。")
    if batch.quality_status != data["quality_status"]:
        raise InventoryTopUpConflict("本次追加与原筐检验状态不同，不能混放；请核对状态或另选空库位入库。")
    from quality.models import QualityEmployee
    inspector = None
    if data.get("inspector_id"):
        inspector = QualityEmployee.objects.filter(pk=data["inspector_id"], is_active=True).first()
        if not inspector:
            raise ValueError("本次品检员不存在或已停用，请重新选择。")
    quantity_after = container.quantity + data["quantity"]
    if quantity_after > 2147483647:
        raise ValueError("追加后数量超过系统支持范围，请核对填写的件数。")
    bag_count_after = data.get("bag_count") or container.bag_count
    changed = InventoryContainer.objects.filter(pk=container.pk, updated_at=data["expected_updated_at"], quantity=data["expected_quantity"]).update(
        quantity=quantity_after, bag_count=bag_count_after, updated_at=timezone.now(),
    )
    if changed != 1:
        raise InventoryTopUpConflict("库存正在被其他操作更新，请刷新后重新核对；本次未追加。")
    entry = InventoryTransaction.objects.create(
        transaction_type=InventoryTransaction.TransactionType.RECEIPT,
        batch=batch, container=container, quantity=data["quantity"], to_location=container.location,
        reason="追加入库" + (f"：{data['notes']}" if data.get("notes") else ""), created_by=created_by,
    )
    receipt = InventoryTopUp.objects.create(
        request_id=data["request_id"], payload_hash=digest, transaction=entry,
        received_on=data["received_on"], inspector=inspector, inspector_name=inspector.name if inspector else "",
        inspected_on=data.get("inspected_on"), quality_status=data["quality_status"],
        product_snapshot=top_up_product_identity(batch.product),
        quantity_before=container.quantity, quantity_after=quantity_after,
        bag_count_before=container.bag_count, bag_count_after=bag_count_after,
    )
    container.refresh_from_db()
    return container, receipt, False


@transaction.atomic
def correct_inventory_container_product(container, data, *, created_by):
    """Correct or replace the product attached to one received inventory batch."""

    container = (
        InventoryContainer.objects.select_for_update()
        .select_related("batch__product", "location")
        .get(pk=container.pk)
    )
    batch = container.batch
    previous_product = batch.product
    replacement_id = data.get("replacement_product_id")
    if replacement_id:
        try:
            product = InventoryProduct.objects.select_for_update().get(pk=replacement_id, is_active=True)
        except InventoryProduct.DoesNotExist as exc:
            raise ValueError("选择的已有产品不存在或已停用。") from exc
    else:
        product = InventoryProduct.objects.select_for_update().get(pk=previous_product.pk)

    identity_changed = False
    changed_fields = []
    for field in ("product_code", "product_name", "specification", "material"):
        if field not in data:
            continue
        value = str(data.get(field) or "").strip()
        if getattr(product, field) != value:
            setattr(product, field, value)
            changed_fields.append(field)
            identity_changed = identity_changed or field in {"specification", "material"}

    if "unit_weight_g" in data and product.unit_weight_g != data.get("unit_weight_g"):
        product.unit_weight_g = data.get("unit_weight_g")
        changed_fields.append("unit_weight_g")

    if identity_changed:
        product.product_specification = None
        matched = _matching_product_specification(product)
        if matched:
            product.product_specification = matched
        changed_fields.append("product_specification")

    if changed_fields:
        try:
            product.save(update_fields=[*dict.fromkeys(changed_fields), "updated_at"])
        except DjangoValidationError as exc:
            messages = getattr(exc, "messages", None) or [str(exc)]
            raise ValueError("；".join(messages)) from exc

    if batch.product_id != product.pk:
        batch.product = product
        batch.save(update_fields=["product", "updated_at"])

    entered_weight = data.get("unit_weight_g") if "unit_weight_g" in data else None
    if entered_weight is not None and product.product_specification_id:
        remember_confirmed_product_unit_weight(
            product_specification_id=product.product_specification_id,
            unit_weight_g=entered_weight,
            created_by=created_by,
            measured_on=batch.received_on,
            note="由库存产品资料更正自动保存的产品单重",
            backfill_reason="库存产品资料更正",
        )

    before_text = _inventory_product_snapshot(previous_product)
    after_text = _inventory_product_snapshot(product)
    operator_reason = str(data.get("reason") or "").strip()
    reason = f"库存产品资料更正：{before_text} -> {after_text}"
    if operator_reason:
        reason = f"{reason}；说明：{operator_reason}"
    InventoryTransaction.objects.create(
        transaction_type=InventoryTransaction.TransactionType.ADJUST,
        batch=batch,
        container=container,
        quantity=0,
        from_location=container.location,
        to_location=container.location,
        reason=reason[:500],
        created_by=created_by,
    )
    return container


@transaction.atomic
def set_inventory_container_quality(container, data, *, created_by):
    container = InventoryContainer.objects.select_for_update().get(pk=container.pk)
    if container.status != InventoryContainer.Status.ACTIVE or container.quantity <= 0:
        raise ValueError("已空或已关闭的容器不能更改质量状态，请选择当前在库容器。")
    batch = InventoryBatch.objects.select_for_update().get(pk=container.batch_id)
    before = (batch.quality_status, batch.inspector_id, batch.inspected_on)
    after = (data["quality_status"], data.get("inspector_id"), data.get("inspected_on"))
    if before == after:
        return container
    before_label = batch.get_quality_status_display()
    batch.quality_status, batch.inspector_id, batch.inspected_on = after
    batch.save(update_fields=["quality_status", "inspector", "inspected_on", "updated_at"])
    InventoryTransaction.objects.create(
        transaction_type=InventoryTransaction.TransactionType.QUALITY,
        batch=batch, container=container, quantity=0,
        from_location=container.location, to_location=container.location,
        reason=(f"质量状态：{before_label} -> {batch.get_quality_status_display()}；"
                f"品检员ID：{before[1] or '未登记'} -> {after[1] or '未登记'}；"
                f"检验日期：{before[2] or '未登记'} -> {after[2] or '未登记'}"),
        created_by=created_by,
    )
    return container


@transaction.atomic
def move_inventory_container(container, target_location, *, created_by, reason=""):
    container = InventoryContainer.objects.select_for_update().select_related("batch", "location").get(pk=container.pk)
    target_location = InventoryLocation.objects.select_for_update().get(pk=target_location.pk)
    if container.status != InventoryContainer.Status.ACTIVE:
        raise ValueError("已空或已关闭的容器不能移库。")
    if not target_location.is_active:
        raise ValueError("目标库位已停用。")
    if target_location.code == "K10" and (not container.batch.source_return_case_id or target_location.inventory_containers.exclude(
        batch__product_id=container.batch.product_id, batch__customer_only__iexact=container.batch.customer_only,
    ).exists()):
        raise ValueError("K10 只能放同一产品和限定客户的独立退货批次。")
    if container.location_id == target_location.pk:
        raise ValueError("目标库位与当前位置相同。")
    if container.container_type == InventoryContainer.ContainerType.BASKET and not target_location.allows_basket:
        raise ValueError("目标库位不允许放筐。")
    if container.container_type == InventoryContainer.ContainerType.BAG and not target_location.allows_bag:
        raise ValueError("目标库位不允许放袋。")
    if (
        not target_location.allows_multiple_containers
        and InventoryContainer.objects.filter(location=target_location, status=InventoryContainer.Status.ACTIVE).exclude(pk=container.pk).exists()
    ):
        raise ValueError("目标库位已经有在用容器。")
    previous = container.location
    container.location = target_location
    container.save(update_fields=["location", "updated_at"])
    InventoryTransaction.objects.create(
        transaction_type=InventoryTransaction.TransactionType.MOVE,
        batch=container.batch,
        container=container,
        quantity=0,
        from_location=previous,
        to_location=target_location,
        reason=reason or "库存移库",
        created_by=created_by,
    )
    return container


@transaction.atomic
def create_inventory_outbound(data, *, created_by):
    outbound_no = str(data.get("outbound_no") or "").strip() or f"OUT-{timezone.localdate():%Y%m%d}-{InventoryOutbound.objects.count() + 1:04d}"
    outbound = InventoryOutbound.objects.create(
        outbound_no=outbound_no,
        order_id=data.get("order_id"),
        shipment_ref=str(data.get("shipment_ref") or "").strip(),
        note=str(data.get("note") or "").strip(),
        created_by=created_by,
    )
    for row in data["lines"]:
        try:
            container = InventoryContainer.objects.select_for_update().select_related("batch", "batch__product", "location").get(pk=row["container_id"])
        except InventoryContainer.DoesNotExist as exc:
            raise ValueError("库存容器不存在，请刷新后重新选择。") from exc
        quantity = int(row["quantity"])
        if container.status != InventoryContainer.Status.ACTIVE or container.quantity <= 0:
            raise ValueError(f"容器 {container.container_code} 已空或已关闭，请刷新后重新选择。")
        # Manual warehouse outbound also covers temporary/WIP stock. It is
        # not a quality approval or a customer shipment; retain the real grade.
        if container.batch.quality_status == InventoryBatch.QualityStatus.HOLD:
            raise ValueError(f"容器 {container.container_code} 已冻结，请先核实并解除冻结后再出库。")
        if quantity > container.quantity:
            raise ValueError(f"容器 {container.container_code} 可用数量只有 {container.quantity}。")
        source_location = container.location
        product = container.batch.product
        InventoryOutboundLine.objects.create(
            outbound=outbound, container=container, quantity=quantity,
            source_snapshot={
                "product_id": product.product_specification_id, "stock_id": product.pk,
                "specification": product.specification, "material": product.material,
                "quality_status": container.batch.quality_status, "batch_no": container.batch.batch_no,
                "location": source_location.code if source_location else "",
                "restricted": bool(container.batch.customer_only or container.batch.source_return_case_id),
            },
        )
        remaining = container.quantity - quantity
        if remaining == 0:
            container.quantity = 0
            container.status = InventoryContainer.Status.EMPTY
            container.location = None
        else:
            container.quantity = remaining
        container.save(update_fields=["quantity", "status", "location", "updated_at"])
        InventoryTransaction.objects.create(
            transaction_type=InventoryTransaction.TransactionType.OUTBOUND,
            batch=container.batch,
            container=container,
            quantity=quantity,
            from_location=source_location,
            outbound=outbound,
            reason=f"库存出库（出库时状态：{container.batch.get_quality_status_display()}）",
            created_by=created_by,
        )
    return outbound


def product_availability(*, product_specification_id=None, product_code="", specification="", material=""):
    products = InventoryProduct.objects.filter(is_active=True)
    if product_specification_id:
        products = products.filter(product_specification_id=product_specification_id)
        if not products.exists():
            products = InventoryProduct.objects.filter(is_active=True)
            if product_code:
                products = products.filter(product_code__iexact=product_code)
            if specification:
                products = products.filter(specification__iexact=specification)
            if material:
                products = products.filter(material__iexact=material)
    else:
        if product_code:
            products = products.filter(product_code__iexact=product_code)
        if specification:
            products = products.filter(specification__iexact=specification)
        if material:
            products = products.filter(material__iexact=material)
    batches = InventoryBatch.objects.filter(product__in=products).prefetch_related("containers__location", "product")
    result = {"total_quantity": 0, "available_quantity": 0, "waiting_inspection_quantity": 0, "locations": []}
    for batch in batches:
        for container in batch.containers.all():
            if container.status != InventoryContainer.Status.ACTIVE:
                continue
            result["total_quantity"] += container.quantity
            if batch.quality_status == InventoryBatch.QualityStatus.PASSED:
                result["available_quantity"] += container.quantity
            elif batch.quality_status == InventoryBatch.QualityStatus.WAITING:
                result["waiting_inspection_quantity"] += container.quantity
            if container.location_id:
                result["locations"].append({
                    "location": container.location.code,
                    "container_code": container.container_code,
                    "quantity": container.quantity,
                    "quality_status": batch.quality_status,
                    "batch_no": batch.batch_no,
                })
    return result


def product_availability_by_orders(orders):
    """Calculate inventory availability for a page of orders in one pass.

    The matching rule intentionally mirrors ``product_availability``: an
    active product linked to the specification has priority; otherwise the
    exact non-empty product code/specification/material identity is used.
    """
    order_rows = list(orders)
    if not order_rows:
        return {}

    products = list(
        InventoryProduct.objects.filter(is_active=True).values(
            "id", "product_specification_id", "product_code", "specification", "material"
        )
    )
    by_spec = {}
    for product in products:
        if product["product_specification_id"]:
            by_spec.setdefault(product["product_specification_id"], []).append(product["id"])

    def identity_products(order):
        values = (
            str(order.product_code or "").casefold(),
            str(order.specification or "").casefold(),
            str(order.material or "").casefold(),
        )
        return [
            product["id"]
            for product in products
            if (not values[0] or str(product["product_code"] or "").casefold() == values[0])
            and (not values[1] or str(product["specification"] or "").casefold() == values[1])
            and (not values[2] or str(product["material"] or "").casefold() == values[2])
        ]

    selected = {}
    product_ids = set()
    for order in order_rows:
        product_ids_for_order = by_spec.get(order.product_specification_id) or identity_products(order)
        selected[order.pk] = set(product_ids_for_order)
        product_ids.update(product_ids_for_order)

    totals = {
        product_id: {
            "total_quantity": 0,
            "available_quantity": 0,
            "waiting_inspection_quantity": 0,
            "locations": [],
        }
        for product_id in product_ids
    }
    batches = InventoryBatch.objects.filter(product_id__in=product_ids).prefetch_related(
        "containers__location"
    )
    for batch in batches:
        aggregate = totals[batch.product_id]
        for container in batch.containers.all():
            if container.status != InventoryContainer.Status.ACTIVE:
                continue
            quantity = int(container.quantity or 0)
            aggregate["total_quantity"] += quantity
            if batch.quality_status == InventoryBatch.QualityStatus.PASSED:
                aggregate["available_quantity"] += quantity
            elif batch.quality_status == InventoryBatch.QualityStatus.WAITING:
                aggregate["waiting_inspection_quantity"] += quantity
            if container.location_id:
                aggregate["locations"].append({
                    "location": container.location.code,
                    "container_code": container.container_code,
                    "quantity": quantity,
                    "quality_status": batch.quality_status,
                    "batch_no": batch.batch_no,
                })

    result = {}
    for order in order_rows:
        value = {
            "total_quantity": 0,
            "available_quantity": 0,
            "waiting_inspection_quantity": 0,
            "locations": [],
        }
        for product_id in selected[order.pk]:
            aggregate = totals[product_id]
            for field in ("total_quantity", "available_quantity", "waiting_inspection_quantity"):
                value[field] += aggregate[field]
            value["locations"].extend(aggregate["locations"])
        result[order.pk] = value
    return result
