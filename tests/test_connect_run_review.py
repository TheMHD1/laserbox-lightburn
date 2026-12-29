"""Offline review with the real observer, journal and a virtual clock."""
from copy import deepcopy
import json
import unittest

from laserbox.connect.events import EventJournal
from laserbox.connect.observation import MAX_ROWS, MAX_TIME, Observation
from laserbox.connect.run_review import review_log


class RunReviewTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.log = Observation(lambda: self.t)
        self.journal = EventJournal(lambda: self.t, observation=self.log)
        self.log.change("begin")

    def status(self, t, state="P_IDLE", **readings):
        self.t = t
        self.log.status({"online": True, "state": state, **readings})

    def event(self, t, raw):
        self.t = t
        self.journal.record(bytes(10) + raw.encode())

    def export(self):
        if self.log.summary()["state"] == "running":
            self.log.change("finish")
        return self.log.change("export")

    def review(self):
        report = self.export()
        before = deepcopy(report)
        result = review_log(report)
        self.assertEqual(report, before)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        self.assertNotIn("success", str(result).lower())
        self.assertTrue(result["findings"])
        return result

    def test_anonymized_idle_lid_sequence(self):
        # The two observed frame times are from the capture. The surrounding
        # status sample times are synthetic, with no other event frames.
        self.status(38)
        self.event(38.697, "Wx01")
        self.event(42.521, "Wx02")
        self.status(42.6)
        result = self.review()
        self.assertEqual(result["state_intervals"], [
            {"state": "P_IDLE", "start_s": 38, "end_s": 42.6, "samples": 2}])
        self.assertEqual(result["lid_pairs"], [
            {"open_s": 38.697, "close_s": 42.521, "duration_s": 3.824}])
        self.assertEqual(result["warning_counts"], {"Wx01 Lid open": 1})
        self.assertEqual(result["unmatched_opens"], 0)
        self.assertEqual(result["unmatched_closes"], 0)
        self.assertEqual(result["discontinuities"], 0)
        self.assertFalse(any(result["seen"].values()))
        self.assertFalse(result["possible_interruption"])
        self.assertIn("3.824 s", " ".join(result["findings"]))

    def test_reported_sequence_retains_warnings_and_progress(self):
        self.log.heartbeat()
        self.status(0, "P_ONLINE_READY_WORK", water=19, cpu=35)
        self.event(.5, "P_WORKING")
        self.status(1, "P_WORKING", water=20, cpu=38, progress=20)
        self.event(2, "Wx05")
        self.status(2.5, "P_HUNG", progress=98)
        self.event(3, "Wx04")
        self.status(4, "P_WORKING", progress=0, water=22.25, cpu=30)
        self.event(4.1, "Qx04")
        self.event(4.2, "Wx11 PRIVATE-HOST")
        self.event(4.3, "Wx06")
        self.event(4.4, "P_FINISH")
        self.status(5)
        result = self.review()
        self.assertTrue(result["possible_interruption"])
        self.assertFalse(result["activity_unresolved"])
        self.assertEqual(result["warnings"], 3)
        self.assertIn("Water leak warning", result["warning_counts"])
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual({key for key, value in result["seen"].items() if value},
                         {"prep", "work", "pause", "resume", "reset", "ownership", "finish"})
        self.assertEqual(result["state_intervals"][1],
                         {"state": "P_WORKING", "start_s": .5, "end_s": 1, "samples": 2})
        self.assertEqual(result["progress"], {"samples": 3, "first_pct": 20, "last_pct": 0,
                                              "max_pct": 98, "drops": 1})
        self.assertEqual(result["temperature"]["water_c"],
                         {"samples": 3, "first": 19, "last": 22.25, "min": 19,
                          "max": 22.25, "delta": 3.25, "trend": "rising"})
        self.assertEqual(result["temperature"]["cpu_c"]["trend"], "falling")
        self.assertEqual(result["temperature"]["cpu_c"]["max"], 38)

    def test_disconnect_and_sampling_loss_split_same_state_and_lid(self):
        self.status(0, "P_WORKING")
        self.log.heartbeat()
        self.event(1, "Wx01")
        self.t = 7
        self.log.heartbeat()
        self.journal.disconnect("PRIVATE")
        self.log.status({"online": False})
        self.event(8, "Wx02")
        self.status(9, "P_WORKING")
        self.event(9.5, "Wx09 0")
        result = self.review()
        self.assertEqual(len(result["state_intervals"]), 2)
        self.assertEqual(result["state_intervals"][0]["end_s"], 0)
        self.assertEqual(result["status_samples"], 3)
        self.assertEqual(result["gap_counts"], {"disconnected": 1, "heartbeat_gap": 1,
                                               "offline": 1, "sampling_gap": 1})
        self.assertEqual(result["discontinuities"], 4)
        self.assertEqual(result["lid_pairs"], [])
        self.assertEqual((result["unmatched_opens"], result["unmatched_closes"]), (1, 1))
        self.assertEqual(result["confidence"], "limited")
        self.assertTrue(result["seen"]["finish"])
        self.assertTrue(result["possible_interruption"])

    def test_focus_faults_unknown_end_and_unmatched_lids(self):
        for t, code in enumerate(("Wx02", "Wx01", "Wx01", "Wx02", "Wx01",
                                  "Wx10 0", "Wx10 2", "Wx09 1", "P_ERROR", "P_FINISH")):
            self.event(t, code)
        result = self.review()
        self.assertEqual(result["lid_pairs"], [{"open_s": 2, "close_s": 3, "duration_s": 1}])
        self.assertEqual((result["unmatched_opens"], result["unmatched_closes"]), (2, 1))
        self.assertTrue(result["seen"]["focus"])
        self.assertTrue(result["seen"]["error"])
        self.assertTrue(result["seen"]["abnormal_end"])
        self.assertTrue(result["possible_interruption"])
        self.assertFalse(result["seen"]["work"])

    def test_pause_at_log_end_is_unresolved_and_never_terminal(self):
        self.status(0, "P_AUTOWORKING", progress=100)
        self.status(1, "P_HUNG")
        result = self.review()
        self.assertTrue(result["activity_unresolved"])
        self.assertFalse(result["seen"]["finish"])
        self.assertFalse(result["possible_interruption"])

    def test_pause_between_status_samples_breaks_work_interval(self):
        self.status(0, "P_WORKING")
        self.event(.1, "Wx05")
        self.event(.2, "Wx04")
        self.status(1, "P_WORKING")
        result = self.review()
        self.assertEqual([span["samples"] for span in result["state_intervals"]], [1, 1])
        self.assertTrue(result["seen"]["pause"])
        self.assertTrue(result["seen"]["resume"])

    def test_real_labels_for_reset_and_ownership_never_clear(self):
        for t, code in enumerate(("P_OFFLINE_BEGIN", "Wx06 detail", "P_RESET",
                                  "Wx11 PRIVATE", "P_IDLE", "P_FINISH")):
            self.event(t, code)
        result = self.review()
        self.assertEqual(result["warning_counts"],
                         {"Wx06 reset": 1, "P_RESET": 1, "Wx11 ownership change": 1})
        self.assertTrue(result["possible_interruption"])
        self.assertNotIn("PRIVATE", str(result))

    def test_idle_without_terminal_label_can_hide_interruption(self):
        self.event(0, "Wx03")
        self.status(1)
        self.event(2, "P_FINISH")
        self.assertTrue(self.review()["possible_interruption"])

    def test_state_coverage_never_verifies_an_outcome(self):
        self.log.heartbeat()
        self.status(0, "P_WORKING", progress=98, cpu=21, water=23)
        self.status(1, "P_FINISH", cpu=21)
        result = self.review()
        self.assertEqual(result["confidence"], "observed")
        self.assertEqual(result["temperature"]["cpu_c"]["trend"], "flat")
        self.assertEqual(result["temperature"]["water_c"]["trend"], "unknown")
        self.assertIsNone(result["temperature"]["water_c"]["delta"])
        self.assertFalse(result["possible_interruption"])

    def test_heartbeat_and_marker_only(self):
        self.log.heartbeat()
        self.log.change("mark")
        result = self.review()
        self.assertEqual(result["confidence"], "insufficient")
        self.assertEqual(result["state_intervals"], [])
        self.assertIsNone(result["progress"]["max_pct"])
        self.assertIsNone(result["temperature"]["water_c"]["last"])

    def test_rejects_malformed_time_order_bounds_or_source(self):
        self.status(1)
        self.status(2)
        report = self.export()
        for key, value in (("t", True), ("t", .5), ("t", float("nan")), ("t", 2.1),
                           ("source", "PRIVATE"), ("code", []), ("warning", "PRIVATE")):
            with self.subTest(key=key, value=value):
                bad = deepcopy(report)
                bad["events"][-1][key] = value
                with self.assertRaises(ValueError) as error:
                    review_log(bad)
                self.assertNotIn("PRIVATE", str(error.exception))
        for bad in (None, {}, {**report, "schema": True}, {**report, "events": [None] * (MAX_ROWS + 1)},
                    {**report, "summary": {**report["summary"], "state": "running"}}):
            with self.assertRaises(ValueError):
                review_log(bad)

    def test_never_forwards_free_text_or_trusts_flags(self):
        self.status(0, "P_IDLE", progress=-1)
        self.status(1, "PRIVATE", water=float("inf"), cpu=True, progress=101)
        self.log.event("Wx11 PRIVATE", True)
        report = self.export()
        report.update(owner="PRIVATE")
        report["events"][0].update(cpu_c="PRIVATE", water_c=float("nan"))
        result = review_log(report)
        self.assertNotIn("PRIVATE", json.dumps(result, allow_nan=False))
        self.assertEqual(result["warning_counts"], {"other": 1})
        self.assertEqual(result["unclassified"], 2)
        self.assertEqual(result["progress"]["samples"], 0)

    def test_automatic_limits_and_rounded_summary_time(self):
        self.status(MAX_TIME - .01)
        self.t = MAX_TIME
        self.assertEqual(self.review()["confidence"], "limited")
        self.log.change("clear")
        self.log.change("begin")
        for n in range(MAX_ROWS):
            self.event(MAX_TIME + n / 1000, "P_IDLE")
        result = self.review()
        self.assertEqual(result["state_intervals"][0]["samples"], MAX_ROWS)
        self.assertEqual(result["confidence"], "limited")

    def test_no_temperature_delta_or_progress_drop_across_disconnect(self):
        self.status(0, "P_WORKING", water=19, cpu=21, progress=90)
        self.event(.1, "P_WORKING")
        self.journal.disconnect("PRIVATE")
        self.status(1, "P_WORKING", water=25, cpu=18, progress=20)
        self.status(2, "P_WORKING", water=26, cpu=15, progress=15)
        self.event(3, "P_FINISH")
        result = self.review()
        self.assertEqual(result["progress"]["drops"], 1)
        self.assertEqual(result["progress"]["max_pct"], 90)
        self.assertEqual(result["temperature"]["water_c"]["max"], 26)
        for channel in result["temperature"].values():
            self.assertIsNone(channel["delta"])
            self.assertEqual(channel["trend"], "unknown")
        self.assertTrue(result["activity_coverage_lost"])
        self.assertTrue(result["possible_interruption"])
        self.assertNotIn("went from", str(result["findings"]))

    def test_progress_drops_require_comparable_samples(self):
        self.log.heartbeat()
        self.status(0, "P_WORKING", progress=90)
        self.status(.5, "P_WORKING")
        self.status(1, "P_WORKING", progress=80)
        self.event(1.5, "Wx11 PRIVATE")
        self.status(2, "P_WORKING", progress=70)
        self.event(2.5, "P_FINISH")
        self.status(3, "P_WORKING", progress=60)
        self.status(4, "P_WORKING", progress=101)
        self.status(5, "P_HUNG", progress=50)
        self.status(6, "P_IDLE", progress=40)
        result = self.review()
        self.assertEqual(result["invalid_readings"], 2)
        self.assertEqual(result["progress"]["drops"], 0)
        self.assertEqual(result["progress"]["last_pct"], 50)
        self.assertEqual(result["confidence"], "limited")
        self.assertTrue(result["activity_coverage_lost"])

    def test_silent_stream_without_heartbeat_breaks_pair(self):
        self.event(0, "Wx01")
        self.status(1)
        self.status(4)
        self.event(5, "Wx02")
        result = self.review()
        self.assertEqual(result["stream_silences"], 1)
        self.assertEqual(result["discontinuities"], 0)
        self.assertFalse(result["lid_pairs"])
        self.assertEqual((result["unmatched_opens"], result["unmatched_closes"]), (1, 1))

    def test_opposing_warning_flags_do_not_remove_warning_or_resolve_lid(self):
        self.log.heartbeat()
        self.status(0)
        self.event(.5, "Wx01")
        self.event(1, "Wx02")
        self.event(1.5, "Wx06")
        self.status(2)
        report = self.export()
        report["events"][1]["warning"] = False
        report["events"][2]["warning"] = True
        del report["events"][3]["warning"]
        result = review_log(report)
        self.assertEqual(result["warning_mismatches"], 3)
        self.assertEqual(result["warning_counts"], {"Wx01 Lid open": 1, "other": 1, "Wx06 Reset": 1})
        self.assertFalse(result["lid_pairs"])
        self.assertEqual(result["unmatched_opens"], 1)
        self.assertTrue(result["summary_mismatch"])
        self.assertTrue(result["seen"]["reset"])
        self.assertEqual(result["confidence"], "limited")

    def test_mismatched_sources_and_cutoff_reason_are_rejected(self):
        self.status(0)
        self.event(1, "Wx01")
        report = self.export()
        for fields in ({"source": "status", "code": "Wx01 Lid open"},
                       {"source": "websocket", "code": "offline"},
                       {"source": "websocket", "code": "P_IDLE", "water_c": 17},
                       {"source": "status", "code": "P_IDLE", "warning": False},
                       {"source": "user", "code": "marker", "warning": True},
                       {"source": "websocket", "code": "marker"},
                       {"source": "status", "code": "heartbeat_gap"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                review_log({**report, "events": [{"t": 0, **fields}, report["events"][1]]})
        for reason in ("time_limit", "row_limit"):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                review_log({**report, "summary": {**report["summary"], "state": reason}})

    def test_marker_at_end_and_summary_disagreement_reduce_coverage(self):
        self.log.heartbeat()
        self.status(0)
        self.status(1)
        self.t = 9
        self.log.change("mark")
        report = self.export()
        self.assertEqual(review_log(report)["confidence"], "limited")
        report["summary"].update(seconds=1, warnings=5)
        report["events"].pop()
        report["summary"]["rows"] -= 1
        review = review_log(report)
        self.assertTrue(review["summary_mismatch"])
        self.assertEqual(review["warnings"], 0)
        self.assertEqual(review["confidence"], "limited")

    def test_sampling_gap_as_final_row_at_recording_limit(self):
        self.status(0, "P_WORKING", progress=40)
        for _ in range(MAX_ROWS - 2):
            self.log.change("mark")
        self.status(8, "P_FINISH")
        result = self.review()
        self.assertTrue(result["truncated"])
        self.assertEqual(result["recording_end"], "row_limit")
        self.assertEqual(result["status_samples"], 1)
        self.assertFalse(result["summary_mismatch"])
        self.assertTrue(result["activity_unresolved"])
        self.assertFalse(result["seen"]["finish"])
        self.assertIn("row limit", " ".join(result["findings"]))

    def test_unreported_sampling_gap_rejected(self):
        self.status(0)
        self.status(7)
        report = self.export()
        del report["events"][1]
        report["summary"]["rows"] -= 1
        with self.assertRaises(ValueError):
            review_log(report)

    def test_same_time_samples_and_unknown_state_do_not_create_trends(self):
        self.status(0, "P_WORKING", water=20, progress=70, cpu=40)
        self.status(0, "P_WORKING", water=25, progress=20)
        self.status(1, "PRIVATE", cpu=42)
        result = self.review()
        self.assertEqual(result["temperature"]["water_c"]["trend"], "unknown")
        self.assertEqual(result["temperature"]["cpu_c"]["trend"], "unknown")
        self.assertEqual(result["progress"]["drops"], 0)
        self.assertEqual(result["unclassified"], 1)
        self.assertNotIn("PRIVATE", str(result))

    def test_all_journal_labels_and_peripheral_polarities_round_trip(self):
        from laserbox.connect.events import EVENT_NAMES, PERIPHERALS
        from laserbox.status_ws import STATE_MAP

        payloads = [*STATE_MAP, *EVENT_NAMES, "Wx06 detail", "Wx11 PRIVATE", "Wx13 detail",
                    "Qx04", "Qx16", "Qx17", "cpu temperature warning", "can not find usbcamera !!!"]
        for key, (_, bad, good) in PERIPHERALS.items():
            payloads.extend((key + " " + value).strip() for value in sorted(bad | good))
        for index, payload in enumerate(payloads):
            self.event(index / 10, payload)
        result = self.review()
        self.assertEqual(result["warnings"], self.log.summary()["warnings"])
        self.assertEqual(result["warning_mismatches"], 0)
        self.assertEqual(result["unclassified"], 0)
        self.assertFalse(result["summary_mismatch"])
        self.assertNotIn("PRIVATE", str(result))
