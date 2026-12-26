"""Trace actual shipment packages to previously issued stock. Never issue stock here."""
from collections import defaultdict
import hashlib
import json
import uuid

from django.db import transaction
from django.db.models import F, Prefetch, Q
from django.utils import timezone
from rest_framework import serializers

from orders.identities import order_customer_key
from orders.models import ProductSpecification
from quality import supplements
from quality.models import QualityOrder, QualityShipment, QualityShipmentBatch, ShipmentSupplement
from quality.serializers import QualityShipmentSerializer
from quality.services import delivered_quantities_by_order

from .models import InventoryOutboundLine, InventoryTransaction, OutboundPackage, OutboundShare


def check(condition, message):
    if not condition:
        raise serializers.ValidationError({"detail": message})


def same(a, b):
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


class LedgerQuery(serializers.Serializer):
    product_id = serializers.IntegerField(required=False, min_value=1)
    specification = serializers.CharField(required=False, max_length=200)
    material = serializers.CharField(required=False, max_length=100)
    order_no = serializers.CharField(required=False, max_length=100)
    outbound_no = serializers.CharField(required=False, max_length=80)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)


def line_query(filters=None):
    query = InventoryOutboundLine.objects.select_related(
        "outbound__order", "container__batch__product",
    ).prefetch_related(Prefetch("shares", queryset=OutboundShare.objects.select_related(
        "package__shipment", "package__batch__supplement",
    ))).order_by("-outbound__created_at", "-outbound_id", "id")
    if filters is None:
        return query
    form = LedgerQuery(data=filters)
    form.is_valid(raise_exception=True)
    p = form.validated_data
    for name, key in (("order_no", "outbound__order__order_no"), ("outbound_no", "outbound__outbound_no")):
        if name in p:
            query = query.filter(**{key + "__iexact": p[name]})
    for name, key in (("product_id", "product_specification_id"), ("specification", "specification"), ("material", "material")):
        if name in p:
            suffix = "" if name == "product_id" else "__iexact"
            query = query.filter(
                Q(**{"source_snapshot__" + name + suffix: p[name]}) |
                Q(source_snapshot__isnull=True, **{"container__batch__product__" + key + suffix: p[name]})
            )
    if "date_from" in p:
        query = query.filter(outbound__created_at__date__gte=p["date_from"])
    if "date_to" in p:
        query = query.filter(outbound__created_at__date__lte=p["date_to"])
    if "date_from" in p and "date_to" in p:
        check(p["date_from"] <= p["date_to"], "起始日期不能晚于结束日期。")
    return query


def package_info(p):
    record = p.batch or p.shipment
    return {
        "package_id": p.pk, "reference": p.reference, "shipment_no": record.shipment_no,
        "shipment_date": record.shipment_date.isoformat(), "kind": p.batch.supplement_kind if p.batch_id else "ORDER",
        "shipment_id": p.shipment_id, "batch_id": p.batch_id,
        "issue_id": p.batch.supplement.issue_id if p.batch_id else None,
    }


