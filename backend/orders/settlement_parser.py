"""Read the current Xiangbang inbound statement only. Never persist an upload."""

import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO, StringIO
from zipfile import ZipFile

import xlrd
from openpyxl import load_workbook


@dataclass(frozen=True)
class StatementRow:
    month: str
    row: int
    code: str
    full_name: str
    project: str
    spec: str
    material: str
    price: Decimal
    quantity: int
    order_no: str
    item_no: str


_FILENAME = re.compile(r"NBR-T3-(20[0-9]{2})(0[1-9]|1[0-2])結算明細\.(xlsx?)", re.I)
_PROJECT = re.compile(r"[A-Z]{2}-[0-9A-Z.-]+-([A-Z][0-9]{4,5}[A-Z]?)(?:-[A-Z][0-9]{3})?")
_DOCUMENT = re.compile(r"[0-9]{2}-[A-Z][0-9]{3}-[0-9]{10}")
_SHEET = "入库明细"
# One-based column indexes. The other sheets contain unrelated financial data.
_HEADERS = {
    1: "项次", 2: "来源组织", 3: "来源作业", 4: "项次", 5: "交易单号",
    9: "产品编号", 10: "品名及规格", 11: "单价", 17: "正负值", 18: "单位",
    19: "发票单价", 20: "发票数量", 22: "原币税前金额", 23: "原币含税金额",
    44: "独立需求单号", 45: "独立需求项次",
}
_MAX_BYTES = 24 * 1024 * 1024
_MAX_ROWS = 20000
_CENT = Decimal("0.01")


class StatementError(ValueError):
    """Only these messages may be returned to the uploader."""


def _check(ok, message):
    if not ok:
        raise StatementError(message)


def _validate_sheets(names, period):
    _check(_SHEET in names, "缺少「入库明细」，请使用新版翔邦结算原单。")
    for suffix in ("-正常入庫", "胶料明细"):
        matches = [s for s in names if s.endswith(suffix)]
        _check(matches == [period + suffix], "原单工作表账月与文件名不一致，或不是支持的月表格式。")


def _read_xls(content, period):
    _check(content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"), "文件内容与 .xls 格式不符。")
    book = xlrd.open_workbook(file_contents=content, on_demand=True, logfile=StringIO())
    try:
        _validate_sheets(book.sheet_names(), period)
        sheet = book.sheet_by_name(_SHEET)
        _check(sheet.nrows <= _MAX_ROWS and sheet.ncols <= 100, "入库明细范围过大。")
        for i in range(sheet.nrows):
            cells = sheet.row(i)
            _check(all(c.ctype not in (xlrd.XL_CELL_ERROR, xlrd.XL_CELL_BOOLEAN, xlrd.XL_CELL_DATE)
                       for c in cells[:45]), f"入库明细第 {i + 1} 行含异常值。")
            yield [c.value for c in cells]
    finally:
        book.release_resources()


def _read_xlsx(content, period):
    with ZipFile(BytesIO(content)) as archive:
        entries = archive.infolist()
        _check(len(entries) <= 500 and sum(f.file_size for f in entries) <= 128 * 1024 * 1024,
               "月表解压后过大。")
        _check(len({f.filename for f in entries}) == len(entries)
               and not any(f.filename.lower().endswith("vbaproject.bin") for f in entries),
               "请使用不含宏的原始月表。")
    book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        _validate_sheets(book.sheetnames, period)
        sheet = book[_SHEET]
        # Ignore cached dimensions so an understated used range cannot hide rows.
        sheet.reset_dimensions()
        yield from sheet.iter_rows(values_only=True)
    finally:
        book.close()


def _number(value, line, column):
    raw = str(value).strip()
    _check(len(raw) <= 32 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE]-[0-9]{1,2})?", raw),
           f"入库明细第 {line} 行 {column} 列应为非负数。")
    return Decimal(raw)


def _positive_integer(value, line, column):
    number = _number(value, line, column)
    _check(0 < number <= 2**53 - 1 and number == int(number),
           f"入库明细第 {line} 行 {column} 列须为有效正整数。")
    return int(number)


