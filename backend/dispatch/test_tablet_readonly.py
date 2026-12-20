"""The dispatch + read-only role has exactly one business write endpoint."""
import re
import secrets
import uuid
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.schemas.generators import EndpointEnumerator
from rest_framework.test import APITestCase

from erp.permissions import (
    BUSINESS_MANAGER_GROUP_NAME, DISPATCH_READONLY_GROUP_NAME, READ_ONLY_GROUP_NAME, TABLET_GROUP_NAME,
)
from production.models import PRODUCTION_FINANCIAL_FIELDS

from .models import DispatchEvent, WorkLog
from .test_dispatch import URL, at
from .test_sources import DispatchFixtures

SESSION = "/api/auth/session/"


class DispatchReadOnlyTests(DispatchFixtures, APITestCase):
    def setUp(self):
        self.set_groups(DISPATCH_READONLY_GROUP_NAME)
        self.client.force_login(self.user)
        self.order_a = self.order("ISOLATED-A")
        self.key = f"order:{self.order_a.pk}"

    def set_groups(self, *names):
        self.user.groups.set([Group.objects.get_or_create(name=name)[0] for name in names])

    def command(self, action, *, expected=200, **fields):
        with patch("dispatch.services.timezone.now", return_value=at(9)):
            result = self.client.post(URL, {
                "request_id": str(uuid.uuid4()), "version": 0, "action": action, **fields,
            }, format="json")
        self.assertEqual(result.status_code, expected, result.content)
        return result.json()

    def real_login(self):
        self.client.logout()
        password = secrets.token_urlsafe(32)
        self.user.set_password(password)
        self.user.save(update_fields=["password"])
        result = self.client.post("/api/auth/login/", {
            "username": self.user.get_username(), "password": password,
        }, format="json", REMOTE_ADDR="192.0.2.77")
        self.assertEqual(result.status_code, 200)
        session = self.client.get(SESSION).json()["user"]
        self.assertEqual(session, result.json()["user"])
        return session

    def test_login_issued_for_ninety_days_revocation_invalidates_session(self):
        session = self.real_login()
        self.assertTrue(session["dispatch_readonly"])
        self.assertTrue(session["read_only"])
        self.assertFalse(session["dispatch_only"])
        self.assertFalse(session["can_manage_business"])
        self.assertAlmostEqual(self.client.session.get_expiry_age(), 90 * 86400, delta=5)

        # Once ungrouped, a regular ERP user would have business write access.
        # The original tablet session must not inherit that access.
        self.user.groups.clear()
        self.assertEqual(self.client.post("/api/orders/orders/", {}, format="json").status_code, 403)
        self.assertFalse(self.client.get(SESSION).json()["authenticated"])

    def test_removing_both_reader_groups_cannot_promote_an_existing_session(self):
        self.set_groups(DISPATCH_READONLY_GROUP_NAME, READ_ONLY_GROUP_NAME)
        session = self.real_login()
        self.assertTrue(session["read_only"])
        self.assertFalse(session["dispatch_readonly"])
        self.command("start", source_key=self.key, process="CHECK", employee_id=self.worker.pk, expected=403)
        self.user.groups.clear()
        self.assertFalse(self.client.get(SESSION).json()["authenticated"])
        self.assertEqual(self.client.post("/api/orders/orders/", {}, format="json").status_code, 403)

    def test_manual_start_undo_and_routing_allowed_machine_and_restore_forbidden(self):
        self.assertEqual(self.client.get(URL).status_code, 200)
        log = self.command("start", source_key=self.key, process="CHECK", employee_id=self.worker.pk)
        self.command("void", log_id=log["log_id"], version=1)
        self.command("restore", log_id=log["log_id"], version=2, expected=403)
        self.command("route", source_key=self.key, stage="MACHINE")
        self.command("start", source_key=self.key, process="MACHINE", version=1, expected=403)
        self.assertEqual(list(WorkLog.objects.values_list("status", flat=True)), ["VOID"])
        self.assertEqual(set(DispatchEvent.objects.values_list("action", flat=True)), {"start", "void", "route"})

    def test_site_reads_without_finance_reports_or_management_even_with_manager_group(self):
        run = self.make_run(self.order_a)
        for groups in ((DISPATCH_READONLY_GROUP_NAME,), (DISPATCH_READONLY_GROUP_NAME, BUSINESS_MANAGER_GROUP_NAME)):
            self.set_groups(*groups)
            session = self.client.get(SESSION).json()["user"]
            self.assertFalse(session["can_manage_business"])
            self.assertTrue(session["read_only"])
            for path in ("/api/orders/orders/", "/api/orders/product-specifications/", "/api/production/runs/",
                         "/api/quality/shipments/", "/api/quality/rework-cases/", "/api/inventory/locations/",
                         "/api/inventory/batches/", "/api/molds/", URL):
                with self.subTest(groups=groups, path=path):
                    self.assertEqual(self.client.get(path).status_code, 200)
            detail = self.client.get(f"/api/production/runs/{run.pk}/")
            self.assertEqual(detail.status_code, 200)
            self.assertTrue(PRODUCTION_FINANCIAL_FIELDS.isdisjoint(detail.json()))
            summary = self.client.get("/api/quality/summary/")
            self.assertEqual(summary.status_code, 200)
            self.assertNotIn("employee_stats", summary.json())
            for path in ("/admin/", "/admin/auth/user/", "/api/schema/", "/api/docs/",
                         "/api/analytics/", "/api/analytics/dashboard/",
                         "/api/analytics/quality-employee-details/", "/api/analytics/financial-entries/",
                         "/api/analytics/manual-entries/", "/api/production/performance/monthly/",
                         URL + "report/", URL + "audit/"):
                with self.subTest(groups=groups, path=path):
                    self.assertEqual(self.client.get(path).status_code, 403)
            self.assertEqual(self.client.patch(f"/api/orders/orders/{self.order_a.pk}/", {
                "order_quantity": 123,
            }, format="json").status_code, 403)
        self.order_a.refresh_from_db()
        self.assertEqual(self.order_a.order_quantity, 100)

    def test_all_registered_non_dispatch_business_writes_denied_before_mutation(self):
        writes = [(path, method) for path, method, _ in EndpointEnumerator().get_api_endpoints()
                  if path.startswith("/api/") and not path.startswith("/api/auth/") and path != URL
                  and method in {"POST", "PUT", "PATCH", "DELETE"}]
        self.assertGreater(len(writes), 100)
        with CaptureQueriesContext(connection) as queries:
            for path, method in writes:
                target = re.sub(r"\{[^}]+\}|<[^>]+>", "999999", path)
                if "/imports/" in path or "/ledger-imports/" in path:
                    target = target.replace("/999999/", "/00000000-0000-0000-0000-000000000001/")
                with self.subTest(method=method, path=target):
                    result = self.client.generic(method, target, "{}", content_type="application/json")
                    self.assertEqual(result.status_code, 403, result.content)
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))

    def test_restrictive_existing_roles_take_priority(self):
        for groups in ((READ_ONLY_GROUP_NAME,), (READ_ONLY_GROUP_NAME, DISPATCH_READONLY_GROUP_NAME)):
            self.set_groups(*groups)
            session = self.client.get(SESSION).json()["user"]
            self.assertTrue(session["read_only"])
            self.assertFalse(session["dispatch_readonly"])
            self.command("start", source_key=self.key, process="CHECK", employee_id=self.worker.pk, expected=403)
        self.assertFalse(DispatchEvent.objects.exists())
        self.set_groups(DISPATCH_READONLY_GROUP_NAME, TABLET_GROUP_NAME)
        session = self.client.get(SESSION).json()["user"]
        self.assertTrue(session["dispatch_only"])
        self.assertFalse(session["dispatch_readonly"])
        self.assertEqual(self.client.get("/api/orders/orders/").status_code, 403)
        self.command("start", source_key=self.key, process="CHECK", employee_id=self.worker.pk)
