"""End-to-end with generated statements and an isolated application database."""
from hashlib import sha256
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from rest_framework.test import APITestCase

from erp.permissions import (
    BUSINESS_MANAGER_GROUP_NAME, DISPATCH_READONLY_GROUP_NAME, READ_ONLY_GROUP_NAME, TABLET_GROUP_NAME,
)
from quality.models import QualityOrder
from orders.models import BusinessImportBatch, ProductSpecification, SettlementImport, SettlementPrice
from .test_settlement_parser import detail_row, statement_upload


URL = "/api/orders/settlement-prices/"


class PriceImportTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("sample-manager")
        cls.user.groups.add(Group.objects.create(name=BUSINESS_MANAGER_GROUP_NAME))
        cls.product = ProductSpecification.objects.create(
            customer_product_no="ZZ-TEST-N9999-Y999/TEST", specification="TEST", material="N9999",
        )
        cls.order = QualityOrder.objects.create(
            order_no="99-Z999-1234567890", item_no="1", order_quantity=50, source_system="翔邦",
            product_specification=cls.product, specification="TEST", material="N9999", created_by=cls.user,
        )

    def setUp(self):
        self.client.force_authenticate(self.user)

    def send(self, files, *, token=None, scope=None, supply="UNKNOWN"):
        form = {"files": files, "supply_type": supply}
        for file in files:
            file.seek(0)
        if scope is not None:
            form["scope"] = SimpleUploadedFile("limited.json", json.dumps(scope).encode())
        if token is not None:
            form["token"] = token
        return self.client.post(URL + ("confirm/" if token is not None else "preview/"), form, format="multipart")

    def scope(self, file):
        file.seek(0)
        return {
            "schema": "product_settlement_reference_v1", "customer": "翔邦", "currency": "CNY",
            "price_unit": "PCS", "tax_basis": "EXCL_TAX", "price_kind": "STATEMENT_REFERENCE",
            "statement_sha256": {"2027-03": sha256(file.read()).hexdigest()},
            "records": [{
                "statement_month": "2027-03", "statement_product_no": "00000001",
                "product_specification_id": self.product.pk, "project_no": "ZZ-TEST-N9999-Y999",
                "specification": "TEST", "material": "N9999", "supply_type": "UNKNOWN",
                "unit_price": "1.234567", "statement_rows": [2], "evidence": "SAME_MONTH_ORDER",
                "evidence_order_ids": [self.order.pk],
            }],
        }

    def test_scoped_round_trip_excludes_even_another_valid_product_and_keeps_business_facts(self):
        b = ProductSpecification.objects.create(
            customer_product_no="ZZ-TEST-N9999-Y998/TEST", specification="TEST", material="N9999",
            normalized_key="other-test",
        )
        QualityOrder.objects.create(
            order_no=self.order.order_no, item_no="2", order_quantity=30, source_system="翔邦",
            product_specification=b, specification="TEST", material="N9999", created_by=self.user,
        )
        before = [list(model.objects.values()) for model in (ProductSpecification, QualityOrder)]
        file = statement_upload(rows=[detail_row(), detail_row(
            number=2, item_no="2", code="00000002", full_name=b.customer_product_no,
        )])
        scope = self.scope(file)
        preview = self.send([file], scope=scope)
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertIn("no-store", preview["Cache-Control"])
        self.assertTrue(preview.data["scoped"])
        self.assertEqual(preview.data["counts"], dict(
            new=1, changed=0, duplicate=0, conflict=1, products=1, lines=2, eligible=1))
        self.assertFalse(SettlementImport.objects.exists())
        self.assertFalse(SettlementPrice.objects.exists())
        token = preview.data["token"]
        self.assertEqual(self.send([file], token=token).status_code, 409)
        result = self.send([file], scope=scope, token=token).data
        self.assertEqual((result["created"], result["verified"]), (1, 1))
        self.assertEqual([r["status"] for r in result["rows"]], ["SAVED", "CONFLICT"])
        history = self.client.get(URL, {"batch_id": result["batch_id"]})
        self.assertIn("no-store", history["Cache-Control"])
        self.assertEqual(history.data["rows"], [result["rows"][0]])
        record = history.data["rows"][0]
        self.assertEqual((record["price"], record["quantity"], record["order_ids"], record["supply_type"]),
                         ("1.234567", 100, [self.order.pk], "UNKNOWN"))
        self.assertEqual(record["imported_by"], self.user.username)
        self.assertEqual(self.client.get(URL, {"product_id": b.pk}).data, {"rows": []})
        self.assertEqual(self.client.get(URL, {"month": "2027-18"}).status_code, 400)
        self.assertEqual(self.send([file], scope=scope, token=token).status_code, 409)
        fresh = self.send([file], scope=scope).data
        self.assertEqual((fresh["counts"]["duplicate"], fresh["token"]), (1, ""))
        self.assertEqual(SettlementPrice.objects.count(), 1)
        self.assertEqual(SettlementImport.objects.get().statement_sha256, scope["statement_sha256"])
        self.assertFalse(BusinessImportBatch.objects.exists())
        self.assertEqual(before, [list(model.objects.values()) for model in (ProductSpecification, QualityOrder)])

    def test_ordered_month_change_grouping_and_conflict_without_overwrite(self):
        first = statement_upload(rows=[detail_row(), detail_row(number=2, quantity=2)])
        second = statement_upload("2027-04", [detail_row(price="2.000003")])
        preview = self.send([second, first]).data
        self.assertEqual([r["status"] for r in preview["rows"]], ["NEW", "CHANGED"])
        self.assertEqual(preview["rows"][1]["previous_price"], "1.234567")
        self.assertEqual(preview["rows"][0]["quantity"], 102)
        self.assertEqual(preview["rows"][0]["source_rows"], [2, 3])
        self.assertEqual(self.send([first, second], token=preview["token"]).data["created"], 2)
        for alt in ([detail_row(price="2.001")], [detail_row()], [detail_row(), detail_row(number=2, price="2")]):
            fresh = self.send([statement_upload(rows=alt)]).data
            self.assertEqual(fresh["counts"]["conflict"], 1)
            self.assertFalse(fresh["token"])
        self.assertEqual(SettlementPrice.objects.count(), 2)

    def test_supply_is_separate_same_original_cannot_be_used_twice(self):
        first = statement_upload()
        token = self.send([first], supply="NORMAL").data["token"]
        self.assertEqual(self.send([first], token=token, supply="SUPPLEMENT").status_code, 409)
        self.assertEqual(self.send([first], token=token, supply="NORMAL").data["created"], 1)
        self.assertEqual(self.send([first], supply="SUPPLEMENT").data["counts"]["conflict"], 1)
        supplement = statement_upload(rows=[detail_row(price="2.5", quantity=4)])
        preview = self.send([supplement], supply="SUPPLEMENT").data
        self.assertEqual(preview["counts"]["new"], 1)
        self.assertIsNone(preview["rows"][0]["previous_price"])
        self.assertEqual(self.send([supplement], supply="SUPPLEMENT", token=preview["token"]).data["created"], 1)
        self.assertCountEqual(SettlementPrice.objects.values_list("supply_type", flat=True), ["NORMAL", "SUPPLEMENT"])

    def test_preview_rechecks_original_product_user_and_expiry(self):
        file = statement_upload()
        token = self.send([file]).data["token"]
        self.assertEqual(self.send([statement_upload(rows=[detail_row(quantity=9)])], token=token).status_code, 409)
        with patch("django.core.signing.time.time", return_value=4102444800):
            self.assertEqual(self.send([file], token=token).status_code, 409)
        self.client.force_authenticate(get_user_model().objects.create_user("another", is_superuser=True))
        self.assertEqual(self.send([file], token=token).status_code, 409)
        self.client.force_authenticate(self.user)
        ProductSpecification.objects.filter(pk=self.product.pk).update(is_active=False)
        self.assertEqual(self.send([file], token=token).status_code, 409)
        self.assertFalse(SettlementImport.objects.exists())

    def test_reject_invalid_scope_or_unsupported_file_set_before_saving(self):
        file = statement_upload()
        for field, value in {
            "product_specification_id": 999, "statement_rows": [4], "material": "UNKNOWN", "unit_price": "1.2",
            "evidence_order_ids": [0], "statement_month": "2027-02", "supply_type": "NORMAL",
        }.items():
            scope = self.scope(file)
            scope["records"][0][field] = value
            error = self.send([file], scope=scope)
            self.assertEqual(error.status_code, 400)
            self.assertNotIn("1.234567", str(error.data))
        scope = self.scope(file)
        self.assertEqual(self.send([file], scope=scope, supply="NORMAL").status_code, 400)
        self.assertEqual(self.send([file, statement_upload()]).status_code, 400)
        self.assertEqual(self.send([file], token="").status_code, 400)
        self.assertEqual(self.send([file], supply="BAD").status_code, 400)
        self.assertEqual(self.send([file], scope={**scope, "statement_sha256": {}}).status_code, 400)
        self.assertEqual(self.send([file], scope={**scope, "records": scope["records"] * 2}).status_code, 400)
        self.assertFalse(SettlementImport.objects.exists())

    def test_transaction_rolls_back_on_insert_failure_or_mismatched_readback(self):
        file = statement_upload()
        token = self.send([file]).data["token"]
        with patch.object(SettlementPrice.objects, "bulk_create", side_effect=IntegrityError):
            self.assertEqual(self.send([file], token=token).status_code, 409)
        with patch("orders.settlement.saved_row", return_value={"month": "wrong"}):
            self.assertEqual(self.send([file], token=token).status_code, 409)
        self.assertFalse(SettlementImport.objects.exists())
        self.assertFalse(SettlementPrice.objects.exists())

    def test_manager_only_including_restricted_roles_and_cache_headers(self):
        staff = get_user_model().objects.create_user("sample-staff", is_staff=True)
        for user in (None, staff):
            self.client.force_authenticate(user)
            self.assert_forbidden()
        for role in (READ_ONLY_GROUP_NAME, TABLET_GROUP_NAME, DISPATCH_READONLY_GROUP_NAME):
            group, _ = Group.objects.get_or_create(name=role)
            self.user.groups.add(group)
            self.client.force_authenticate(self.user)
            self.assert_forbidden()
            self.user.groups.remove(group)
        self.assertEqual(self.client.get(URL).status_code, 200)

    def assert_forbidden(self):
        self.assertEqual(self.client.get(URL).status_code, 403)
        self.assertEqual(self.send([statement_upload()]).status_code, 403)
        self.assertEqual(self.send([statement_upload()], token="invalid").status_code, 403)