def _parse_row(cells, line, month):
    error = f"入库明细第 {line} 行"
    _check(cells[2] == "FJXB" and cells[3] == "11:入库单", error + "来源组织或作业不符。")
    _check(cells[17] in ("1", 1) and cells[18] == "PCS", error + "仅支持正向入库且单位为 PCS。")
    code, full_name = cells[9], cells[10]
    _check(re.fullmatch(r"[0-9]{8}", code), error + "产品编号须为八位。")
    project, _, spec = full_name.partition("/")
    matched = _PROJECT.fullmatch(project)
    _check(matched and len(full_name) <= 100 and re.fullmatch(r"[0-9A-Za-z.-]+", spec),
           error + "无法确定完整项目号、规格和材质。")
    order_no, item_no = cells[44], cells[45]
    _check(_DOCUMENT.fullmatch(order_no) and re.fullmatch(r"[0-9]{1,10}", item_no) and int(item_no),
           error + "独立需求单号或项次有误。")

    price = _number(cells[19], line, "S")
    _check(price == _number(cells[11], line, "K"), error + "两列单价不一致。")
    _check(0 < price < 10**8 and price == price.quantize(Decimal("0.000001")),
           error + "单价须为正数，最多八位整数和六位小数。")
    quantity = _positive_integer(cells[20], line, "T")
    amount = _number(cells[22], line, "V")
    _check((quantity * price).quantize(_CENT, rounding=ROUND_HALF_UP) == amount,
           error + "件数乘单价四舍五入到分与税前原额不符。")
    return StatementRow(month, line, code, full_name, project, spec, matched[1], price,
                        quantity, order_no, item_no)


def _parse(rows, month):
    header = next(rows, ())
    _check(len(header) >= 45 and all(header[i - 1] == name for i, name in _HEADERS.items()),
           "入库明细表头不符，请核实月表版本、列顺序和金额口径。")
    result = []
    positions, transactions = set(), set()
    total = Decimal(0)
    has_footer = False
    for line, row in enumerate(rows, start=2):
        _check(line <= _MAX_ROWS and len(row) <= 100, "入库明细范围过大。")
        cells = {i: v.strip() if isinstance(v, str) else v for i, v in enumerate(row, 1)
                 if v is not None and (not isinstance(v, str) or v.strip())}
        if not cells:
            continue
        error = f"入库明细第 {line} 行"
        _check(not has_footer, error + "位于合计之后，请核对原单。")
        if cells.keys() == {22, 23}:
            # Some .xls originals end in a cached SUM with binary floating-point noise.
            _check(result and _number(cells[22], line, "V").quantize(_CENT, rounding=ROUND_HALF_UP) == total,
                   error + "税前合计与明细不符。")
            has_footer = True
            continue
        _check(_HEADERS.keys() - {23} <= cells.keys(), error + "缺少必填列，请核对原单。")
        _check(all(not isinstance(v, bool) for v in cells.values()), error + "含异常值。")
        for column in (5, 9, 10, 44, 45):
            cells[column] = str(cells[column])
        position = _positive_integer(cells[1], line, "A")
        transaction = (cells[5], _positive_integer(cells[4], line, "D"))
        _check(_DOCUMENT.fullmatch(cells[5]), error + "交易单号有误。")
        _check(position not in positions and transaction not in transactions, error + "入库项次重复。")
        positions.add(position)
        transactions.add(transaction)
        result.append(_parse_row(cells, line, month))
        total += _number(cells[22], line, "V")
    _check(result, "入库明细没有可核对的记录。")
    return result


def parse_statement(upload) -> list[StatementRow]:
    """Read one customer workbook and fail closed on any malformed detail."""
    match = _FILENAME.fullmatch(upload.name or "")
    _check(match, "请上传文件名为 NBR-T3-年月結算明細.xls 或 .xlsx 的翔邦原单，年月使用六位数字。")
    year, month, extension = match.groups()
    try:
        upload.seek(0)
        content = upload.read(_MAX_BYTES + 1)
        upload.seek(0)
        _check(0 < len(content) <= _MAX_BYTES, "原单为空或超过 24 MiB。")
        reader = _read_xls if extension.lower() == "xls" else _read_xlsx
        rows = reader(content, year + month)
        try:
            return _parse(rows, f"{year}-{month}")
        finally:
            rows.close()
    except StatementError:
        raise
    except Exception:
        # Parser/library errors can contain raw cell values and source paths.
        raise StatementError("无法读取翔邦月表，请检查文件格式、内容和是否加密。") from None
