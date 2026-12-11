from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from erp.permissions import READ_ONLY_GROUP_NAME
from production.models import (
    PRODUCTION_FINANCIAL_FIELDS,
    ProductionImportBatch,
    ProductionRun,
    ProductionStation,
)

from .helpers import ProductionTestMixin, grant_business_management, production_workbook_upload


class ProductionBusinessAccessTests(ProductionTestMixin, TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.run = ProductionRun.objects.create(
            station=ProductionStation.objects.get(code="1"),
            order_no="ACCESS-FINANCE",
            specification="合成权限样本",
            material="NBR",
            order_quantity=600,
            cavities=6,
            planned_mold_count=100,
            estimated_hours=2,
            unit_price=12,
            material_unit_price=25,
            labor_cost=70,
            settlement_notes="合成结算备注",
            created_by=self.user,
        )
        self.run_url = f"/api/production/runs/{self.run.pk}/"

    def test_run_list_detail_board_summary_and_monthly_enforce_role(self):
        month = timezone.localdate().strftime("%Y-%m")
        month_url = f"/api/production/performance/monthly/?month={month}"
        for role in ("employee", "staff", "manager", "readonly_manager", "superuser"):
            with self.subTest(role=role):
                self.user.is_staff = role == "staff"
                self.user.is_superuser = role == "superuser"
                self.user.save(update_fields=("is_staff", "is_superuser"))
                self.user.groups.clear()
                if role in {"manager", "readonly_manager"}:
                    grant_business_management(self.user)
                if role == "readonly_manager":
                    self.user.groups.add(Group.objects.create(name=READ_ONLY_GROUP_NAME))
                permitted = role in {"manager", "superuser"}
                for url in (self.run_url, "/api/production/runs/"):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    data = response.json()
                    record = data["results"][0] if "results" in data else data
                    self.assertEqual(record["order_no"], "ACCESS-FINANCE")
                    self.assertEqual(record["planned_mold_count"], 100)
                    if permitted:
                        self.assertEqual(record["unit_price"], "12.0000")
                        self.assertEqual(record["settlement_notes"], "合成结算备注")
                    else:
                        self.assertTrue(PRODUCTION_FINANCIAL_FIELDS.isdisjoint(record))
                board = self.client.get("/api/production/board/")
                self.assertEqual(board.status_code, 200, board.content)
                board_runs = [
                    station["run"]
                    for group in board.json()["groups"]
                    for station in group["stations"]
                    if station["run"]
                ]
                self.assertEqual(board_runs[0]["order_no"], "ACCESS-FINANCE")
                self.assertNotIn("unit_price", board_runs[0])
                self.assertEqual("good_quantity" in board_runs[0], permitted)
                summary = self.client.get("/api/production/summary/")
                self.assertEqual(summary.status_code, 200, summary.content)
                self.assertEqual(summary.json()["planned_quantity"], 600)
                self.assertEqual("financial_basis" in summary.json(), permitted)
                self.assertEqual("profit" in summary.json(), permitted)
                monthly = self.client.get(month_url)
                self.assertEqual(monthly.status_code, 200 if permitted else 403)
                self.assertIn("no-store", monthly.headers["Cache-Control"])
                self.assertEqual(
                    self.client.get(self.run_url + "settlement/").status_code,
                    200 if permitted else 403,
                )

    def test_regular_edit_works_and_settlement_payload_is_rejected_atomically(self):
        update = self.client.patch(self.run_url, {"notes": "现场交接"}, format="json")
        self.assertEqual(update.status_code, 200, update.content)
        denied = self.client.patch(
            self.run_url, {"unit_price": "3", "notes": "越权混合请求"}, format="json"
        )
        self.assertEqual(denied.status_code, 403, denied.content)
        self.assertEqual(
            self.client.post(self.run_url + "settlement/", {}, format="json").status_code,
            403,
        )
        self.run.refresh_from_db()
        self.assertEqual(self.run.unit_price, 12)
        self.assertEqual(self.run.notes, "现场交接")
        self.assertFalse(self.run.settlement_revisions.exists())

    def test_financial_import_preview_and_stored_batch_access_follow_current_role(self):
        card = {
            "station_code": "2",
            "order_no": "ACCESS-IMPORT",
            "status": ProductionRun.Status.PLANNED,
            "unit_price": None,
            "material_unit_price": None,
        }
        preview_url = "/api/production/imports/preview/"
        commit_url = "/api/production/imports/commit/"
        self.assertEqual(
            self.client.post(
                preview_url, {"file": production_workbook_upload([{**card, "unit_price": 0}])}
            ).status_code,
            403,
        )
        self.assertFalse(ProductionImportBatch.objects.exists())
        grant_business_management(self.user)
        financial_preview = self.client.post(
            preview_url, {"file": production_workbook_upload([{**card, "unit_price": 25}])}
        )
        self.assertEqual(financial_preview.status_code, 200, financial_preview.content)
        token = financial_preview.json()["token"]
        batch = ProductionImportBatch.objects.get(pk=token)
        batch.payload["rows"][0].pop("has_financial_data")
        batch.save(update_fields=["payload"])
        self.user.groups.clear()
        self.assertEqual(self.client.post(commit_url, {"token": token}, format="json").status_code, 403)
        self.assertEqual(self.client.get(f"/api/production/imports/{token}/errors/").status_code, 403)
        self.assertEqual(ProductionImportBatch.objects.get(pk=token).status, "PREVIEWED")
        self.assertFalse(ProductionRun.objects.filter(order_no="ACCESS-IMPORT").exists())

        ordinary = self.client.post(preview_url, {"file": production_workbook_upload([card])})
        self.assertEqual(ordinary.status_code, 200, ordinary.content)
        self.assertEqual(ordinary.json()["error_count"], 0, ordinary.json()["issues"])
        self.assertTrue(PRODUCTION_FINANCIAL_FIELDS.isdisjoint(ordinary.json()["rows"][0]))
        posted = self.client.post(commit_url, {"token": ordinary.json()["token"]}, format="json")
        self.assertEqual(posted.status_code, 200, posted.content)
        self.assertEqual(posted.json(), {"imported_count": 1, "log_count": 0})

    def test_admin_model_permissions_alone_cannot_access_internal_finance(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="production",
            codename__in=[
                "view_productionrun", "change_productionrun",
                "view_productionimportbatch", "view_productionsettlementrevision",
            ],
        ))
        self.client.force_login(self.user)
        for path in (
            f"/admin/production/productionrun/{self.run.pk}/change/",
            "/admin/production/productionimportbatch/",
            "/admin/production/productionsettlementrevision/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
