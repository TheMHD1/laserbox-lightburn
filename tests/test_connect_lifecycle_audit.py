"""Exercise the offline lifecycle audit through the actual schema 1 recorder."""
from copy import deepcopy
import json
import unittest

from laserbox.connect.events import EventJournal
from laserbox.connect.lifecycle_audit import audit_lifecycle
from laserbox.connect.observation import MAX_TIME, Observation


class LifecycleAuditTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.log = Observation(lambda: self.now)
        self.ws = EventJournal(lambda: self.now, observation=self.log)
        self.log.change("begin")

    def event(self, t, label):
        self.now = t
        self.ws.record(bytes(10) + label.encode())

    def status(self, t, label, progress=None):
        self.now = t
        self.log.status({"online": True, "state": label, "progress": progress})

    def export(self):
        if self.log.summary()["state"] == "running":
            self.log.change("finish")
        return self.log.change("export")

    def audit(self, report=None):
        if report is None:
            report = self.export()
        original = deepcopy(report)
        result = audit_lifecycle(report)
        self.assertEqual(report, original)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        self.assertEqual(result["outcome"], "review")
        self.assertTrue(result["findings"])
        return result

    def test_status_and_event_order_and_pause_to_explicit_resume(self):
        self.status(0, "P_ONLINE_READY_WORK")
        self.log.change("mark")
        self.event(.5, "P_WORKING")
        self.event(1, "Wx05")
        self.status(1.3, "P_HUNG", 98)
        self.event(2.123, "Wx04")
        self.status(2.3, "P_WORKING", 100)
        self.event(3, "P_FINISH")
        result = self.audit()
        self.assertEqual([e["row"] for e in result["transitions"]], [1, 3, 4, 5, 6, 7, 8])
        self.assertEqual([e["previous"] for e in result["transitions"]],
                         [None, "prep", "work", "pause", "pause", "resume", "work"])
        self.assertEqual(result["windows"], [
            {"kind": "pause", "start_row": 4, "start_s": 1, "end_row": 6, "end_s": 2.123,
             "span_s": 1.123, "until": "resume"}])
        self.assertEqual(result["progress"]["max_pct"], 100)
        self.assertIn("100%", " ".join(result["findings"]))

    def test_fault_reset_and_abnormal_end_survive_idle_until_finish(self):
        self.status(0, "P_WORKING", 98)
        self.event(.1, "P_ERROR")
        self.event(.2, "Wx06 detail")
        self.event(.3, "Wx09 1")
        self.status(.4, "P_IDLE")
        self.event(.5, "Wx09 0")
        self.status(.5, "P_FINISH")
        result = self.audit()
        flags = result["transitions"][-1]["flags"]
        for flag in ("finish_after_error", "finish_after_reset", "finish_after_abnormal_end",
                     "repeated_finish"):
            self.assertIn(flag, flags)
        self.assertEqual(result["windows"][0]["until"], "idle")
        self.assertIn("adverse", " ".join(result["findings"]))

    def test_warning_clear_and_restart_do_not_erase_adverse_reports(self):
        self.status(0, "P_WORKING", 45)
        self.event(.1, "Wx01")
        self.event(.2, "Wx02")
        self.event(.3, "P_RESET")
        self.event(.4, "P_WORKING")
        self.event(.5, "P_FINISH")
        result = self.audit()
        self.assertEqual(result["flag_counts"]["activity_after_interruption"], 1)
        self.assertIn("finish_after_warning", result["transitions"][-1]["flags"])
        self.assertIn("finish_after_reset", result["transitions"][-1]["flags"])

    def test_ownership_ends_pause_and_progress_comparison(self):
        self.status(0, "P_WORKING", 98)
        self.event(.2, "Wx05")
        self.event(.3, "Wx11 PRIVATE-HOST")
        self.event(.4, "Wx04")
        self.status(.5, "P_WORKING", 2)
        self.event(.6, "Wx05")
        self.event(.7, "P_WORKING")
        self.event(.8, "Wx05")
        self.event(.9, "P_FINISH")
        result = self.audit()
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual([w["until"] for w in result["windows"]], ["ownership", "work", "finish"])
        self.assertIsNone(result["transitions"][3]["previous"])
        self.assertNotEqual(result["transitions"][1]["segment"], result["transitions"][3]["segment"])
        for flag in ("activity_interrupted", "resume_without_pause", "work_without_resume",
                     "finish_during_pause"):
            self.assertEqual(result["flag_counts"][flag], 1)
        self.assertNotIn("progress_drop", result["flag_counts"])

    def test_gap_prevents_late_finish_from_matching_early_work_or_fault(self):
        self.status(0, "P_WORKING", 50)
        self.event(.1, "P_ERROR")
        self.ws.disconnect("PRIVATE")
        self.status(7, "P_FINISH")
        result = self.audit()
        self.assertEqual(result["flag_counts"]["boundary"], 2)
        self.assertEqual(result["windows"][0]["until"], "gap")
        self.assertIn("finish_without_work", result["transitions"][-1]["flags"])
        self.assertNotIn("finish_after_error", result["flag_counts"])

    def test_inferred_silence_before_resume_breaks_pair(self):
        self.event(0, "Wx05")
        self.event(5, "Wx04")
        result = self.audit()
        self.assertEqual(result["windows"][0]["until"], "stream_silence")
        self.assertEqual(result["flag_counts"]["resume_without_pause"], 1)

    def test_progress_drops_at_distinct_times_and_no_fake_end_at_cutoff(self):
        self.status(0, "P_WORKING", 100)
        self.status(0, "P_WORKING", 98)
        self.status(.1, "P_WORKING", 0)
        self.status(.2, "P_HUNG", 0)
        self.now = MAX_TIME
        result = self.audit()
        self.assertEqual(result["flag_counts"]["progress_drop"], 1)
        self.assertEqual(result["transitions"][2]["progress_pct"], 0)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["flag_counts"]["open_window"], 1)
        self.assertIsNone(result["windows"][0]["end_row"])
        self.assertIsNone(result["windows"][0]["span_s"])

    def test_preparation_and_offline_start_split_activity(self):
        self.status(0, "P_WORKING", 60)
        self.event(.2, "Wx05")
        self.status(1, "P_ONLINE_READY_WORK")
        self.event(1.2, "Wx03")
        self.status(2, "P_IDLE")
        result = self.audit()
        self.assertEqual(result["windows"][0]["until"], "replacement")
        self.assertEqual(result["flag_counts"]["activity_interrupted"], 2)
        self.assertEqual(result["flag_counts"]["inactive_without_end"], 1)

    def test_unknown_rows_and_conflicting_flags_cannot_inject_labels_or_proof(self):
        self.event(0, "Wx05")
        self.log.event("PRIVATE", True)
        self.event(1, "Wx04")
        self.event(2, "Wx06")
        self.event(3, "P_FINISH")
        report = self.export()
        report.update(owner="PRIVATE")
        report["events"][2]["warning"] = True
        report["events"][3]["warning"] = False
        result = self.audit(report)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["windows"][0]["until"], "unknown")
        self.assertEqual(result["flag_counts"]["warning_conflict"], 2)
        self.assertIn("finish_after_reset", result["transitions"][-1]["flags"])

    def test_empty_heartbeat_and_marker_only_never_infer_a_transition(self):
        self.log.heartbeat()
        self.log.change("mark")
        result = self.audit()
        self.assertEqual(result["transitions"], [])
        self.assertEqual(result["windows"], [])

    def test_invalid_order_and_open_exports_rejected_by_shared_schema(self):
        self.status(0, "P_WORKING")
        self.status(1, "P_FINISH")
        report = self.export()
        with self.assertRaises(ValueError):
            audit_lifecycle({**report, "events": report["events"][::-1]})
        report["summary"]["state"] = "running"
        with self.assertRaises(ValueError):
            audit_lifecycle(report)

    def test_missing_resume_flag_cannot_close_pause_as_a_resume(self):
        self.event(0, "Wx05")
        self.event(1, "Wx04")
        report = self.export()
        del report["events"][1]["warning"]
        result = self.audit(report)
        self.assertEqual(result["flag_counts"]["warning_conflict"], 1)
        self.assertEqual(result["windows"][0]["until"], "unknown")

    def test_repeated_offline_reports_and_late_activity(self):
        self.event(0, "Wx03")
        self.status(1, "P_OFFLINE_BEGIN")
        self.status(2, "P_OFFLINE_BEGIN")
        self.status(3, "P_FINISH")
        self.status(4, "P_WORKING", 3)
        result = self.audit()
        self.assertNotIn("activity_interrupted", result["flag_counts"])
        self.assertEqual(result["flag_counts"]["activity_after_finish"], 1)

    def test_heartbeat_gap_and_health_warning_split_percentage_comparison(self):
        self.log.heartbeat()
        self.status(0, "P_WORKING", 100)
        self.event(1, "Qx04")
        self.status(2, "P_WORKING", 70)
        self.event(3, "Wx05")
        self.now = 4.55
        self.log.heartbeat()
        self.status(5, "P_WORKING", 5)
        result = self.audit()
        gap = result["transitions"][-2]
        self.assertEqual((gap["code"], gap["gap_s"]), ("heartbeat_gap", 4.55))
        self.assertEqual(result["windows"][-1]["until"], "gap")
        self.assertEqual(result["progress"]["drops"], 0)
        self.assertNotIn("progress_drop", result["flag_counts"])

    def test_unknown_telemetry_and_missing_percentage_break_comparisons(self):
        self.status(0, "P_WORKING", 100)
        self.status(1, "P_HUNG", None)
        self.status(2, "P_WORKING", 20)
        self.status(3, "P_IDLE", 90)
        self.status(4, "P_NONE")
        self.status(5, "P_FINISH")
        report = self.export()
        report["events"][1]["progress_pct"] = "PRIVATE"
        result = self.audit(report)
        self.assertEqual(result["progress"]["samples"], 2)
        self.assertNotIn("PRIVATE", str(result))
        self.assertIsNone(result["transitions"][3]["progress_pct"])
        self.assertIn("finish_without_work", result["transitions"][-1]["flags"])
        self.assertEqual(result["progress"]["drops"], 0)
