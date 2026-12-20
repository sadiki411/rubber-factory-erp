from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from erp.permissions import DISPATCH_READONLY_GROUP_NAME, READ_ONLY_GROUP_NAME, TABLET_GROUP_NAME
from molds.cavities import coordinates, LayoutSerializer
from molds.models import CavityEvent, CavityPoint, MoldAsset
from production.models import ProductionRun, ProductionStation
from production.services import seed_default_stations
from .helpers import SeededRackMixin


class CavityTests(SeededRackMixin, TestCase):
    layout = dict(kind="offset", rows=10, columns=10, even_columns=9, shape="ring")
    workbench = "/api/orders/workbench/?kind=MOLD_REPAIR"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        seed_default_stations()
        cls.station = ProductionStation.objects.get(code="1")
        cls.mold = cls.create_mold("CAD-X", cls.slot("J01", 1))
        cls.url = f"/api/molds/{cls.mold.pk}/cavities/"
        cls.mount = f"/api/molds/{cls.mold.pk}/actions/load-machine/"
        cls.admin = get_user_model().objects.create_user(username="cad-admin", is_superuser=True)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.version = 0
        self.send("LAYOUT", layout=self.layout)

    def send(self, action, code="R1-C1", expected=200, **kwargs):
        body = {"revision": self.version, "action": action, "codes": [code], **kwargs}
        result = self.client.post(self.url, body, format="json")
        self.assertEqual(result.status_code, expected, result.content)
        if expected == 200:
            self.version = result.json()["revision"]
        return result.json()

    def mark(self, **kwargs):
        self.send("OPEN_REPAIR", face="下模", defect="崩口", **kwargs)

    def test_layouts_defaults_coordinate_stability_and_conflict(self):
        for kind, total in [("grid", 100), ("offset", 95), ("double", 200), ("double-offset", 190)]:
            serializer = LayoutSerializer(data={**self.layout, "kind": kind})
            serializer.is_valid(raise_exception=True)
            self.assertEqual(len(coordinates(serializer.validated_data)), total)
        self.mark(code="R2-C9")
        self.send("LAYOUT", expected=400, layout={**self.layout, "hidden": ["R2-C9"]})
        self.send("LAYOUT", expected=400, layout={**self.layout, "overrides": {"2": 8}})
        self.send("LAYOUT", expected=400, layout={**self.layout, "hidden": ["R2-C10"]})
        self.send("LAYOUT", expected=400, layout=self.layout, revision=1)
        self.send("LAYOUT", expected=400, layout=self.layout, expected_default=7, sync_default=True)
        result = self.send("LAYOUT", layout={**self.layout, "overrides": {"1": 9}, "hidden": ["R1-C1"]},
                           expected_default=None, sync_default=True)
        self.assertEqual(result["default_cavities"], 93)
        self.assertEqual(result["points"][0]["code"], "R2-C9")
        self.send("OPEN_REPAIR", expected=400, face="待查", defect="毛边厚")
        self.assertEqual(CavityPoint.objects.count(), 1)

    def test_batch_atomic_workbench_history_and_undo(self):
        self.mark(codes=["R1-C1", "R1-C2"])
        self.send("EDIT", face="都有", note="检查", defect="毛边厚")
        self.send("FINISH", method="补焊")
        self.send("FINISH", codes=["R1-C2", "R1-C1"], expected=400)
        self.assertEqual(self.client.get(self.workbench).json()["results"][0]["quantity"], 1)
        self.send("REOPEN")
        self.send("FINISH", method="打磨")
        self.mark()
        self.send("FINISH", method="清理")
        self.assertEqual(CavityPoint.objects.get(code="R1-C1").repairs, 2)
        self.send("DELETE", code="R1-C2")
        self.assertEqual(self.client.get(self.workbench).json()["count"], 0)
        self.send("UNDO", code="R1-C2")
        rows = self.client.get("/api/molds/?repair_only=1").json()["results"]
        self.assertEqual(rows[0]["cavity_summary"]["open"], 1)
        self.assertEqual(self.client.get(self.url + "?history=1&code=R1-C1").json()["events"][0]["after"]["method"], "清理")

    def test_dead_stays_visible_and_releasable_only_by_admin(self):
        self.mark()
        self.send("DEAD_CAVITY", note="模仁破损")
        self.send("DEAD_CAVITY", code="R1-C2")
        for action in ("UNDO", "RELEASE", "DELETE", "OPEN_REPAIR"):
            self.send(action, expected=403)
        summary = self.client.get(f"/api/molds/{self.mold.pk}/").json()["cavity_summary"]
        self.assertEqual((summary["open"], summary["dead"], summary["effective"]), (0, 2, 93))
        self.assertEqual(self.client.get(self.workbench).json()["count"], 0)
        self.client.force_authenticate(self.admin)
        self.send("RELEASE", note="换模仁")
        self.assertEqual(CavityEvent.objects.first().before["status"], "DEAD_CAVITY")
        self.assertEqual(self.client.post(self.mount, {"machine_id": self.station.machine_id}).status_code, 200)
        self.assertFalse(CavityEvent.objects.filter(action="MOUNT").exists())

    def test_dispatch_and_readonly(self):
        self.mark()
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        for name in [TABLET_GROUP_NAME, DISPATCH_READONLY_GROUP_NAME, READ_ONLY_GROUP_NAME]:
            self.admin.groups.set([Group.objects.get_or_create(name=name)[0]])
            self.client.force_authenticate(self.admin)
            for query in ["", "?history=1", "?mount=1"]:
                self.assertEqual(self.client.get(self.url + query).status_code, 200 if name == READ_ONLY_GROUP_NAME else 403)
            for action in ("LAYOUT", "OPEN_REPAIR", "FINISH", "DELETE", "RELEASE", "EDIT"):
                self.send(action, expected=403)
        self.assertEqual(CavityEvent.objects.count(), 2)

    def test_start_requires_current_snapshot_atomic_and_idempotent(self):
        self.mark()
        run = ProductionRun.objects.create(station=self.station, mold=self.mold, order_no="TEST",
            specification="Demo", material="NBR", order_quantity=100, cavities=12, planned_mold_count=9,
            estimated_hours="2.00", status="PLANNED", created_by=self.user)
        path = f"/api/production/runs/{run.pk}/start/"
        denied = self.client.post(path, {"confirm_warnings": True}, format="json")
        self.assertEqual(denied.status_code, 409, denied.content)
        token = denied.json()["mount_warning"]["repair_confirmation"]
        self.send("EDIT", note="新情况")
        self.assertEqual(self.client.post(path, {"repair_confirmation": token}).status_code, 409)
        self.mold.refresh_from_db()
        self.assertEqual(self.mold.status, MoldAsset.Status.IN_STOCK)
        token = self.client.get(self.url + "?mount=1").json()["repair_confirmation"]
        self.assertEqual(self.client.post(path, {"repair_confirmation": token}).status_code, 200)
        self.assertEqual(self.client.post(path, {}).status_code, 200)
        self.version = self.client.get(self.url).json()["revision"]
        self.send("FINISH")
        audit = run.record_audits.get(reason="紧急带病上模")
        self.assertEqual(audit.after["mount_confirmation"]["points"][0]["note"], "新情况")
        self.assertEqual(audit.changed_by, self.user)
        self.assertEqual(run.cavities, 12)
        self.assertEqual(CavityEvent.objects.filter(action="MOUNT").count(), 1)
        run.status = "PAUSED_ON_MACHINE"
        ProductionRun.objects.filter(pk=run.pk).update(status=run.status, paused_at=timezone.now())
        self.mark()
        self.assertEqual(self.client.post(path.replace("start", "resume"), {}).status_code, 409)

    def test_quick_mount_and_direct_creation_are_independent(self):
        self.mark()
        body = {"machine_id": self.station.machine_id}
        warning = self.client.post(self.mount, body)
        self.assertEqual(warning.status_code, 409)
        token = warning.json()["mount_warning"]["repair_confirmation"]
        self.client.force_authenticate(self.admin)
        body["repair_confirmation"] = token
        self.assertEqual(self.client.post(self.mount, body).status_code, 409)
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.post(self.mount, body).status_code, 200)
        direct = dict(station_id=self.station.pk, mold_id=self.mold.pk, order_no="TEST-DIRECT",
                      specification="Demo", material="NBR", order_quantity=100, cavities=12,
                      planned_mold_count=9, loaded_at=timezone.now().isoformat(), status="RUNNING")
        response = self.client.post("/api/production/runs/", direct, format="json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertFalse(ProductionRun.objects.exists())
        direct["repair_confirmation"] = response.json()["mount_warning"]["repair_confirmation"]
        response = self.client.post("/api/production/runs/", direct, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(CavityEvent.objects.filter(action="MOUNT").count(), 2)
