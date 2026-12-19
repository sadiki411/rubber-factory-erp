from uuid import uuid4

from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from erp.permissions import BUSINESS_MANAGER_GROUP_NAME
from quality.models import QualityEmployee

from .models import DispatchEvent
from .test_sources import DispatchFixtures


class DispatchAuditTests(DispatchFixtures, APITestCase):
    url = "/api/dispatch/audit/"

    def setUp(self):
        self.user.groups.add(Group.objects.get_or_create(name=BUSINESS_MANAGER_GROUP_NAME)[0])
        self.client.force_login(self.user)

    def event(self, key, before, after, action="edit"):
        return DispatchEvent.objects.create(
            actor=self.user, action=action, source_key=key, before=before, after=after, request_id=uuid4(),
        )

    def test_before_and_after_use_original_references_and_employee_directory(self):
        first, second = self.order("TEST-OLD", status="COMPLETED"), self.order("TEST-NEW")
        run = self.make_run(first)
        case = self.return_case(self.weighted(first, second))
        before = {
            "source_key": f"run:{run.pk}:{first.pk}", "order_id": first.pk, "run_id": run.pk,
            "employee_id": self.worker.pk, "process": "WHOLE", "status": "DONE",
            "started_at": "2026-12-18T07:31:12.123456+08:00", "notes": "WHOLE",
        }
        after = {
            "source_key": f"return:{case.pk}:{second.pk}", "return_id": case.pk, "order_id": second.pk,
            "employee_id": self.other.pk, "process": "REWORK", "status": "ACTIVE",
        }
        event = self.event(after["source_key"], before, after)
        QualityEmployee.objects.filter(pk=self.worker.pk).update(name="更名工", is_active=False)
        with CaptureQueriesContext(connection) as queries:
            result = self.client.get(self.url)
        self.assertEqual(result.status_code, 200)
        self.assertTrue(all(q["sql"].startswith("SELECT") for q in queries))
        entry, = result.json()["events"]
        self.assertEqual(entry["before"]["employee_name"], "更名工")
        self.assertEqual(entry["after"]["employee_name"], self.other.name)
        self.assertEqual(entry["before"]["notes"], "WHOLE")
        self.assertIn("生产任务", entry["before"]["source_label"])
        self.assertIn("订单 TEST-OLD / 项次 1", entry["before"]["source_label"])
        self.assertEqual(entry["source_label"], entry["after"]["source_label"])
        self.assertIn("订单 TEST-NEW / 项次 1", entry["source_label"])
        self.assertIn(case.case_no, entry["source_label"])
        self.assertIn(self.product.specification, entry["source_label"])
        for hidden in ["source_key", "employee_id", "order_id", "log_id", "run:", "return:", "操作员 #",
                       self.user.username]:
            self.assertNotIn(hidden, str(entry))
        event.refresh_from_db()
        self.assertEqual((event.before, event.after, event.source_key), (before, after, after["source_key"]))

    def test_stage_only_and_historical_unknown_sources_are_readable(self):
        order = self.order("TEST-C", "艾斯霖")
        shipment = self.ship(order)
        case = self.piece_return(shipment)
        self.event(f"piece:{case.pk}:{order.pk}", {"stage": "MANUAL"}, {"stage": "MACHINE"}, "route")
        self.event(f"product:{self.product.pk}:C", {}, {"employee_id": 999999})
        self.event("archived:unknown", {}, {"stage": "WHOLE"})
        unknown, temporary, piece = self.client.get(self.url).json()["events"]
        self.assertEqual(unknown["source_label"], "原任务待核")
        self.assertEqual(temporary["after"]["employee_name"], "原员工待核")
        self.assertIn("临时返工", temporary["source_label"])
        self.assertIn(self.product.specification, temporary["source_label"])
        self.assertIn("艾斯霖", piece["source_label"])
        self.assertIn(shipment.shipment_no, piece["source_label"])
        self.assertIn(order.order_no, piece["source_label"])
        self.assertEqual(piece["before"], {"stage": "MANUAL"})

    def test_distinct_people_with_same_name_get_directory_numbers(self):
        QualityEmployee.objects.filter(pk=self.other.pk).update(name=self.worker.name)
        self.event(f"product:{self.product.pk}:A",
                   {"employee_id": self.worker.pk}, {"employee_id": self.other.pk})
        entry, = self.client.get(self.url).json()["events"]
        self.assertEqual(entry["before"]["employee_name"], f"{self.worker.name}（{self.worker.employee_no}）")
        self.assertEqual(entry["after"]["employee_name"], f"{self.worker.name}（{self.other.employee_no}）")
