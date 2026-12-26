from concurrent.futures import ThreadPoolExecutor
import threading
from django.db import close_old_connections
from rest_framework.test import APIClient
from django.test import TransactionTestCase
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from erp.permissions import READ_ONLY_GROUP_NAME
from inventory.models import InventoryContainer, InventoryOutboundLine, InventoryTransaction, OutboundPackage, OutboundShare
from orders.models import ProductSpecification
from quality.models import QualityOrder, QualityShipment, QualityShipmentBatch, ShipmentSupplementIssue
from . import test_inventory_api as fixture


@override_settings(QUALITY_SUPPLEMENTS_ENABLED=True)
class OutboundShippingTests(APITestCase):
    receipt = fixture.InventoryApiTests.receipt
    api = "/api/inventory/outbounds/"

    def setUp(self):
        fixture.InventoryApiTests.setUp(self)
        self.prod = ProductSpecification.objects.create(specification="100A", material="NBR")
        self.order = QualityOrder.objects.create(order_no="DEMO-ONE", item_no="01", order_quantity=100,
            specification="100A", material="NBR", product_specification=self.prod, source_system="翔邦", created_by=self.user)
        self.ids = []
        for i, qty in enumerate((30, 50)):
            res = self.receipt(quantity=qty, bag_count=1, pieces_per_bag=qty, batch_no="LOT-" + str(i))
            self.assertEqual(res.status_code, 201, res.content)
            res = self.client.post(self.api, {"order_id": self.order.pk, "outbound_no": "DEMO-O-" + str(i),
                "lines": [{"container_id": res.json()["id"], "quantity": qty}]}, format="json")
            self.assertEqual(res.status_code, 201, res.content)
            self.ids.append(InventoryOutboundLine.objects.get(outbound_id=res.json()["id"]).pk)
        self.initial = InventoryTransaction.objects.count()

    def pack(self, ref, nums, used=(0, 0)):
        return {"reference": ref, "sources": [{"line_id": self.ids[i], "quantity": n, "expected_used": used[i]}
                                              for i, n in enumerate(nums) if n]}

    def job(self, *packs, **kw):
        return dict({"request_id": str(uuid4()), "kind": "REQUEST", "product_id": self.prod.pk,
                     "shipment_date": timezone.localdate().isoformat(), "reason": "合成临时要货", "packages": list(packs)}, **kw)

    def send(self, data, status=201):
        res = self.client.post(self.api + "dispatch/", data, format="json")
        self.assertEqual(res.status_code, status, res.content)
        return res.json()

    def ledger(self, **params):
        res = self.client.get(self.api + "ledger/", params)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()["results"]

    def test_multi_pack_merged_split_idempotency_and_readback(self):
        job = self.job(self.pack("B1", (30, 15)), self.pack("B2", (0, 35)), requested_quantity=80)
        saved = self.send(job)
        self.assertFalse(saved["replayed"])
        self.assertTrue(self.send(job)["replayed"])
        self.assertEqual(len(saved["packages"]), 2)
        self.assertEqual(ShipmentSupplementIssue.objects.count(), 1)
        self.assertEqual(OutboundShare.objects.count(), 3)
        self.assertEqual(list(QualityShipmentBatch.objects.order_by("id").values_list("lines__piece_quantity", flat=True)), [45, 35])
        self.assertEqual(self.client.get(self.api + "dispatch/" + job["request_id"] + "/").json()["packages"], saved["packages"])
        self.assertEqual(self.client.get("/api/quality/shipment-batches/").status_code, 200)
        self.assertEqual(sum(row["remaining"] for row in self.ledger()), 0)
        self.assertFalse(InventoryContainer.objects.filter(quantity__gt=0).exists())
        self.assertEqual(InventoryTransaction.objects.count(), self.initial)
        self.assertFalse(QualityShipment.objects.exists())
        self.send(dict(job, reason="changed"), 400)
        self.send(self.job(self.pack("NEW", (1,))), 400)

    def test_history_for_empty_stock_exact_filters(self):
        today = timezone.localdate().isoformat()
        rows = self.ledger(specification="100A", material="NBR", product_id=self.prod.pk, order_no="DEMO-ONE",
                           date_from=today, date_to=today)
        self.assertEqual(sum(r["quantity"] for r in rows), 80)
        self.assertEqual(len(self.ledger(outbound_no="DEMO-O-0")), 1)
        self.assertEqual(self.ledger(material="other"), [])
        self.assertTrue(all(r["location"] and not r["blocked"] for r in rows))
        self.assertEqual(self.ledger(order_no="ONE"), [])

    def test_validated_legacy_source(self):
        InventoryOutboundLine.objects.filter(pk=self.ids[0]).update(source_snapshot=None)
        line = self.ledger(outbound_no="DEMO-O-0")[0]
        self.assertTrue(line["needs_check"])
        job = self.job(self.pack("B3", (12,)))
        self.send(job, 400)
        self.send(dict(job, checked_history=True))
        self.assertEqual(self.ledger(outbound_no="DEMO-O-0")[0]["remaining"], 18)

    def test_no_new_package_when_last_fails(self):
        self.send(self.job(self.pack("B4", (30,)), self.pack("B5", (0, 50)), requested_quantity=60), 400)
        self.assertFalse(OutboundPackage.objects.exists())
        self.assertFalse(ShipmentSupplementIssue.objects.exists())
        self.assertFalse(QualityShipmentBatch.objects.exists())
        self.send(self.job(self.pack("B6", (20,)), self.pack("B7", (11,))), 400)
        self.assertFalse(OutboundShare.objects.exists())

    def test_stale_balances_and_reference_reuse(self):
        self.send(self.job(self.pack("B8", (10,))))
        self.send(self.job(self.pack("B9", (10,))), 400)
        self.send(self.job(self.pack("B8", (0, 1))), 400)
        self.send(self.job(self.pack("B9", (20,), (10,))))
        self.assertEqual(OutboundPackage.objects.count(), 2)

    def test_grade_invalid_void_and_material_mismatch(self):
        line = InventoryOutboundLine.objects.get(pk=self.ids[0])
        other = ProductSpecification.objects.create(specification="100A", material="OTHER")
        self.send(self.job(self.pack("BX", (3,)), product_id=other.pk), 400)
        line.source_snapshot["quality_status"] = "FAILED"
        line.save()
        self.send(self.job(self.pack("BX", (3,))), 400)
        line.outbound.status = "VOID"
        line.outbound.save()
        self.assertIn("无效", self.ledger(outbound_no="DEMO-O-0")[0]["blocked"])

    def test_order_piece_shipment_and_no_amount_change(self):
        pack = dict(self.pack("COUNT-1", (30, 20)), inspection_quantity=51, qualified_quantity=50, defective_quantity=1)
        job = self.job(pack, kind="ORDER", order_id=self.order.pk, inspector_id=self.inspector.pk)
        self.send(job)
        shipment = QualityShipment.objects.get()
        self.assertEqual(shipment.shipped_quantity, 50)
        self.assertEqual(self.client.patch(f"/api/quality/shipments/{shipment.pk}/",
            {"shipped_quantity": 49}, format="json").status_code, 400)
        self.assertEqual(InventoryTransaction.objects.count(), self.initial)

    def test_replacement_keeps_original_delivery_and_checked_history(self):
        job = self.job(self.pack("REPLACE-1", (2,)), kind="REPLACEMENT", reason="合成换新")
        self.send(job)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "OPEN")
        self.assertFalse(QualityShipment.objects.exists())
        self.assertEqual(self.ledger(outbound_no="DEMO-O-0")[0]["uses"][0]["kind"], "REPLACEMENT")
        line = InventoryOutboundLine.objects.get(pk=self.ids[1])
        line.outbound.shipment_ref = "REPLACE-1"
        line.outbound.save()
        self.send(self.job(self.pack("REPLACE-2", (0, 2)), checked_history=True), 400)

    def test_read_only_can_view_not_submit(self):
        who = get_user_model().objects.create_user(username="readonly-ledger")
        who.groups.add(Group.objects.get_or_create(name=READ_ONLY_GROUP_NAME)[0])
        self.client.force_authenticate(who)
        self.assertEqual(len(self.ledger()), 2)
        self.send(self.job(self.pack("B10", (1,))), 403)


@override_settings(QUALITY_SUPPLEMENTS_ENABLED=True)
class ConcurrentDispatchTests(TransactionTestCase):
    client_class = APIClient
    receipt = fixture.InventoryApiTests.receipt
    setUp = OutboundShippingTests.setUp
    api = OutboundShippingTests.api
    pack = OutboundShippingTests.pack
    job = OutboundShippingTests.job

    def test_two_operators_share_one_stock_balance(self):
        gate = threading.Barrier(2)
        second = get_user_model().objects.create_user(username="other-warehouse-operator")

        def submit(user, payload):
            close_old_connections()
            try:
                client = APIClient()
                client.force_authenticate(user)
                gate.wait(timeout=10)
                result = client.post(self.api + "dispatch/", payload, format="json")
                return result.status_code, result.json()
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, user, self.job(self.pack("CONCURRENT-" + str(n), (20,))))
                       for n, user in enumerate([self.user, second])]
            results = [f.result(timeout=30) for f in futures]
        self.assertEqual(sorted(s for s, _ in results), [201, 400], results)
        self.assertEqual(OutboundShare.objects.get().quantity, 20)
        self.assertEqual(OutboundPackage.objects.count(), 1)
