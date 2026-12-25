"""Synthetic workbooks only: do not check in any customer export or amount."""

from decimal import Decimal, ROUND_HALF_UP
from importlib.util import find_spec
from io import BytesIO
from unittest import skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook

from orders.settlement_parser import parse_statement


def detail_row(*, number=1, code="00000001", full_name="ZZ-TEST-N9999-Y999/TEST",
               price="1.234567", quantity=100, order_no="99-Z999-1234567890", item_no="1"):
    row = [None] * 45
    row[0:5] = [number, "FJXB", "11:入库单", number, "99-Z999-9999999999"]
    row[8:11] = [code, full_name, float(price)]
    row[16:20] = [1, "PCS", float(price), quantity]
    row[21] = float((Decimal(str(price)) * Decimal(str(quantity))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP))
    row[43:45] = [order_no, item_no]
    return row


def statement_upload(month="2027-03", rows=None, *, ext="xlsx", target="入库明细", bad_header=False):
    period = month.replace("-", "")
    header = [None] * 45
    header[0:5] = ["项次", "来源组织", "来源作业", "项次", "交易单号"]
    header[8:11] = ["产品编号", "品名及规格", "单价"]
    header[16:20] = ["正负值", "单位", "发票单价", "发票数量"]
    header[21:23] = ["原币税前金额", "原币含税金额"]
    header[43:45] = ["独立需求单号", "独立需求项次"]
    if bad_header:
        header[18] = "含税单价"
    sheet_rows = [header] + (rows if rows is not None else [detail_row()])
    names = (period + "-正常入庫", period + "胶料明细")
    content = BytesIO()
    if ext == "xlsx":
        book = Workbook()
        book.active.title = target
        for row in sheet_rows:
            book.active.append(row)
        for name in names:
            book.create_sheet(name)
    else:
        import xlwt  # Optional local writer to exercise BIFF; never used by the application.
        book = xlwt.Workbook()
        sheet = book.add_sheet(target)
        for i, row in enumerate(sheet_rows):
            for j, value in enumerate(row):
                if value is not None:
                    sheet.write(i, j, value)
        for name in names:
            book.add_sheet(name)
    book.save(content)
    return SimpleUploadedFile(f"NBR-T3-{period}結算明細.{ext}", content.getvalue())


class StatementParsingTests(SimpleTestCase):
    def test_exact_identity_preserves_project_suffix_and_order_item(self):
        upload = statement_upload(rows=[
            detail_row(price="0.005000", quantity=1, item_no="001"),
            [],
            detail_row(number=2, full_name="ZZ-TEST-S-E12345A/TEST-S"),
        ])
        first, second = parse_statement(upload)
        self.assertEqual((first.month, first.code, first.project, first.spec, first.material, first.item_no),
                         ("2027-03", "00000001", "ZZ-TEST-N9999-Y999", "TEST", "N9999", "001"))
        self.assertEqual((first.price, first.quantity), (Decimal("0.005"), 1))
        self.assertEqual((second.row, second.material, second.spec, second.price),
                         (4, "E12345A", "TEST-S", Decimal("1.234567")))
        self.assertEqual(upload.tell(), 0)

    @skipUnless(find_spec("xlwt"), "用可选本地 xlwt 生成合成 BIFF 月表")
    def test_binary_format_and_rounded_summary(self):
        rows = [detail_row(), [None] * 21 + [123.46000000001, 130.01]]
        self.assertEqual(parse_statement(statement_upload(ext="xls", rows=rows)),
                         parse_statement(statement_upload()))

    def test_reject_legacy_headers_month_drift_invalid_period_and_invalid_container(self):
        for upload, expected in [
            (statement_upload(target="旧入库"), "新版"),
            (statement_upload(bad_header=True), "表头"),
            (statement_upload(month="2027-13"), "文件名"),
            (SimpleUploadedFile("NBR-T3-202703結算明細.xls", b"invalid"), "格式"),
            (SimpleUploadedFile("NBR-T3-202703結算明細.xlsx", b"invalid"), "无法读取"),
            (SimpleUploadedFile("other.xlsx", b"invalid"), "文件名"),
        ]:
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(ValueError, expected):
                    parse_statement(upload)
        upload = statement_upload()
        upload.name = "NBR-T3-202704結算明細.xlsx"
        with self.assertRaisesRegex(ValueError, "账月"):
            parse_statement(upload)

    def test_reject_wrong_unit_source_bad_order_or_bad_amount_without_echo(self):
        for index, value in [
            (2, "OTHER"), (3, "退库单"), (9, "1234567"), (10, "ZZ-TEST/TEST"),
            (11, 9.98), (17, -1), (18, "KG"), (19, "=K2"), (20, 0.5), (20, True),
            (22, 9.98), (44, ""), (45, "A"), (45, "0"), (45, None),
        ]:
            with self.subTest(column=index):
                row = detail_row(number=2)
                row[index - 1] = value
                with self.assertRaisesRegex(ValueError, "第 3 行") as error:
                    parse_statement(statement_upload(rows=[detail_row(), row]))
                self.assertNotIn("9.98", str(error.exception))
                self.assertNotIn("1.234567", str(error.exception))

    def test_reject_precision_overflow_zero_negatives_and_allow_micro_unit(self):
        for raw in ("0.0000001", "100000000", "0", "-1"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_statement(statement_upload(rows=[detail_row(price=raw)]))
        row = parse_statement(statement_upload(rows=[detail_row(price="0.000001")]))[0]
        self.assertEqual(row.price, Decimal("0.000001"))

    def test_totals_and_duplicate_rows(self):
        summary = [None] * 21 + [123.46, 130.01]
        renumbered = detail_row()
        renumbered[0] = 2
        for rows in ([], [detail_row(), summary, detail_row(number=2)], [detail_row(), detail_row()],
                     [detail_row(), renumbered], [detail_row(), [None] * 21 + [123.45, 130.01]]):
            with self.assertRaises(ValueError):
                parse_statement(statement_upload(rows=rows))
