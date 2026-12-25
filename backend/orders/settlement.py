"""Read original statements on both requests. Keep only approved aggregate references."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json

from django.core import signing
from django.db import transaction

from erp.permissions import BusinessManagementRequired, can_manage_business
from .models import SettlementImport, SettlementPrice
from .settlement_identity import resolve_identities
from .settlement_parser import StatementError, StatementRow, parse_statement


CUSTOMER = "翔邦"
WRITABLE = {"NEW", "CHANGED"}
SALT = "orders.settlement-preview.v1"
FIELDS = (
    "month", "code", "product_id", "customer", "project", "spec", "material",
    "supply_type", "price", "quantity", "source_rows", "order_ids", "evidence",
)
EVIDENCE = {
    "SAME_MONTH_ORDER": "同账月需求单和项次一致",
    "OTHER_MONTH_ORDER": "同批其他账月有对应需求单和项次",
    "CUSTOMER_PRODUCT": "唯一完整料号，有该客户订单引用",
}


@dataclass(frozen=True)
class Statements:
    lines: list[StatementRow]
    hashes: dict[str, str]
    supply: str
    scope: dict[tuple[str, str], dict] | None
    scope_hash: str


def _scope(content, hashes):
    header = {
        "schema": "product_settlement_reference_v1", "customer": CUSTOMER,
        "currency": "CNY", "price_unit": "PCS", "tax_basis": "EXCL_TAX",
        "price_kind": "STATEMENT_REFERENCE", "statement_sha256": hashes,
    }
    try:
        data = json.loads(content)
        if any(data.get(k) != v for k, v in header.items()):
            raise ValueError
        records = data["records"]
        if not isinstance(records, list) or not records:
            raise ValueError
        result = {}
        for r in records:
            key = (r["statement_month"], r["statement_product_no"])
            if key in result or type(r["product_specification_id"]) is not int:
                raise ValueError
            for field in ("statement_rows", "evidence_order_ids"):
                if not isinstance(r[field], list) or not r[field] or any(type(n) is not int for n in r[field]):
                    raise ValueError
            result[key] = r
        return result
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise StatementError("核准包格式、范围或原单指纹不匹配，请核对所选文件。") from None


def read_statements(files, scopes, supply):
    if supply not in SettlementPrice.Supply.values or (scopes and supply != SettlementPrice.Supply.UNKNOWN):
        raise StatementError("供料性质不正确。使用核准包时须为待核。")
    if not 1 <= len(files) <= 12 or len(scopes) > 1:
        raise StatementError("请选择 1 至 12 份翔邦月表，最多附一个核准包。")
    if sum(f.size for f in files + scopes) > 24 * 1024 * 1024:
        raise StatementError("所选文件合计不能超过 24 MB。")
    lines, hashes = [], {}
    for upload in files:
        digest = sha256()
        for chunk in upload.chunks():
            digest.update(chunk)
        upload.seek(0)
        rows = parse_statement(upload)
        if not rows or rows[0].month in hashes:
            raise StatementError("入库明细为空或同一账月有多份原单，请分别核对。")
        hashes[rows[0].month] = digest.hexdigest()
        lines.extend(rows)
    if not scopes:
        return Statements(lines, hashes, supply, None, "")
    if not scopes[0].name.lower().endswith(".json") or scopes[0].size > 2 * 1024 * 1024:
        raise StatementError("请选择不超过 2 MB 的 JSON 核准包。")
    content = scopes[0].read()
    return Statements(lines, hashes, supply, _scope(content, hashes), sha256(content).hexdigest())


def _matches_scope(row, expected):
    # The file can only narrow the server's verified set. Never use its values to fill a gap.
    return all(expected.get(k) == v for k, v in {
        "product_specification_id": row["product_id"], "project_no": row["project"],
        "specification": row["spec"], "material": row["material"],
        "unit_price": row["price"], "supply_type": row["supply_type"],
        "statement_rows": row["source_rows"], "evidence": row["evidence"],
        "evidence_order_ids": row["order_ids"],
    }.items())


def saved_row(obj):
    row = {field: getattr(obj, field) for field in FIELDS}
    return dict(row, price=f"{obj.price:.6f}", previous_price=None, previous_month=None,
                status="SAVED", reason=EVIDENCE[obj.evidence], batch_id=obj.batch_id,
                imported_by=obj.batch.imported_by.get_username(), imported_at=obj.batch.imported_at.isoformat())


def _classify(row, past, digest):
    for old in past:
        if any(old[k] != row[k] for k in ("product_id", "project", "spec", "material")):
            return "CONFLICT", "历史结算编号对应的档案或完整料号不同"
        if old["month"] != row["month"]:
            continue
        if old["supply_type"] != row["supply_type"]:
            if old["batch__statement_sha256"][row["month"]] == digest:
                return "CONFLICT", "同一原单已按其他供料性质保存"
            continue
        if old["price"] == row["price"] and old["quantity"] == row["quantity"]:
            return "DUPLICATE", "同账月、同供料性质的单价和列账件数已保存"
        return "CONFLICT", "同账月已有不同价格或列账件数，保留原记录"
    earlier = [p for p in past if p["supply_type"] == row["supply_type"] and p["month"] < row["month"]]
    if earlier:
        previous = max(earlier, key=lambda p: p["month"])
        row.update(previous_month=previous["month"], previous_price=previous["price"])
        if previous["price"] != row["price"]:
            return "CHANGED", row["reason"]
    return "NEW", row["reason"]


def build_rows(source):
    by_key, history = defaultdict(list), defaultdict(list)
    for line in source.lines:
        by_key[line.month, line.code].append(line)
    if source.scope and not source.scope.keys() <= by_key.keys():
        raise StatementError("原单缺少核准包中的编号或账月。")
    matches = resolve_identities(source.lines)
    codes = {line.code for line in source.lines}
    prior = SettlementPrice.objects.filter(customer=CUSTOMER, code__in=codes).values(
        "code", "month", "product_id", "supply_type", "project", "spec", "material",
        "price", "quantity", "batch__statement_sha256",
    )
    for old in prior:
        old["price"] = f'{old["price"]:.6f}'
        history[old["code"]].append(old)
    rows = []
    for key, lines in sorted(by_key.items()):
        month, code = key
        first, match = lines[0], matches[key]
        prices = {line.price for line in lines}
        row = dict(
            month=month, code=code, project=first.project, spec=first.spec, material=first.material,
            product_id=match.product_id, customer=CUSTOMER, supply_type=source.supply,
            price=f"{first.price:.6f}" if len(prices) == 1 else None,
            quantity=sum(line.quantity for line in lines), source_rows=sorted(line.row for line in lines),
            order_ids=list(match.order_ids), evidence=match.evidence, reason=match.reason,
            previous_price=None, previous_month=None, imported_by="", imported_at="", batch_id=None,
            status="CONFLICT",
        )
        if row["quantity"] > 2**53 - 1:
            raise StatementError("列账件数合计过大，请核对原单。")
        if len(prices) > 1:
            row["reason"] = "同一账月、同一编号有多种单价"
        elif match.product_id and match.order_ids:
            row["status"], row["reason"] = _classify(row, history[code], source.hashes[month])
        if source.scope:
            if key not in source.scope:
                reason = row["reason"] if row["status"] == "CONFLICT" else "核准范围外，已隔离"
                row.update(status="CONFLICT", reason=reason)
            elif row["status"] == "CONFLICT" or not _matches_scope(row, source.scope[key]):
                raise StatementError(f"{month} 原表第 {first.row} 行与核准范围不符，请复核档案、订单依据和月价。")
        if row["status"] in WRITABLE:
            history[code].append(row)
        rows.append(row)
    return rows


def _digest(source, rows, user):
    data = [user.pk, source.hashes, source.scope_hash, source.supply, rows]
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _summary(source, rows, token=""):
    counts = Counter(row["status"].lower() for row in rows)
    eligible = [row for row in rows if row["status"] in WRITABLE]
    return dict(
        rows=rows, token=token, scoped=bool(source.scope), batch_id=None, created=0, verified=0,
        counts=dict(new=counts["new"], changed=counts["changed"], duplicate=counts["duplicate"],
                    conflict=counts["conflict"], lines=len(source.lines), eligible=len(eligible),
                    products=len({row["product_id"] for row in eligible})),
    )


def preview(source, user):
    rows = build_rows(source)
    token = ""
    if any(r["status"] in WRITABLE for r in rows):
        token = signing.dumps(_digest(source, rows, user), salt=SALT)
    return _summary(source, rows, token)


class ReviewRequired(Exception):
    pass


@transaction.atomic
def confirm(source, user, token):
    try:
        expected = signing.loads(token, salt=SALT, max_age=15 * 60)
    except signing.BadSignature:
        raise ReviewRequired from None
    if not can_manage_business(user):
        raise BusinessManagementRequired()
    rows = build_rows(source)
    pending = [r for r in rows if r["status"] in WRITABLE]
    if not pending or expected != _digest(source, rows, user):
        raise ReviewRequired
    result = _summary(source, rows)
    batch = SettlementImport.objects.create(
        imported_by=user, statement_sha256=source.hashes, scope_sha256=source.scope_hash,
    )
    SettlementPrice.objects.bulk_create([
        SettlementPrice(batch=batch, **{k: row[k] for k in FIELDS}) for row in pending
    ])
    saved = {(p.month, p.code): saved_row(p) for p in SettlementPrice.objects.filter(
        batch=batch).select_related("batch__imported_by")}
    if len(saved) != len(pending):
        raise ReviewRequired
    for row in pending:
        stored = saved.get((row["month"], row["code"]))
        if not stored or any(row[k] != stored[k] for k in FIELDS):
            raise ReviewRequired
        row.update(stored)
    result.update(created=len(saved), verified=len(saved), batch_id=batch.pk)
    return result