def describe_lines(rows):
    rows = list(rows)
    if not rows:
        return []
    docs = {x.outbound_id: x.outbound for x in rows}
    # Recognize explicit references used by the previous entry utility. No date/quantity matching.
    notes = {"07 关联出库 " + o.outbound_no: o.pk for o in docs.values()}
    blocked = {notes[n] for n in ShipmentSupplement.objects.filter(
        source_note__in=notes).values_list("source_note", flat=True)}
    refs = {o.shipment_ref.strip() for o in docs.values() if o.shipment_ref.strip()}
    if refs:
        taken = set(QualityShipment.objects.filter(shipment_no__in=refs).values_list("shipment_no", flat=True))
        taken.update(QualityShipmentBatch.objects.filter(shipment_no__in=refs).values_list("shipment_no", flat=True))
        taken.update(QualityShipmentBatch.objects.filter(delivery_info__in=refs).values_list("delivery_info", flat=True))
        blocked.update(o.pk for o in docs.values() if o.shipment_ref.strip() in taken)
    for text in QualityShipment.objects.filter(notes__startswith="关联出库 ").values_list("notes", flat=True):
        for doc in docs.values():
            prefix = "关联出库 " + doc.outbound_no
            if text == prefix or text.startswith(prefix + " "):
                blocked.add(doc.pk)
    movements = {(t.outbound_id, t.container_id): t for t in InventoryTransaction.objects.filter(
        outbound_id__in=docs, transaction_type="OUTBOUND").select_related("from_location")}
    results = []
    for line in rows:
        o, batch = line.outbound, line.container.batch
        prod = batch.product
        move = movements.get((o.id, line.container_id))
        snap = line.source_snapshot or {}
        grade = snap.get("quality_status")
        if not grade and move and "出库时状态：已检合格）" in move.reason:
            grade = "PASSED"
        pid = snap.get("product_id", prod.product_specification_id)
        spec, mat = snap.get("specification", prod.specification), snap.get("material", prod.material)
        shares = list(line.shares.all())
        used = sum(x.quantity for x in shares)
        reason = ""
        if o.status != "CONFIRMED" or not move or move.quantity != line.quantity:
            reason = "原单无效或出库流水不完整"
        elif o.pk in blocked:
            reason = "已有历史实发引用，请查原实发单，不可重登"
        elif not prod.is_active or not spec or not mat or not same(spec, prod.specification) or not same(mat, prod.material) or (
            snap and (prod.pk != snap["stock_id"] or batch.batch_no != snap["batch_no"] or pid != prod.product_specification_id)
        ):
            reason = "产品或批次已变更，需核实出库时资料"
        elif grade != "PASSED" or batch.quality_status != "PASSED" or batch.customer_only or batch.source_return_case_id or snap.get("restricted"):
            reason = "质量未核实为合格、退货或限客货"
        elif used >= line.quantity:
            reason = "已全部转实发"
        needs_check = used < line.quantity and (not snap or bool(o.shipment_ref))
        results.append({
            "line_id": line.pk, "outbound_id": o.pk, "outbound_no": o.outbound_no,
            "date": timezone.localtime(o.created_at).isoformat(), "status": o.status,
            "product_id": pid, "stock_id": prod.pk, "product_code": prod.product_code,
            "specification": spec, "material": mat, "batch_no": batch.batch_no,
            "container_code": line.container.container_code,
            "location": snap.get("location") or (move.from_location.code if move and move.from_location else ""),
            "quality": grade or "UNKNOWN", "purpose": o.note, "shipment_ref": o.shipment_ref,
            "order_id": o.order_id, "order_no": o.order.order_no if o.order_id else "",
            "item_no": o.order.item_no if o.order_id else "", "quantity": line.quantity,
            "used": used, "remaining": line.quantity - used, "needs_check": needs_check,
            "blocked": reason, "uses": [{**package_info(s.package), "quantity": s.quantity} for s in shares],
        })
    return results


class Take(serializers.Serializer):
    line_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100000000)
    expected_used = serializers.IntegerField(min_value=0)


class Pack(serializers.Serializer):
    reference = serializers.CharField(max_length=100)
    sources = Take(many=True, allow_empty=False, max_length=100)
    inspection_quantity = serializers.IntegerField(min_value=1, required=False)
    qualified_quantity = serializers.IntegerField(min_value=0, required=False)
    defective_quantity = serializers.IntegerField(min_value=0, required=False)
    weight_kg = serializers.DecimalField(max_digits=14, decimal_places=3, required=False)
    unit_weight_g = serializers.DecimalField(max_digits=14, decimal_places=5, required=False)


class DispatchInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=["ORDER", "REQUEST", "REPLACEMENT"])
    shipment_date = serializers.DateField()
    product_id = serializers.IntegerField(min_value=1, required=False)
    order_id = serializers.IntegerField(min_value=1, required=False)
    inspector_id = serializers.IntegerField(min_value=1, required=False)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True)
    customer_code = serializers.CharField(max_length=150, required=False, allow_blank=True)
    project_no = serializers.CharField(max_length=150, required=False, allow_blank=True)
    issue_id = serializers.IntegerField(min_value=1, required=False)
    expected_packages = serializers.IntegerField(min_value=0, required=False)
    requested_quantity = serializers.IntegerField(min_value=1, max_value=100000000, required=False)
    origins = serializers.ListField(child=serializers.DictField(), required=False, max_length=20)
    backfill_reason = serializers.CharField(max_length=300, required=False, allow_blank=True)
    checked_history = serializers.BooleanField(default=False)
    packages = Pack(many=True, allow_empty=False, max_length=30)


