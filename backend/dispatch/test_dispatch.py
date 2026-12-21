import secrets
import uuid
from datetime import datetime, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from erp.permissions import BUSINESS_MANAGER_GROUP_NAME, READ_ONLY_GROUP_NAME, TABLET_GROUP_NAME
from flowcards.models import StandardRevision
from inventory.models import InventoryTransaction
from production.models import ProductionRun
from quality.models import QualityReworkCase, QualityReturnAllocation
from quality.services import delivered_quantities_by_order
from .models import BEIJING, DispatchEvent, DispatchRequest, SourceState, WorkLog
from .test_sources import DispatchFixtures

URL = "/api/dispatch/"


def at(hour, minute=0, day=18):
    return datetime(2026, 12, day, hour, minute, tzinfo=BEIJING)


class DispatchTests(DispatchFixtures, APITestCase):
    def setUp(self):
        self.tablet = get_user_model().objects.create_user("synthetic-dispatch-tablet")
        self.tablet.groups.add(Group.objects.get_or_create(name=TABLET_GROUP_NAME)[0])
        self.user.groups.add(Group.objects.get_or_create(name=BUSINESS_MANAGER_GROUP_NAME)[0])
        self.client.force_login(self.tablet)
        self.a = self.order("TEST-A")
        self.c = self.order("TEST-C", "艾斯霖")
        self.ak, self.ck = f"order:{self.a.pk}", f"order:{self.c.pk}"

    def standard(self, mold="REQUIRED"):
        StandardRevision.objects.create(product=self.product, version=1, status="ACTIVE",
                                        customer_key="翔邦", whole_mold=mold,
                                        created_by=self.user, request_key="dispatch-test")

    def get_board(self, now=at(14)):
        with patch("dispatch.board.timezone.now", return_value=now):
            result = self.client.get(URL)
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def cmd(self, action, when=at(8), expected=200, **details):
        data = {"action": action, "request_id": str(uuid.uuid4()), "version": 0, **details}
        with patch("dispatch.services.timezone.now", return_value=when):
            result = self.client.post(URL, data, format="json")
        self.assertEqual(result.status_code, expected, result.content)
        return result.json()

    def route(self, key, stage="MANUAL", **params):
        return self.cmd("route", source_key=key, stage=stage, **params)

    def start(self, key, when=at(8), **params):
        return self.cmd("start", when, **{
            "source_key": key, "employee_id": self.worker.pk, "process": "CHECK", **params,
        }).get("log_id")

    def record(self, action, log_id, when=at(9), **params):
        return self.cmd(action, when, **{
            "log_id": log_id, "version": WorkLog.objects.get(pk=log_id).version, **params,
        })

    def test_whole_routing_machine_transfer_and_reopen(self):
        self.standard()
        self.assertEqual(next(r for r in self.get_board()["sources"] if r["key"] == self.ak)["stage"], "WHOLE")
        self.route(self.ak, "MACHINE", expected=400)
        whole = self.start(self.ak, process="WHOLE")
        self.assertEqual(self.record("finish", whole)["stage"], "CHOOSE")
        self.route(self.ak, "MACHINE", version=1, when=at(9))
        self.start(self.ak, version=2, when=at(10), process="MACHINE", expected=403)
        self.client.force_login(self.user)
        machine = self.start(self.ak, at(10), version=2, process="MACHINE", employee_id=None)
        self.assertEqual(self.get_board()["logs"][0]["process"], "MACHINE")
        self.client.force_login(self.tablet)
        self.assertNotIn(machine, [r["id"] for r in self.get_board()["logs"]])
        self.record("void", machine, at(11), expected=403)
        self.route(self.ak, "MANUAL", version=2, when=at(11), expected=403)
        self.client.force_login(self.user)
        self.route(self.ak, "MANUAL", version=2, when=at(11))
        self.assertEqual(WorkLog.objects.get(pk=machine).effective_seconds, 3600)
        self.assertEqual(self.get_board()["logs"][0]["source"]["stage"], "MANUAL")
        self.route(self.ak, "MACHINE", version=2, expected=409)
        check = self.start(self.ak, at(11), version=3)
        self.assertEqual(self.record("finish", check, at(14))["stage"], "DONE")
        reopened = self.record("reopen", check, at(15))
        self.assertEqual(reopened["stage"], "MANUAL")
        self.assertEqual(WorkLog.objects.get(pk=check).effective_seconds, 7200)
        self.assertNotEqual(reopened["log_id"], check)

    def test_only_required_defaults_to_whole_and_preserves_explicit_choices(self):
        self.standard("NOT_REQUIRED")

        def sources():
            return {r["key"]: r for r in self.get_board()["sources"]}

        rows = sources()
        for key, mold in ((self.ak, "NOT_REQUIRED"), (self.ck, "UNKNOWN")):
            self.assertEqual((rows[key]["whole_mold"], rows[key]["mode"], rows[key]["stage"]),
                             (mold, "MACHINE", "MANUAL"))
        self.assertFalse(SourceState.objects.exists())
        self.route(self.ak, "MACHINE")
        self.route(self.ck, "WHOLE")
        self.product.default_inspection_mode = "UNSET"
        self.product.save()
        rows = sources()
        self.assertEqual((rows[self.ak]["stage"], rows[self.ck]["stage"]), ("MACHINE", "WHOLE"))
        self.route(self.ck, "RESET", version=1)
        self.assertEqual(sources()[self.ck]["stage"], "MANUAL")
        self.assertTrue(self.start(self.ck, version=2))

    def test_paused_check_restarted_or_resumed_preserves_previous_time(self):
        for action, key, worker in (("start", self.ak, self.worker), ("resume", self.ck, self.other)):
            with self.subTest(action=action):
                first = self.start(key, employee_id=worker.pk)
                self.record("pause", first)
                paused = next(r for r in self.get_board()["logs"] if r["id"] == first)
                self.assertTrue(paused["pause_pending"])
                self.assertFalse(paused["pause_superseded"])
                second = self.start(key, at(10)) if action == "start" else self.record("resume", first, at(10))["log_id"]
                for status in ("ACTIVE", "DONE"):
                    if status == "DONE":
                        self.record("finish", second, at(11))
                    rows = {r["id"]: r for r in self.get_board()["logs"]}
                    self.assertEqual(rows[second]["status"], status)
                    self.assertFalse(rows[second]["pause_pending"])
                    self.assertTrue(rows[first]["pause_superseded"])
                    self.assertFalse(rows[first]["pause_pending"])
                    self.assertEqual((rows[first]["status"], rows[first]["effective_seconds"], rows[first]["ended_at"]),
                                     ("PAUSED", 3600, at(9).isoformat()))

    def test_pending_pauses_are_scoped_to_worker_source_and_process(self):
        first = self.start(self.ak)
        self.record("pause", first)
        other_worker = self.start(self.ak, at(9), employee_id=self.other.pk)
        other_process = self.start(self.ak, at(9), process="TRIM")
        self.record("pause", other_process, at(10))
        other_source = self.start(self.ck, at(10))
        rows = {r["id"]: r for r in self.get_board()["logs"]}
        self.assertEqual({pk for pk, r in rows.items() if r["pause_pending"]}, {first, other_process})
        self.assertFalse(any(r["pause_superseded"] for r in rows.values()))
        self.assertEqual((rows[other_source]["status"], rows[other_worker]["status"]), ("ACTIVE", "ACTIVE"))
        self.record("finish", other_worker, at(11))
        self.assertFalse(any(r["pause_pending"] for r in self.get_board()["logs"]))

    def test_only_latest_valid_pause_pending_for_both_tablet_and_manager(self):
        first = self.start(self.ak)
        self.record("pause", first)
        latest = self.record("resume", first, at(10))["log_id"]
        self.record("pause", latest, at(11))
        voided = self.start(self.ak, at(12))
        self.record("void", voided, at(13))
        temp = self.start(f"product:{self.product.pk}:A", at(13), temporary=True, process="REWORK")
        self.record("pause", temp, at(14))
        for user in (self.tablet, self.user):
            self.client.force_login(user)
            rows = self.get_board()["logs"]
            self.assertEqual([r["id"] for r in rows if r["pause_pending"]], [latest])
            self.assertFalse(next(r for r in rows if r["id"] == latest)["pause_superseded"])
            self.assertEqual(any(r["id"] == voided for r in rows), user == self.user)

    def test_machine_pending_only_latest_pause_until_resumed_rerouted_or_finished(self):
        self.client.force_login(self.user)

        def pending():
            return [r["id"] for r in self.get_board(at(17))["logs"] if r["machine_pending"]]

        self.route(self.ak, "MACHINE")
        first = self.start(self.ak, at(8), process="MACHINE", version=1, employee_id=None)
        self.assertEqual(pending(), [])
        self.record("pause", first, at(9))
        self.assertEqual(pending(), [first])
        self.route(self.ak, "MANUAL", when=at(9), version=1)
        self.assertEqual(pending(), [])
        self.route(self.ak, "MACHINE", when=at(10), version=2)
        self.assertEqual(pending(), [first])
        second = self.record("resume", first, at(10))["log_id"]
        self.assertEqual(pending(), [])
        self.assertTrue(next(r for r in self.get_board()["logs"] if r["id"] == first)["pause_superseded"])
        self.record("pause", second, at(11))
        self.assertEqual(pending(), [second])
        self.record("void", second, at(11, 10))
        self.assertEqual(pending(), [])
        self.record("restore", second, at(11, 15))
        self.assertEqual(pending(), [second])
        self.record("finish", second, at(12))
        self.assertEqual(pending(), [])
        self.route(self.ak, "MACHINE", when=at(13), version=4)
        self.assertEqual(pending(), [])
        third = self.start(self.ak, at(13), process="MACHINE", version=5, employee_id=None)
        self.record("pause", third, at(14))
        self.assertEqual(pending(), [third])
        self.record("void", third, at(15))
        self.assertEqual(pending(), [])
        self.assertEqual(WorkLog.objects.get(pk=first).status, "PAUSED")

    def test_unrouted_legacy_clocks_remain_operable_without_rewriting_history(self):
        self.standard("NOT_REQUIRED")
        machine = WorkLog.objects.create(source_key=self.ak, customer="A", product=self.product, order=self.a,
                                         process="MACHINE", shift_start=time.min, shift_end=time.max, started_at=at(8))
        whole = WorkLog.objects.create(source_key=self.ck, customer="C", product=self.product, order=self.c,
                                       process="WHOLE", employee=self.worker, started_at=at(8), ended_at=at(9),
                                       status="PAUSED")
        self.client.force_login(self.user)
        with CaptureQueriesContext(connection) as queries:
            logs = {r["id"]: r for r in self.get_board()["logs"]}
        self.assertFalse(any(q["sql"].startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))
        self.assertEqual(logs[machine.pk]["source"]["stage"], "MACHINE")
        self.assertEqual(logs[whole.pk]["source"]["stage"], "WHOLE")
        self.assertFalse(logs[machine.pk]["machine_pending"])
        self.assertFalse(SourceState.objects.exists())
        next_day = {r["id"]: r for r in self.get_board(at(8, day=19))["logs"]}
        self.assertTrue(next_day[machine.pk]["machine_pending"])
        self.assertTrue(next_day[machine.pk]["pause_pending"])
        self.assertTrue(next_day[whole.pk]["pause_pending"])
        continued = self.record("resume", machine.pk, at(8, day=19))["log_id"]
        self.assertEqual(self.record("finish", continued, at(9, day=19))["stage"], "DONE")
        self.assertEqual(self.record("finish", whole.pk, at(9, day=19))["stage"], "CHOOSE")
        self.assertEqual(WorkLog.objects.get(pk=machine.pk).started_at, at(8))

    def test_machine_switch_and_pause_independent_of_lunch(self):
        self.client.force_login(self.user)
        self.route(self.ak, "MACHINE")
        self.route(self.ck, "MACHINE")
        first = self.start(self.ak, at(11), process="MACHINE", employee_id=None, version=1)
        second = self.start(self.ck, at(14), process="MACHINE", employee_id=None, version=1)
        self.assertEqual(WorkLog.objects.get(pk=first).effective_seconds, 10800)
        self.record("pause", second, at(15))
        third = self.record("resume", second, at(16))["log_id"]
        self.record("finish", third, at(17))
        self.assertEqual(self.client.get(URL+"report/").json()["machine"][0]["total_seconds"], 7200)
        self.assertFalse(WorkLog.objects.filter(status="ACTIVE").exists())

    def test_switch_lunch_cutoff_and_manual_overtime_use_frozen_schedule(self):
        self.other.work_start_time, self.other.work_end_time = time(8), time(18)
        self.other.save()
        self.route(self.ak)
        self.route(self.ck)
        first = self.start(self.ak, at(7), version=1)
        short = self.start(self.ak, at(7), version=1, employee_id=self.other.pk)
        second = self.start(self.ck, at(12, 30), version=1)
        self.assertEqual(WorkLog.objects.get(pk=first).effective_seconds, 16200)
        self.other.work_end_time = time(19)
        self.other.save()
        with CaptureQueriesContext(connection) as sql:
            rows = {r["id"]: r for r in self.get_board(at(9, day=19))["logs"]}
        self.assertFalse(any(q["sql"].startswith(("INSERT", "UPDATE", "DELETE")) for q in sql))
        self.assertEqual(rows[short]["effective_seconds"], 9 * 3600)
        self.assertEqual(rows[second]["effective_seconds"], 23400)
        self.assertTrue(rows[short]["auto_paused"])
        self.assertTrue(rows[short]["pause_pending"])
        self.assertEqual(rows[short]["status"], "PAUSED")
        self.record("edit", short, at(9, day=19), employee_id=self.other.pk, process="CHECK",
                    source_key=self.ak, started_at=at(7), ended_at=at(20), overtime=True)
        self.assertEqual(WorkLog.objects.get(pk=short).effective_seconds, 11 * 3600)
        self.record("edit", short, at(9, day=19), employee_id=self.other.pk, process="CHECK",
                    source_key=self.ak, started_at=at(7), ended_at=at(2, day=19), overtime=True, expected=400)
        self.assertEqual(WorkLog.objects.get(pk=short).effective_seconds, 11 * 3600)

    def test_after_hours_requires_fresh_consent_for_start_resume_and_reopen(self):
        self.other.work_end_time = time(18)
        self.other.save()
        employees = {e["id"]: e for e in self.get_board()["employees"]}
        self.assertEqual(employees[self.worker.pk]["work_end_time"], "19:30")
        self.assertEqual(employees[self.other.pk]["work_end_time"], "18:00")
        error = self.cmd("start", at(18), source_key=self.ak, employee_id=self.other.pk, process="CHECK", expected=400)
        self.assertIn("18:00", error["detail"])
        self.assertIn("本次按加班计时", error["detail"])
        self.assertFalse(WorkLog.objects.exists())
        self.assertFalse(DispatchEvent.objects.exists())
        first = self.start(self.ak, at(18), employee_id=self.other.pk, overtime=True)
        row = self.get_board(at(18, 15))["logs"][0]
        self.assertEqual((row["status"], row["overtime"], row["effective_seconds"]), ("ACTIVE", True, 900))
        self.record("pause", first, at(18, 30))
        self.record("resume", first, at(19), expected=400)
        second = self.record("resume", first, at(19), overtime=True)["log_id"]
        self.assertEqual(self.record("finish", second, at(20))["stage"], "DONE")
        self.record("reopen", second, at(21), expected=400)
        self.assertEqual(SourceState.objects.get(key=self.ak).stage, "DONE")
        self.assertEqual(WorkLog.objects.count(), 2)
        self.other.work_end_time = time(19, 30)
        self.other.save()
        third = self.record("reopen", second, at(21, 30), overtime=True)["log_id"]
        self.assertEqual(WorkLog.objects.get(pk=first).shift_end, time(18))
        self.assertEqual(WorkLog.objects.get(pk=third).shift_end, time(19, 30))
        self.record("edit", third, at(22), employee_id=self.other.pk, source_key=self.ak, process="CHECK",
                    started_at=at(21, 30), ended_at=None, overtime=True, notes="补记")
        self.record("edit", third, at(22), employee_id=self.other.pk, source_key=self.ak, process="CHECK",
                    started_at=at(21, 30), ended_at=None, overtime=False, expected=400)
        row = self.get_board(at(9, day=19))["logs"][0]
        self.assertEqual((row["status"], row["ended_at"], row["effective_seconds"]),
                         ("PAUSED", at(0, day=19).isoformat(), 9000))
        self.assertTrue(row["auto_paused"])
        self.assertEqual(WorkLog.objects.get(pk=third).status, "ACTIVE")
        self.record("edit", third, at(9, day=19), employee_id=self.other.pk, source_key=self.ak, process="CHECK",
                    started_at=at(21, 30), ended_at=at(0, day=19), overtime=True, notes="更正备注")
        self.record("edit", third, at(9, day=19), employee_id=self.other.pk, source_key=self.ak, process="CHECK",
                    started_at=at(21, 30), ended_at=at(0, 1, day=19), overtime=True, expected=400)
        self.assertEqual(WorkLog.objects.get(pk=third).effective_seconds, 9000)
        self.assertTrue(DispatchEvent.objects.filter(action="shift_end", log_id=third).exists())

    def test_stale_overtime_flag_cannot_extend_a_day_shift_and_switch_is_reversible(self):
        first = self.start(self.ak, at(8), overtime=True)
        self.assertFalse(WorkLog.objects.get(pk=first).overtime)
        self.start(self.ck, at(19, 30), expected=400)
        self.assertEqual(WorkLog.objects.count(), 1)
        second = self.start(self.ck, at(20), overtime=True)
        old = WorkLog.objects.get(pk=first)
        self.assertEqual((old.status, old.ended_at, old.effective_seconds), ("PAUSED", at(19, 30), 37800))
        key = f"product:{self.product.pk}:A"
        self.start(key, at(21), process="REWORK", temporary=True, expected=400)
        self.assertEqual(WorkLog.objects.get(pk=second).status, "ACTIVE")
        wrong = self.start(key, at(21), process="REWORK", temporary=True, overtime=True)
        self.assertEqual(WorkLog.objects.get(pk=second).effective_seconds, 3600)
        self.record("void", wrong, at(21, 5))
        self.assertEqual(WorkLog.objects.get(pk=second).status, "ACTIVE")
        self.record("finish", second, at(21, 30))
        self.assertEqual(WorkLog.objects.get(pk=second).effective_seconds, 5400)

    def test_shared_inspection_and_replayed_request_never_double_count(self):
        self.route(self.ck)
        request_id = str(uuid.uuid4())
        first = self.start(self.ck, version=1, request_id=request_id)
        self.assertEqual(self.start(self.ck, version=1, request_id=request_id), first)
        self.start(self.ck, version=1, employee_id=self.other.pk, request_id=request_id, expected=409)
        self.start(self.ck, version=1, expected=400)
        self.assertEqual(WorkLog.objects.count(), 1)
        other = self.start(self.ck, version=1, employee_id=self.other.pk)
        self.assertEqual(self.record("finish", first)["stage"], "MANUAL")
        self.assertEqual(self.record("finish", other)["stage"], "DONE")
        self.assertEqual(WorkLog.objects.count(), 2)
        self.assertEqual(DispatchRequest.objects.count(), 5)

    def test_return_skip_restore_temporary_then_link_preserves_original_balances(self):
        temporary = self.start(f"product:{self.product.pk}:A", process="REWORK", temporary=True)
        self.record("finish", temporary, at(10))
        self.assertFalse(QualityReworkCase.objects.exists())
        case = self.return_case(self.weighted(self.a, self.order("TEST-SECOND")))
        key = f"return:{case.pk}:{self.a.pk}"

        def business():
            return [list(QualityReworkCase.objects.values()), list(QualityReturnAllocation.objects.values()),
                    list(InventoryTransaction.objects.values()), delivered_quantities_by_order([self.a.pk])]
        before = business()
        self.route(key, "SKIP", when=at(11))
        self.assertEqual(SourceState.objects.get(key=key).stage, "SKIP")
        self.route(key, "RESET", version=1, when=at(11))
        self.assertEqual(SourceState.objects.get(key=key).stage, "MANUAL")
        self.record("edit", temporary, at(11), employee_id=self.worker.pk, source_key=key,
                    process="REWORK", started_at=at(8), ended_at=at(10))
        linked = WorkLog.objects.get(pk=temporary)
        self.assertEqual((linked.return_case, linked.order, linked.temporary), (case, self.a, False))
        self.assertEqual(before, business())
        c_case = self.piece_return(self.ship(self.c))
        self.route(f"piece:{c_case.pk}:{self.c.pk}", "SKIP", expected=400)

    def test_live_run_allows_parallel_whole_check_trim_and_repeated_batches(self):
        run = self.make_run(self.a)
        ProductionRun.objects.filter(pk=run.pk).update(status="RUNNING", loaded_at=at(7), is_ledger_only=False)
        key = f"run:{run.pk}:{self.a.pk}"
        before = ProductionRun.objects.values().get(pk=run.pk)
        check = self.start(key)
        whole = self.start(key, process="WHOLE", employee_id=self.other.pk)
        self.assertEqual(len([r for r in self.get_board()["logs"] if r["status"] == "ACTIVE"]), 2)
        self.record("finish", whole)
        self.assertEqual(WorkLog.objects.get(pk=check).status, "ACTIVE")
        self.record("finish", check)
        trim = self.start(key, at(10), process="TRIM")
        self.record("finish", trim, at(11))
        second = self.start(key, at(11))
        self.assertNotEqual(self.record("finish", second, at(12))["stage"], "DONE")
        self.assertEqual(before, ProductionRun.objects.values().get(pk=run.pk))
        ProductionRun.objects.filter(pk=run.pk).update(status="COMPLETED", unloaded_at=at(12, 30))
        final = self.start(key, at(13), process="WHOLE")
        check = self.start(key, at(13), employee_id=self.other.pk)
        self.record("finish", final, at(14))
        self.assertEqual(self.record("finish", check, at(14))["stage"], "DONE")

    def test_required_whole_can_run_with_manual_but_never_on_returns(self):
        self.standard()
        check = self.start(self.ak)
        self.assertEqual(self.record("finish", check)["stage"], "WHOLE")
        whole = self.start(self.ak, at(9), process="WHOLE")
        self.start(self.ak, at(9), employee_id=self.other.pk, process="TRIM")
        self.record("finish", whole, at(10))
        case = self.piece_return(self.ship(self.a))
        self.start(f"piece:{case.pk}:{self.a.pk}", at(11), process="WHOLE", expected=400)

    def test_group_start_is_atomic_idempotent_and_uses_individual_shifts(self):
        self.other.work_start_time, self.other.work_end_time = time(8), time(18)
        self.other.save()
        original = self.start(self.ak, at(17))
        ids = [self.worker.pk, self.other.pk]
        params = dict(source_key=self.ck, process="CHECK", employee_ids=ids)
        for invalid in ([], [self.worker.pk] * 2, [self.worker.pk, 99999]):
            self.cmd("start", at(18), expected=400, **{**params, "employee_ids": invalid})
        self.cmd("start", at(18), expected=400, **params)
        self.assertEqual(WorkLog.objects.get(pk=original).status, "ACTIVE")
        self.assertEqual(DispatchRequest.objects.count(), 1)
        token = str(uuid.uuid4())
        first = self.cmd("start", at(18), overtime=True, request_id=token, **params)
        self.assertEqual(first, self.cmd("start", at(18, 1), overtime=True, request_id=token, **params))
        rows = [WorkLog.objects.get(pk=i) for i in first["log_ids"]]
        self.assertEqual([(r.employee_id, r.started_at, r.overtime) for r in rows],
                         [(ids[0], at(18), False), (ids[1], at(18), True)])
        self.assertEqual(WorkLog.objects.get(pk=original).ended_at, at(18))
        self.assertEqual(WorkLog.objects.count(), 3)
        self.record("void", first["log_id"], at(18, 1))
        self.assertEqual(WorkLog.objects.get(pk=original).status, "ACTIVE")
        self.assertEqual(WorkLog.objects.get(pk=rows[1].pk).status, "ACTIVE")

    def test_pack_correction_freezes_rate_and_clears_on_customer_change(self):
        log = self.start(self.ck)
        for invalid in ({"pack_count": 1}, {"output_pieces": 10}, {"pack_count": 0}, {"pack_count": 1.5}):
            self.record("finish", log, expected=400, **invalid)
        self.assertEqual(WorkLog.objects.get(pk=log).status, "ACTIVE")
        self.product.pieces_per_pack = 120
        self.product.save()
        self.record("finish", log, pack_count=3, expected_pieces_per_pack=25, expected=409)
        self.assertEqual(WorkLog.objects.get(pk=log).status, "ACTIVE")
        self.record("pause", log)
        self.record("finish", log, pack_count=3, expected_pieces_per_pack=120)
        self.product.pieces_per_pack = 300
        self.product.save()
        details = dict(employee_id=self.worker.pk, source_key=self.ck, process="CHECK",
                       started_at=at(8), ended_at=at(9))
        self.record("edit", log, at(10), notes="更正", **details)
        self.assertEqual(self.get_board()["logs"][0]["output_pieces"], 360)
        self.record("edit", log, at(10), pack_count=4, expected_pieces_per_pack=120, **details)
        row = self.get_board()["logs"][0]
        self.assertEqual((row["pack_count"], row["pieces_per_pack_snapshot"], row["output_pieces"]), (4, 120, 480))
        self.record("edit", log, at(11), **{**details, "source_key": self.ak})
        self.assertIsNone(WorkLog.objects.get(pk=log).output_pieces)
        audit = DispatchEvent.objects.filter(log_id=log, action="edit").latest("pk")
        self.assertEqual(audit.before["output_pieces"], 480)
        self.assertIsNone(audit.after["pack_count"])
        self.record("edit", log, at(11), pack_count=1, expected=400, **{**details, "source_key": self.ak})

    def test_b_optional_direct_or_packs_no_order_no_postings(self):
        self.product.pieces_per_pack = 40
        self.product.save()
        key = f"product:{self.product.pk}:B"
        log = self.start(key, temporary=True)
        for fields in ({"pack_count": 2, "output_pieces": 3}, {"pack_count": 100000000}, {"output_pieces": -1}):
            self.record("finish", log, expected=400, **fields)
        self.record("finish", log, output_pieces=75)
        self.assertEqual(self.get_board()["logs"][0]["output_pieces"], 75)
        details = dict(employee_id=self.worker.pk, source_key=key, process="CHECK", started_at=at(8), ended_at=at(9))
        self.record("edit", log, pack_count=2, **details)
        row = WorkLog.objects.get(pk=log)
        self.assertEqual((row.customer, row.order_id, row.pack_count, row.output_pieces), ("B", None, 2, 80))
        self.record("edit", log, pack_count=None, **details)
        self.assertIsNone(WorkLog.objects.get(pk=log).output_pieces)
        self.assertFalse(InventoryTransaction.objects.exists())
        b = self.order("TEST-B", "华橡")
        formal = self.start(f"order:{b.pk}", at(10))
        self.record("finish", formal, at(11))
        self.assertIsNone(WorkLog.objects.get(pk=formal).output_pieces)
        self.assertEqual(delivered_quantities_by_order([b.pk]).get(b.pk, 0), 0)

    def test_edit_recalculate_void_restore_audit_and_separate_sources(self):
        self.route(self.ak)
        log = self.start(self.ak, version=1)
        self.record("finish", log)
        self.record("edit", log, at(14), employee_id=self.other.pk, source_key=self.ck,
                    process="TRIM", started_at=at(10), ended_at=at(14), notes="合成更正")
        self.assertEqual(self.get_board()["logs"][0]["effective_seconds"], 10800)
        event = DispatchEvent.objects.get(action="edit")
        self.assertEqual((event.before["employee_id"], event.after["employee_id"]), (self.worker.pk, self.other.pk))
        self.assertEqual((event.before["order_id"], event.after["order_id"]), (self.a.pk, self.c.pk))
        self.record("void", log, at(15))
        self.assertEqual(self.get_board()["logs"], [])
        self.record("restore", log, at(16), expected=403)
        self.client.force_login(self.user)
        self.assertFalse(self.client.get(URL+"report/").json()["orders"])
        self.record("restore", log, at(16))
        self.assertEqual(self.client.get(URL+"report/").json()["orders"][0]["total_seconds"], 10800)
        self.assertTrue(self.client.get(URL+"audit/").json()["events"])

    def test_undo_wrong_switch_and_protect_corrected_intervals(self):
        self.route(self.ak)
        self.route(self.ck)
        first = self.start(self.ak, version=1)
        wrong = self.start(self.ck, at(9), version=1)
        self.record("void", wrong, at(9, 1))
        self.assertEqual(WorkLog.objects.get(pk=first).status, "ACTIVE")
        self.record("pause", first, at(10))
        second = self.start(self.ck, at(10), version=1)
        self.record("edit", second, at(11), employee_id=self.worker.pk, process="CHECK", source_key=self.ck,
                    started_at=at(9), ended_at=at(11), expected=409)
        self.assertEqual(WorkLog.objects.get(pk=second).started_at, at(10))

    def test_void_and_restore_exact_switch_rebalances_without_overlap(self):
        self.route(self.ak)
        self.route(self.ck)
        first = self.start(self.ak, version=1)
        second = self.start(self.ck, at(9), version=1)
        self.record("void", second, at(9, 10))
        self.client.force_login(self.user)
        self.record("restore", second, at(9, 20))
        self.assertEqual(WorkLog.objects.get(pk=first).effective_seconds, 3600)
        self.assertEqual(WorkLog.objects.get(pk=second).effective_seconds, 600)
        self.assertTrue(DispatchEvent.objects.filter(action="restore_switch", log_id=first).exists())

    def test_void_required_whole_reinstates_prompt_without_interrupting_another_worker(self):
        self.standard()
        whole = self.start(self.ak, process="WHOLE")
        self.record("finish", whole)
        self.route(self.ak, "MANUAL", version=1, when=at(9))
        follow = self.start(self.ak, at(10), version=2)
        self.assertEqual(self.record("void", whole, at(11))["stage"], "WHOLE")
        self.assertEqual(WorkLog.objects.get(pk=follow).status, "ACTIVE")
        self.start(self.ak, at(11), version=3, employee_id=self.other.pk, process="WHOLE")
        self.route(self.ak, "DONE", version=3, when=at(11), expected=400)

    def test_cancelled_source_clock_can_still_be_stopped_and_reassigned(self):
        self.route(self.ak)
        log = self.start(self.ak, version=1)
        self.a.status = "CANCELLED"
        self.a.save(update_fields=["status"])
        self.assertTrue(self.get_board()["logs"][0]["source"]["archived"])
        self.record("pause", log)
        self.assertFalse(self.get_board()["logs"][0]["pause_pending"])
        self.record("resume", log, at(10), expected=400)
        self.record("edit", log, at(11), employee_id=self.worker.pk, source_key=self.ck,
                    process="CHECK", started_at=at(8), ended_at=at(9))
        self.assertEqual(WorkLog.objects.get(pk=log).order_id, self.c.pk)

    def test_tablet_session_and_manager_conflict_read_only_precedence(self):
        self.tablet.groups.add(Group.objects.get_or_create(name=BUSINESS_MANAGER_GROUP_NAME)[0])
        payload = self.client.get("/api/auth/session/").json()["user"]
        self.assertTrue(payload["dispatch_only"])
        self.assertFalse(payload["can_manage_business"])
        for path in ("/api/analytics/", "/api/analytics/dashboard/", "/api/analytics/quality-employee-details/",
                     "/api/analytics/financial-entries/", "/api/production/performance/monthly/",
                     "/api/production/runs/", "/api/quality/summary/",
                     "/api/orders/orders/", "/api/inventory/locations/", URL+"audit/", URL+"report/",
                     "/api/schema/", "/admin/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        for path in ("/api/quality/shipments/", "/api/quality/rework-cases/", "/api/inventory/outbounds/",
                     "/api/orders/orders/", "/api/production/runs/", "/api/quality/shipment-batches/"):
            self.assertEqual(self.client.post(path, {}, format="json").status_code, 403, path)
        self.tablet.groups.add(Group.objects.get_or_create(name=READ_ONLY_GROUP_NAME)[0])
        self.route(self.ak, expected=403)
        self.assertFalse(DispatchEvent.objects.exists())
        self.assertNotIn("phone", self.get_board()["employees"][0])

    def test_real_login_long_lived_session_cannot_turn_into_general_session(self):
        self.client.logout()
        password = secrets.token_urlsafe(32)
        self.tablet.set_password(password)
        self.tablet.save()
        response = self.client.post("/api/auth/login/", {"username": self.tablet.username, "password": password})
        self.assertEqual(response.status_code, 200)
        self.assertGreater(self.client.session.get_expiry_age(), 80 * 86400)
        self.tablet.groups.clear()
        self.assertEqual(self.client.get("/api/orders/orders/").status_code, 403)
        self.assertFalse(self.client.get("/api/auth/session/").json()["authenticated"])

    def test_out_of_scope_and_forged_sources_cannot_create_dispatch(self):
        b = self.order("TEST-UNKNOWN", source="未确认")
        self.start(f"order:{b.pk}", process="REWORK", temporary=True, expected=400)
        self.assertFalse(WorkLog.objects.exists())
        self.assertNotIn(b.order_no, str(self.get_board()))
        self.client.force_login(get_user_model().objects.create_user("synthetic-general"))
        self.assertEqual(self.client.get(URL).status_code, 403)
