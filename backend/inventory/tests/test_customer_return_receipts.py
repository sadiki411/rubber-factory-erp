"""Physical stock / delivery boundary, with synthetic packages only."""
from django.test import TestCase
from django.utils import timezone

from inventory.models import InventoryContainer, InventoryLocation, InventoryTransaction
from quality.models import QualityReworkCase, QualityShipmentBatch
from quality.services import delivered_quantities_by_order
from quality.tests.helpers import QualityTestMixin
from quality.tests import test_manual_return_reship as fixtures


class CustomerReturnReceiptTests(QualityTestMixin, TestCase):
    batch_endpoint = fixtures.ManualReturnReshipTests.batch_endpoint
    return_endpoint = fixtures.ManualReturnReshipTests.return_endpoint
    bind = fixtures.ManualReturnReshipTests.bind
    fixture = fixtures.ManualReturnReshipTests.fixture
    manual_return = fixtures.ManualReturnReshipTests.manual_return
    context = fixtures.ManualReturnReshipTests.context
    endpoint = "/api/inventory/return-receipts/"

    def test_shared_k10_books_each_package_once_and_individually_leaves_stock(self):
        batch = self.fixture(count=2)
        first = self.manual_return(batch)
        second = self.manual_return(batch, unit=2)
        body = {"case_ids": [first.pk, second.pk, first.pk], "customer_only": "L",
                "received_on": timezone.localdate().isoformat()}
        self.assertEqual(self.client.post(self.endpoint, body, format="json").status_code, 403)
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        before = delivered_quantities_by_order([self.order.pk, self.target.pk])
        preview = self.client.post(self.endpoint, body, format="json")
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.data["total"], 200)
        self.assertFalse(InventoryLocation.objects.filter(code="K10").exists())
        self.assertCountEqual([a["quantity"] for a in preview.data["rows"][0]["allocations"]], [60, 40])
        token = preview.data["token"]
        self.assertEqual(self.client.post(self.endpoint, {**body, "token": token, "customer_only": "OTHER"}, format="json").status_code, 400)
        saved = self.client.post(self.endpoint, {**body, "token": token}, format="json")
        self.assertEqual(saved.status_code, 201, saved.content)
        self.assertEqual(saved.data["total"], 200)
        self.assertEqual(self.client.post(self.endpoint, {**body, "token": token}, format="json").status_code, 400)
        location = InventoryLocation.objects.get(code="K10")
        a, b = InventoryContainer.objects.filter(location=location).select_related("batch").order_by("id")
        self.assertEqual((a.batch.source_return_case_id, b.batch.source_return_case_id), (first.pk, second.pk))
        self.assertEqual((a.batch.customer_only, a.batch.quality_status), ("L", "FAILED"))
        self.assertFalse(self.context(first)["eligible"])
        result = self.client.post("/api/inventory/outbounds/", {"lines": [{"container_id": a.pk, "quantity": 100}]}, format="json")
        self.assertEqual(result.status_code, 201, result.content)
        self.assertEqual(InventoryContainer.objects.filter(location=location).get().pk, b.pk)
        self.assertEqual(InventoryTransaction.objects.filter(to_location=location).count(), 2)
        self.assertEqual(delivered_quantities_by_order([self.order.pk, self.target.pk]), before)
        self.assertEqual(QualityReworkCase.objects.count(), 2)
        self.assertEqual(QualityShipmentBatch.objects.count(), 1)