def get_receipt(key):
    entries = OutboundPackage.objects.filter(request_id=key).select_related(
        "batch__supplement", "shipment",
    ).prefetch_related("shares__line__outbound").order_by("id")
    return {"request_id": str(key), "packages": [
        {**package_info(p), "sources": [
            {"line_id": s.line_id, "outbound_no": s.line.outbound.outbound_no, "quantity": s.quantity}
            for s in p.shares.all()
        ]} for p in entries
    ]}


def _prepare(data, sources):
    quantities = defaultdict(int)
    refs = set()
    today = timezone.localdate()
    check(data["shipment_date"] <= today, "只登记已经实际发出的货。")
    if data["shipment_date"] < today:
        check(data.get("backfill_reason"), "补录以前的实发请写明原因。")
    for pack in data["packages"]:
        ref = pack["reference"]
        check(ref.casefold() not in refs, "同一实物凭据不能登记两次。")
        refs.add(ref.casefold())
        check(not OutboundPackage.objects.filter(reference__iexact=ref).exists()
              and not QualityShipment.objects.filter(shipment_no__iexact=ref).exists()
              and not QualityShipmentBatch.objects.filter(Q(delivery_info__iexact=ref) | Q(shipment_no__iexact=ref)).exists(),
              "该实物包凭据已登记，请查原实发单。")
        seen = set()
        for part in pack["sources"]:
            pk = part["line_id"]
            check(pk not in seen, "同一包内同一出库行只能出现一次。")
            seen.add(pk)
            row = sources[pk]
            check(not row["blocked"], row["blocked"] or "原单不可用。")
            check(not row["needs_check"] or data["checked_history"], "旧出库单或已有参考号，请先核实没有重复实发。")
            check(part["expected_used"] == row["used"], "出库单已被其他操作使用，请刷新后核对。")
            check(data["shipment_date"].isoformat() >= row["date"][:10], "实发不能早于所选出库日。")
            quantities[pk] += part["quantity"]
            check(quantities[pk] <= row["remaining"], "累计实发超过出库行剩余件数。")
    order_mode = data["kind"] == "ORDER"
    if order_mode:
        check(data.get("order_id") and not data.get("issue_id"), "按原订单补交须明确订单项次。")
        order = QualityOrder.objects.select_for_update().filter(pk=data["order_id"], status="OPEN").first()
        check(order is not None, "订单不存在或已关闭。")
        check(order.order_quantity - delivered_quantities_by_order([order.pk]).get(order.pk, 0)
              >= sum(quantities.values()), "本次实发总数超过原订单欠交量。")
        pid = order.product_specification_id
        check(not data.get("product_id") or not pid or data["product_id"] == pid, "订单与产品档案不符。")
        product = order
    else:
        check(supplements.enabled(), "翔邦无单补货未启用。")
        check(not data.get("order_id") and data.get("reason"), "翔邦补货需填写原因，不能直接抵订单。")
        pid = data.get("product_id")
        product = ProductSpecification.objects.filter(pk=pid, is_active=True).first()
        check(product is not None, "请选择已核实的有效产品档案。")
        if data.get("issue_id"):
            check("expected_packages" in data, "续办请先读取原事项的包数。")
    check(len({x["stock_id"] for x in sources.values()}) == 1 or
          (pid and all(x["product_id"] == pid for x in sources.values())), "跨产品合包须有同一产品档案。")
    for row in sources.values():
        check(same(row["specification"], product.specification) and same(row["material"], product.material)
              and (not pid or not row["product_id"] or pid == row["product_id"]), "产品档案、规格或材质不一致。")
        if row["order_id"]:
            if order_mode:
                check(row["order_id"] == order.pk, "所选出库行关联了其他订单项次。")
            else:
                linked = QualityOrder.objects.get(pk=row["order_id"])
                check(order_customer_key(linked) == "翔邦" and same(linked.specification, product.specification)
                      and same(linked.material, product.material) and (not linked.product_specification_id or linked.product_specification_id == pid)
                      and (not linked.customer_code or same(linked.customer_code, data.get("customer_code"))),
                      "出库单关联的客户、代号或产品与翔邦补货不符。")


