"""Synthetic board candidates. No historical import or customer media required."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from flowcards.models import StandardRevision
from flowcards.preparation import applicable_standards
from orders.models import BusinessImportBatch, ProductSpecification
from production.models import ProductionDailyLog, ProductionRun, ProductionRunOrder
from quality.models import (
    QualityEmployee, QualityOrder, QualityReturnAllocation, QualityReworkCase, QualityShipment,
    QualityShipmentBatch, QualityShipmentLine, QualityShipmentOrderAllocation, ReturnRework,
)

from .models import SourceState
from .sources import catalog


class DispatchFixtures:
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("dispatch-fixture")
        cls.product = ProductSpecification.objects.create(
            specification="SYNTH-01", material="TEST", main_image="product-specifications/fixture.png",
            default_inspection_mode="MACHINE",
        )
        cls.worker = QualityEmployee.objects.create(name="合成甲", employee_no="TEST-1", role="INSPECTOR")
        cls.other = QualityEmployee.objects.create(name="合成乙", employee_no="TEST-2", role="BOTH")

    def order(self, no, source="翔邦", **values):
        return QualityOrder.objects.create(
            order_no=no, item_no="1", source_system=source, order_quantity=100, created_by=self.user,
            specification=self.product.specification, material=self.product.material,
            product_specification=self.product, **values,
        )

    def ship(self, order, quantity=80):
        return QualityShipment.objects.create(
            shipment_no=f"SYN-{order.pk}", order=order, shipment_date=timezone.localdate(),
            inspection_quantity=quantity, qualified_quantity=quantity, shipped_quantity=quantity,
            inspector=self.worker, created_by=self.user,
        )

    def make_run(self, order, **values):
        run = ProductionRun.objects.create(
            order=order, order_no=order.order_no, specification=order.specification, material=order.material,
            order_quantity=100, product_specification=self.product, status="COMPLETED", is_ledger_only=True,
            cavities=15, planned_mold_count=10, created_by=self.user, **values,
        )
        ProductionDailyLog.objects.create(
            run=run, operator="合成", produced_mold_count=10, cavities_snapshot=10,
        )
        return run

    def weighted(self, first, second):
        batch = QualityShipmentBatch.objects.create(
            shipment_no="SYN-BATCH", status="CONFIRMED", order=first, inspector=self.worker, created_by=self.user,
        )
        line = QualityShipmentLine.objects.create(
            batch=batch, order=first, product_specification=self.product,
            unit_weight_g_snapshot=Decimal(1), net_weight_kg=Decimal("0.1"),
        )
        return [
            QualityShipmentOrderAllocation.objects.create(
                shipment_line=line, sequence=i, order=order, piece_start=start, piece_end=end,
                piece_quantity=end - start, net_weight_kg=Decimal(end - start) / 1000,
            )
            for i, (order, start, end) in enumerate([(first, 0, 60), (second, 60, 100)], 1)
        ]

    def return_case(self, allocations):
        line = allocations[0].shipment_line
        case = QualityReworkCase.objects.create(
            case_no="SYN-RETURN", origin="CUSTOMER_RETURN", shipment_unit_no=1, shipment_line=line,
            affected_quantity=100, status="WAITING_REWORK", created_by=self.user,
        )
        for allocation in allocations:
            QualityReturnAllocation.objects.create(
                case=case, shipment_line=line, shipment_order_allocation=allocation,
                piece_quantity=allocation.piece_quantity, net_weight_kg=allocation.net_weight_kg,
            )
        return case

    def piece_return(self, shipment):
        return ReturnRework.objects.create(
            shipment=shipment, returned_quantity=10, rework_date=timezone.localdate(), created_by=self.user,
            reason_category="APPEARANCE", responsible_inspector=self.worker, rework_employee=self.other,
        )


class DispatchSourceTests(DispatchFixtures, TestCase):
    def test_identity_allowlist_including_supplier_source_and_conflicting_import(self):
        batch = BusinessImportBatch.objects.create(
            source_type="FACTORY_WORK_CONTACT", created_by=self.user, parser="synthetic",
        )
        self.order("A", "供应商", source_batch=batch)
        self.order("C", "艾斯霖")
        self.order("B", "华橡", source_batch=batch)
        self.order("B-ORDER", "华橡")
        self.order("B-CODE", "", customer_code="B")
        self.order("B-CONFLICT", "翔邦", customer_code="华橡")
        self.order("MISSING", "")
        self.order("CONFLICT", "艾斯霖", source_batch=batch)
        self.order("VOID", "翔邦", status="CANCELLED")
        self.order("OLD", "翔邦", status="COMPLETED")
        rows = catalog()
        self.assertEqual({r["order_no"]: r["customer"] for r in rows if r["queue"]},
                         {"A": "A", "C": "C", "B-ORDER": "B", "B-CODE": "B"})
        self.assertEqual({r["order_no"] for r in rows}, {"A", "C", "OLD", "", "B-ORDER", "B-CODE"})
        self.assertEqual({r["customer"] for r in rows if r["group"] == "PRODUCT"}, {"A", "C", "B"})
        self.assertTrue(all(r["photo"].endswith("/fixture.png") and r["mode"] == "MACHINE" for r in rows))

    def test_standard_scope_is_batched_and_read_only(self):
        order = self.order("A")
        self.order("C", "艾斯霖")
        for i, (customer, mold, status) in enumerate([
            ("翔邦", "REQUIRED", "ACTIVE"), ("艾斯霖", "NOT_REQUIRED", "ACTIVE"),
            ("翔邦", "NOT_REQUIRED", "DRAFT"), ("其他", "NOT_REQUIRED", "ACTIVE"),
        ], 1):
            StandardRevision.objects.create(
                product=self.product, version=i, customer_key=customer, whole_mold=mold, status=status,
                created_by=self.user, request_key=f"request-{i}",
            )
        candidates = list(StandardRevision.objects.order_by("-version"))
        self.assertEqual(applicable_standards(self.product, None, [order]),
                         applicable_standards(self.product, None, [order], candidates=candidates))
        with CaptureQueriesContext(connection) as base:
            cards = {r["order_no"]: r["whole_mold"] for r in catalog() if r["queue"]}
        self.assertEqual(cards, {"A": "REQUIRED", "C": "NOT_REQUIRED"})
        for i in range(12):
            self.order(f"A-{i}")
        with self.assertNumQueries(len(base)):
            catalog()
        self.assertTrue(all(q["sql"].startswith("SELECT") for q in base))

    def test_order_only_and_station_standards_do_not_become_product_defaults(self):
        first = self.order("A1")
        self.order("A2")
        self.order("C", "艾斯霖")
        for version, values in enumerate([
            {"applicable_order": first, "whole_mold": "REQUIRED"},
            {"snapshot": {"applicability": {"station_id": 90000}}, "whole_mold": "NOT_REQUIRED"},
            {"snapshot": {"customer_reference": {"order_id": first.pk, "key": "stale"}},
             "applicable_order": first, "whole_mold": "NOT_REQUIRED"},
        ], 1):
            StandardRevision.objects.create(
                product=self.product, version=version, status="ACTIVE", request_key=f"scope-{version}",
                created_by=self.user, **values,
            )
        self.assertEqual({r["order_no"]: r["whole_mold"] for r in catalog() if r["queue"]},
                         {"A1": "REQUIRED", "A2": "UNKNOWN", "C": "UNKNOWN"})
        StandardRevision.objects.create(
            product=self.product, version=4, status="ACTIVE", request_key="scope-4",
            created_by=self.user, whole_mold="NOT_REQUIRED",
        )
        self.assertEqual({r["order_no"]: r["whole_mold"] for r in catalog() if r["queue"]},
                         {"A1": "UNKNOWN", "A2": "NOT_REQUIRED", "C": "NOT_REQUIRED"})

    def test_no_guess_by_specification_or_product_name_for_legacy_order(self):
        order = self.order("OLD")
        self.make_run(order)
        QualityOrder.objects.filter(pk=order.pk).update(product_specification=None)
        self.assertEqual([(r["group"], r["customer"], r["order_id"], r["queue"]) for r in catalog()],
                         [("PRODUCT", "B", None, False)])

    def test_completed_and_paused_batch_with_cavity_snapshot_and_old_task_recovery(self):
        order = self.order("A")
        end = timezone.now()
        run = self.make_run(order, loaded_at=end - timedelta(hours=1), unloaded_at=end)
        key = f"run:{run.pk}:{order.pk}"
        card, = [r for r in catalog() if r["queue"]]
        self.assertEqual((card["key"], card["group"], card["molds"], card["pieces"]), (key, "DONE", 10, 100))
        self.assertEqual(card["completed_at"], timezone.localtime(end).isoformat())
        ProductionRun.objects.filter(pk=run.pk).update(status="PAUSED_UNLOADED")
        self.assertEqual([r["group"] for r in catalog() if r["queue"]], ["LIVE"])
        QualityOrder.objects.filter(pk=order.pk).update(status="COMPLETED")
        self.assertNotIn(key, {r["key"] for r in catalog()})
        SourceState.objects.create(key=key, stage="DONE")
        self.assertIn(key, {r["key"] for r in catalog() if not r["queue"]})

    def test_combined_run_shows_shared_total_and_suppresses_unrelated_customer(self):
        first, second = self.order("1"), self.order("2")
        run = self.make_run(first)
        for order in (first, second):
            ProductionRunOrder.objects.create(run=run, order=order, planned_quantity=50)
        rows = [r for r in catalog() if r["queue"]]
        self.assertEqual({r["order_id"] for r in rows}, {first.pk, second.pk})
        self.assertTrue(all(r["combined"] and r["pieces"] == 100 for r in rows))
        QualityOrder.objects.filter(pk=second.pk).update(source_system="华橡")
        self.assertFalse(any(r["run_id"] or r["pieces"] for r in catalog()))
        self.assertEqual({r["order_id"]: r["customer"] for r in catalog() if r["queue"]},
                         {first.pk: "A", second.pk: "B"})

    def test_both_return_types_use_original_links_and_pending_status(self):
        first, second = self.order("1"), self.order("2")
        case = self.return_case(self.weighted(first, second))
        piece = self.piece_return(self.ship(self.order("C", "艾斯霖")))
        returned = [r for r in catalog() if r["group"] == "RETURN" and r["queue"]]
        self.assertEqual({r["order_no"]: r["pieces"] for r in returned}, {"1": 60, "2": 40, "C": 10})
        QualityReworkCase.objects.filter(pk=case.pk).update(status="RESHIPPED")
        ReturnRework.objects.filter(pk=piece.pk).update(status="COMPLETED")
        history = [r for r in catalog() if r["group"] == "RETURN"]
        self.assertEqual(len(history), 3)
        self.assertFalse(any(r["queue"] for r in history))

    def test_legacy_return_missing_exact_share_is_not_charged_to_anchor_order(self):
        first, second = self.order("A1"), self.order("A2")
        line = self.weighted(first, second)[0].shipment_line
        case = QualityReworkCase.objects.create(
            origin="CUSTOMER_RETURN", shipment_line=line, shipment_unit_no=1,
            affected_quantity=20, created_by=self.user,
        )

        def check_without_order():
            result, = [r for r in catalog() if r["return_id"] == case.pk]
            self.assertEqual(result["key"], f"return:{case.pk}:0")
            self.assertEqual((result["customer"], result["pieces"], result["product_id"]),
                             ("A", 20, self.product.pk))
            self.assertIsNone(result["order_id"])

        check_without_order()
        QualityReworkCase.objects.filter(pk=case.pk).update(shipment_line=None)
        check_without_order()
        QualityReturnAllocation.objects.create(
            case=case, shipment_line=line, piece_quantity=20, net_weight_kg=Decimal("0.02"),
        )
        check_without_order()
        for customer in ("华橡", "艾斯霖", ""):
            QualityOrder.objects.filter(pk=second.pk).update(source_system=customer)
            self.assertFalse(any(r["return_id"] for r in catalog()))

    def test_return_without_order_requires_explicit_customer_and_product(self):
        batch = QualityShipmentBatch.objects.create(
            shipment_no="SYN-NOORDER", status="CONFIRMED", customer="翔邦",
            product_specification=self.product, created_by=self.user,
        )
        case = QualityReworkCase.objects.create(
            origin="CUSTOMER_RETURN", shipment_batch=batch, shipment_unit_no=1,
            affected_quantity=20, created_by=self.user,
        )
        result, = [r for r in catalog() if r["queue"]]
        self.assertEqual((result["order_id"], result["return_id"], result["customer"]), (None, case.pk, "A"))
        QualityShipmentBatch.objects.filter(pk=batch.pk).update(customer="华橡")
        returned, = [r for r in catalog() if r["queue"]]
        self.assertEqual((returned["customer"], returned["order_id"]), ("B", None))
        QualityShipmentBatch.objects.filter(pk=batch.pk).update(customer="未知")
        self.assertFalse(any(r["queue"] for r in catalog()))
