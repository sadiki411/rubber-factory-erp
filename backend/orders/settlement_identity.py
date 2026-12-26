"""Resolve statement references to products. Order IDs only document identity."""

from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Q
from django.db.models.functions import Lower, Trim

from quality.models import QualityOrder

from .identities import order_customer_key
from .models import ProductSpecification


@dataclass(frozen=True)
class Match:
    product_id: int | None
    order_ids: tuple[int, ...]
    reason: str
    evidence: str = ""


def _key(value):
    # Keep suffixes, punctuation, internal spaces and leading zeroes.
    return value.strip().lower()


def _item(row):
    return _key(row.order_no), _key(row.item_no)


def _physical(record):
    return _key(record.specification), _key(record.material)


def _indexes(names, items):
    """Two queries for the whole upload. Include inactive and conflicting records."""
    products = defaultdict(list)
    product_ids = set()
    candidates = (
        ProductSpecification.objects.alias(name_key=Lower(Trim("customer_product_no")))
        .filter(name_key__in=names)
        .only("customer_product_no", "specification", "material", "is_active")
        .order_by()
    )
    for product in candidates:
        products[_key(product.customer_product_no)].append(product)
        product_ids.add(product.pk)

    by_item = defaultdict(list)
    by_product = defaultdict(set)
    orders = (
        QualityOrder.objects.alias(number_key=Lower(Trim("order_no")))
        .filter(Q(number_key__in={number for number, _ in items}) | Q(product_specification_id__in=product_ids))
        .select_related("source_batch", "last_source_batch")
        .only(
            "order_no", "item_no", "product_specification_id", "specification", "material",
            "source_system", "source_batch__source_type", "last_source_batch__source_type",
        )
        .order_by()
    )
    for order in orders:
        if _item(order) in items:
            by_item[_item(order)].append(order)
        if order.product_specification_id in product_ids and order_customer_key(order) == "翔邦":
            by_product[order.product_specification_id, _physical(order)].add(order.pk)
    return products, by_item, by_product


def _resolve_code(rows, codes_by_item, products, by_item, by_product):
    months = {row.month for row in rows}
    direct = {_item(row): by_item[_item(row)] for row in rows}
    orders = [order for group in direct.values() for order in group]
    ids = tuple(sorted(order.pk for order in orders))

    def reject(reason):
        return {month: Match(None, ids, reason) for month in months}

    identities = {(_key(r.full_name), _key(r.project), _key(r.spec), _key(r.material)) for r in rows}
    if len(identities) != 1:
        return reject("同一结算编号对应不同项目、规格或材质，请核实全部账月。")
    name, project, spec, material = identities.pop()
    if not all((project, spec, material)) or name != f"{project}/{spec}":
        return reject("完整项目号、规格或材质缺失或不一致。")
    if any(len(codes_by_item[key]) > 1 for key in direct):
        return reject("同一需求单项次对应多个结算编号。")
    if any(order_customer_key(order) != "翔邦" for order in orders):
        return reject("同号同项次的客户不是翔邦或归属不明确。")
    linked_ids = {order.product_specification_id for order in orders}
    if len(linked_ids - {None}) > 1:
        return reject("同一结算编号的订单指向多个产品档案，请核实全部账月。")
    # Factory contact imports store 项目号 separately from 规格. Some records
    # carry the statement's 项目号/规格 instead. Check both before deciding
    # uniqueness, then verify the product and order physical fields below.
    candidates = products[project] + products[name]
    if not candidates:
        return reject("未找到完整客户料号对应的产品档案。")
    if len(candidates) != 1:
        return reject("完整客户料号对应多个产品档案。")
    product = candidates[0]
    if not product.is_active:
        return reject("对应的产品档案已停用。")
    if linked_ids - {product.pk}:
        return reject("同号同项次未关联产品，或与完整料号指向的档案不一致。")
    physical = spec, material
    if _physical(product) != physical or any(_physical(order) != physical for order in orders):
        return reject("产品档案、订单项次与月表的规格或材质不一致。")

    # Fallback is allowed only in the absence of a matching order item.
    # Never use a different month's price or infer that an order was paid.
    if not ids:
        associated = by_product[product.pk, physical]
        if not associated:
            return reject("完整料号缺少同规格材质的翔邦订单关联。")
        match = Match(product.pk, tuple(sorted(associated)), "唯一完整料号及翔邦其他订单关联", "CUSTOMER_PRODUCT")
        return {month: match for month in months}

    same_month = defaultdict(set)
    for row in rows:
        same_month[row.month].update(order.pk for order in direct[_item(row)])
    return {
        month: (
            Match(product.pk, tuple(sorted(same_month[month])), "本账月同号同项次与完整料号一致", "SAME_MONTH_ORDER")
            if same_month[month]
            else Match(product.pk, ids, "本批其他账月同编号的订单项次佐证", "OTHER_MONTH_ORDER")
        )
        for month in months
    }


def resolve_identities(rows) -> dict[tuple[str, str], Match]:
    """Cross-check one code across all uploaded months before selecting evidence."""
    by_code = defaultdict(list)
    codes_by_item = defaultdict(set)
    names = set()
    for row in rows:
        by_code[row.code].append(row)
        codes_by_item[_item(row)].add(row.code)
        names.update((_key(row.project), _key(row.full_name)))
    indexes = _indexes(names, codes_by_item)
    result = {}
    for code, group in by_code.items():
        for month, match in _resolve_code(group, codes_by_item, *indexes).items():
            result[month, code] = match
    return result