def _register(data, user, pack, index, request):
    n = sum(x["quantity"] for x in pack["sources"])
    key = uuid.uuid5(data["request_id"], "outbound-package-" + str(index))
    common = {"shipment_date": data["shipment_date"].isoformat()}
    if data.get("inspector_id"):
        common["inspector_id"] = data["inspector_id"]
    if data["kind"] == "ORDER":
        check("weight_kg" not in pack and "unit_weight_g" not in pack, "订单补交按实点件数登记。")
        values = {**common, "client_request_id": str(key), "shipment_no": pack["reference"],
                  "order_id": data["order_id"], "shipped_quantity": n,
                  "notes": "库存补交 " + (data.get("backfill_reason") or data.get("reason", ""))}
        for field in ("inspection_quantity", "qualified_quantity", "defective_quantity"):
            check(field in pack, "订单补交须按包填写真实品检件数。")
            values[field] = pack[field]
        check(values["inspection_quantity"] == values["qualified_quantity"] + values["defective_quantity"]
              and values["qualified_quantity"] >= n, "检验、合格、不良与出货件数不符。")
        check(not QualityShipment.objects.filter(client_request_id=key).exists(), "已有该出货请求。")
        serializer = QualityShipmentSerializer(data=values, context={"request": request})
        serializer.is_valid(raise_exception=True)
        return {"shipment": serializer.save(created_by=user)}
    values = {k: data[k] for k in ("product_id", "kind", "customer_code", "project_no", "reason",
              "requested_quantity", "issue_id", "expected_packages", "origins", "backfill_reason") if k in data}
    values.update(common, request_key=str(key), method="COUNT", quantity=n,
                  source_note="库存出库关联实发", delivery_info=pack["reference"])
    if "weight_kg" in pack or "unit_weight_g" in pack:
        check("weight_kg" in pack and "unit_weight_g" in pack, "称重实发须同时提供净重和单重。")
        del values["quantity"]
        values.update(method="WEIGHT", weight_kg=pack["weight_kg"], unit_weight_g=pack["unit_weight_g"])
    form = supplements.CommandSerializer(data=values)
    form.is_valid(raise_exception=True)
    result = supplements.create_shipment(form.validated_data, user)
    check(not result["replayed"] and result["quantity"] == n, "包件数与分配合计不符或已记过该包。")
    data.update(issue_id=result["issue_id"], expected_packages=data.get("expected_packages", 0) + 1)
    return {"batch_id": result["batch_id"]}


@transaction.atomic
def dispatch_packages(raw, request):
    form = DispatchInput(data=raw)
    form.is_valid(raise_exception=True)
    data = form.validated_data
    key, user = data["request_id"], request.user
    digest = hashlib.sha256(json.dumps(data, default=str, sort_keys=True).encode()).hexdigest()
    # Acquire SQLite's writer lock before reading any balance, including replays.
    OutboundPackage.objects.filter(pk=0).update(digest=F("digest"))
    old = OutboundPackage.objects.filter(request_id=key).first()
    if old:
        check(old.recorded_by_id == user.pk and old.digest == digest, "请求编号已用于其他内容或账号。")
        return {**get_receipt(key), "replayed": True}
    ids = {s["line_id"] for p in data["packages"] for s in p["sources"]}
    check(len(ids) <= 100, "一次最多选择 100 行出库明细。")
    lines = list(line_query().filter(pk__in=ids).select_for_update())
    check(len(lines) == len(ids), "出库行不存在，请重新查询。")
    rows = {x["line_id"]: x for x in describe_lines(lines)}
    _prepare(data, rows)
    if not data.get("issue_id"):
        data.pop("expected_packages", None)
    for i, pack in enumerate(data["packages"]):
        actual = _register(data, user, pack, i, request)
        package = OutboundPackage.objects.create(
            request_id=key, digest=digest, reference=pack["reference"], recorded_by=user,
            checked_history=data["checked_history"], **actual,
        )
        OutboundShare.objects.bulk_create([
            OutboundShare(package=package, line_id=s["line_id"], quantity=s["quantity"]) for s in pack["sources"]
        ])
    return {**get_receipt(key), "replayed": False}
