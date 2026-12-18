from datetime import datetime, time, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from orders.models import OrderYieldRemainder
from orders.yields import order_yields
from production.models import ProductionRunOrder
from quality.models import (
    QualityOrder, ShipmentSupplementDeliveryAdjustment, ShipmentSupplementIssue, ShipmentSupplementOrigin,
)
from quality.services import delivered_quantities_by_order

from .models import BEIJING, WorkLog
from .reports import build_report
from .test_sources import DispatchFixtures


class DispatchReportTests(DispatchFixtures, TestCase):
    def log(self, order=None, process="CHECK", *, worker=None, hours=1, status="DONE", customer="A"):
        start = datetime(2026, 12, 1, 8, tzinfo=BEIJING)
        return WorkLog.objects.create(
            order=order, product=self.product, customer=customer,
            employee=None if process == "MACHINE" else worker or self.worker,
            source_key=f"order:{order.pk}" if order else f"product:{self.product.pk}:{customer}",
            started_at=start, ended_at=start + timedelta(hours=hours), status=status, process=process,
        )

    def test_a_net_by_authoritative_share_release_and_actual_return_never_double_subtracted(self):
        first, second = self.order("A1"), self.order("A2")
        allocations = self.weighted(first, second)
        batch = allocations[0].shipment_line.batch
        batch.inspectors.add(self.worker)
        issue = ShipmentSupplementIssue.objects.create(
            product=self.product, kind="REPLACEMENT", reason="测试", created_by=self.user,
        )
        origin = ShipmentSupplementOrigin.objects.create(issue=issue, batch=batch, unit_no=1)
        ShipmentSupplementDeliveryAdjustment.objects.create(
            origin=origin, allocation=allocations[0], unit_no=1, piece_quantity=20, evidence="测试凭证",
        )
        records = [self.log(first), self.log(second, hours=3)]
        shares = {}
        original = delivered_quantities_by_order([first.pk, second.pk])
        self.assertEqual(original, {first.pk: 40, second.pk: 40})
        self.assertEqual(original, delivered_quantities_by_order(original, attributed_shipments=shares))
        self.assertEqual(sum(shares.values()), 80)
        with CaptureQueriesContext(connection) as captured:
            report = build_report(records)
        self.assertTrue(all(q["sql"].startswith("SELECT") for q in captured))
        person, = report["manual"]
        self.assertEqual((person["output"], person["total_seconds"], person["per_hour"]), (80, 14400, 20))
        self.return_case(allocations)
        person, = build_report(records)["manual"]
        self.assertEqual(person["output"], 0)
        self.assertIsNone(person["per_hour"])

    def test_a_shared_and_unassigned_not_given_to_one_worker_and_void_time_excluded(self):
        order = self.order("A")
        shipment = self.ship(order)
        shipment.inspectors.add(self.other)
        rows = [self.log(order), self.log(order, "REWORK", status="VOID")]
        report = build_report(rows)
        self.assertIsNone(report["manual"][0]["output"])
        self.assertEqual(report["orders"][0]["seconds"]["REWORK"], 0)
        shipment.inspectors.clear()
        report = build_report(rows)
        self.assertEqual(report["manual"][0]["per_hour"], 80)
        shipment.inspector = None
        shipment.save()
        self.assertIsNone(build_report(rows)["manual"][0]["output"])

    def test_c_team_uses_remainder_and_order_yield_without_personal_allocation(self):
        order = self.order("C", "艾斯霖", status="COMPLETED")
        self.piece_return(self.ship(order))
        run = self.make_run(order)
        data = order_yields([order.pk])[order.pk]
        OrderYieldRemainder.objects.create(
            group_key=data["group_key"], source_run_ids=[run.pk], source_order_ids=[order.pk],
            production_quantity_snapshot=100, shipped_quantity_snapshot=70, remaining_quantity=20,
            confirmed_by=self.user,
        )
        report = build_report([
            self.log(order, "TRIM", customer="C"), self.log(order, "CHECK", worker=self.other, hours=2, customer="C"),
        ])
        self.assertEqual(report["manual"], [])
        team, = report["orders"]
        self.assertEqual((team["output"], team["total_seconds"], team["per_hour"]), (90, 10800, 30))
        self.assertEqual(team["yield_percent"], "90.00")
        self.assertEqual((team["seconds"]["TRIM"], team["seconds"]["CHECK"]), (3600, 7200))

    def test_combined_yield_is_not_per_order_remainder(self):
        orders = [self.order(n, "艾斯霖", status="COMPLETED") for n in ("C1", "C2")]
        run = self.make_run(orders[0])
        for order in orders:
            self.ship(order, 40)
            ProductionRunOrder.objects.create(run=run, order=order, planned_quantity=50)
        data = order_yields([orders[0].pk])[orders[0].pk]
        OrderYieldRemainder.objects.create(
            group_key=data["group_key"], source_run_ids=[run.pk], source_order_ids=data["order_ids"],
            production_quantity_snapshot=100, shipped_quantity_snapshot=80, remaining_quantity=20,
            confirmed_by=self.user,
        )
        team = build_report([self.log(o, customer="C") for o in orders])["orders"]
        self.assertEqual(len(team), 2)
        self.assertTrue(all(r["combined"] and r["yield_percent"] == "100.00" and r["per_hour"] is None for r in team))

    def test_machine_plus_whole_kept_separate_and_mixed_check_ambiguous(self):
        order = self.order("A")
        self.ship(order)
        records = [self.log(order, "WHOLE"), self.log(order, "MACHINE", hours=2)]
        report = build_report(records)
        self.assertEqual(report["machine"][0]["per_hour"], 40)
        self.assertEqual(report["orders"][0]["total_seconds"], 3600)
        self.assertIsNone(report["manual"][0]["output"])
        mixed = build_report(records + [self.log(order, "CHECK")])
        self.assertIsNone(mixed["machine"][0]["per_hour"])
        self.assertIsNone(mixed["manual"][0]["per_hour"])

    def test_no_derived_output_for_missing_facts_and_no_other_customer(self):
        order = self.order("A")
        log = self.log(order)
        self.assertIsNone(build_report([log])["manual"][0]["output"])
        self.ship(order)
        log.ended_at = log.started_at
        self.assertIsNone(build_report([log])["manual"][0]["per_hour"])
        QualityOrder.objects.filter(pk=order.pk).update(source_system="华橡")
        self.assertEqual(build_report([log]), {"orders": [], "manual": [], "machine": []})
        unlinked = build_report([self.log(process="REWORK")])
        self.assertIsNone(unlinked["orders"][0]["order_id"])
        self.assertIsNone(unlinked["manual"][0]["per_hour"])

    def test_correction_switches_owner_and_uses_real_break_and_overtime(self):
        order = self.order("A")
        self.ship(order, 90)
        log = self.log(order, worker=self.other, hours=12)
        log.shift_start = time(8)
        log.shift_end = time(18)
        log.rest_start = time(12)
        log.rest_end = time(13)
        self.assertIsNone(build_report([log])["manual"][0]["per_hour"])
        log.employee = self.worker
        row, = build_report([log])["manual"]
        self.assertEqual((row["total_seconds"], row["output"], row["per_hour"]), (9 * 3600, 90, 10))
        log.overtime = True
        row, = build_report([log])["manual"]
        self.assertEqual((row["total_seconds"], row["per_hour"]), (11 * 3600, 8.18))
        log.ended_at = log.started_at + timedelta(hours=7)
        row, = build_report([log])["manual"]
        self.assertEqual((row["total_seconds"], row["per_hour"]), (6 * 3600, 15))
        log.status = "VOID"
        self.assertFalse(build_report([log])["manual"])

    def test_manual_product_hours_include_unlinked_rework_once_without_reusing_output(self):
        order = self.order("A")
        self.ship(order)
        records = [self.log(order, p) for p in ("WHOLE", "TRIM", "CHECK")]
        unlinked = self.log(process="REWORK")
        row, = build_report([*records, unlinked])["manual"]
        self.assertEqual((row["output"], row["total_seconds"], row["per_hour"]), (80, 14400, 20))
        self.assertIn("未关联订单", row["note"])
        unlinked.order = order
        linked, = build_report([*records, unlinked])["manual"]
        self.assertEqual((linked["output"], linked["total_seconds"], linked["per_hour"]), (80, 14400, 20))
        self.assertNotIn("未关联订单", linked["note"])

    def test_machine_and_combined_yield_are_scoped_by_customer(self):
        first = self.order("A", status="COMPLETED")
        second = self.order("C", "艾斯霖", status="COMPLETED")
        run = self.make_run(first)
        for order, quantity in ((first, 30), (second, 70)):
            self.ship(order, quantity)
            ProductionRunOrder.objects.create(run=run, order=order, planned_quantity=quantity)
        self.assertEqual(order_yields([first.pk])[first.pk]["yield_percent"], "100.00")
        records = [self.log(first, "MACHINE"), self.log(second, "MACHINE", customer="C", hours=2)]
        report = build_report(records)
        self.assertEqual({r["customer"]: r["per_hour"] for r in report["machine"]}, {"A": 30, "C": 35})
        self.assertTrue(all(r["combined"] and r["yield_percent"] is None for r in report["orders"]))
        QualityOrder.objects.filter(pk=second.pk).update(source_system="华橡")
        scoped = build_report(records)
        self.assertEqual([r["customer"] for r in scoped["machine"]], ["A"])
        self.assertIsNone(scoped["orders"][0]["yield_percent"])
