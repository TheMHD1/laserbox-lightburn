"""Local preview regressions using a timed loopback receiver and a virtual clock."""
from contextlib import contextmanager
import socket
import threading
import unittest

from laserbox.connect.artwork import artwork_svg
from laserbox.connect.controls import play_action
from laserbox.connect.playback import Playback
from laserbox.connect.receiver import PreviewStore, Receiver


PROGRAM = b"G21G90\nG0X10Y10\nM4G1X15S100F600\nM5M2\n"


class IdleDevice:
    def status(self):
        return {"grbl": "Idle"}


class InterruptTests(unittest.TestCase):
    @contextmanager
    def sender(self, *, read_terminal=False):
        self.now = 0.0
        store = PreviewStore()
        store.player = Playback(lambda: self.now)
        with Receiver(store, IdleDevice(), port=0, timed=True) as receiver:
            thread = threading.Thread(target=receiver.serve_forever, args=(.01,), daemon=True)
            thread.start()
            try:
                with socket.create_connection(receiver.server_address, timeout=3) as sock, \
                        sock.makefile("rb") as replies:
                    def exchange(data):
                        # A status reply synchronizes with all preceding input, even
                        # when the timed receiver is withholding the terminal ACK.
                        sock.sendall(data + b"?")
                        lines = []
                        while True:
                            line = replies.readline()
                            self.assertTrue(line, "Receiver disconnected before the status reply")
                            if line.startswith(b"<"):
                                return b"".join(lines), line.strip()
                            lines.append(line)

                    self.assertEqual(exchange(b"")[1], b"<Idle>")
                    yield (store, exchange, replies) if read_terminal else (store, exchange)
            finally:
                receiver.shutdown()
                thread.join()
                self.assertTrue(receiver.owner.acquire(timeout=2), "Session did not close")
                receiver.owner.release()

    def test_dashboard_interrupt_discards_held_capture_before_resume(self):
        for action in ("cancel", "reset", "clear"):
            for ended in (False, True):
                with self.subTest(action=action, ended=ended), self.sender() as (store, exchange):
                    body = b"G21G90\n!G0X100\n" + (b"M2\n" if ended else b"")
                    self.assertEqual(exchange(body)[1], b"<Hold:0>")
                    self.assertTrue(store.snapshot()["capture_held"])
                    self.assertIsNone(store.result())
                    if action == "clear":
                        store.clear()
                    else:
                        play_action(store, {"action": action})
                    output, status = exchange(b"~")
                    self.assertEqual(status, b"<Idle>")
                    self.assertNotIn(b"Playing local preview", output)
                    if ended:
                        self.assertIn(b"cancelled", output)
                        self.assertIn(b"Grbl", output)
                        self.assertNotIn(b"ok\r\n", output)
                    if not ended:
                        # An end marker already in flight must not publish the old path.
                        self.assertEqual(exchange(b"M2\n")[1], b"<Idle>")
                    self.assertFalse(store.snapshot()["capture_held"])
                    self.assertEqual(store.snapshot()["received"], 0)
                    self.assertIsNone(store.snapshot()["timed_revision"])
                    self.assertIsNone(store.result())
                    self.assertEqual(store.snapshot()["history"], [])

    def test_held_terminal_cancellation_wakes_a_silent_sender(self):
        with self.sender(read_terminal=True) as (store, exchange, replies):
            output, status = exchange(b"G21G90\n!G0X100\nM2\n;footer\nM2\n")
            self.assertEqual(status, b"<Hold:0>")
            self.assertEqual(output, b"ok\r\n" * 2)
            play_action(store, {"action": "cancel"})
            self.assertIn(b"cancelled", replies.readline())
            self.assertIn(b"Grbl", replies.readline())
            self.assertIn(b"preview", replies.readline())
            self.assertEqual(exchange(b"~"), (b"", b"<Idle>"))
            self.assertIsNone(store.result())

    def test_repeated_reset_does_not_turn_inflight_tail_into_another_preview(self):
        with self.sender() as (store, exchange):
            output, status = exchange(b"G21G90\nG0X50\n\x18\x18G0X20\nM2\n")
            self.assertIn(b"error:9", output)
            self.assertEqual(status, b"<Idle>")
            self.assertIsNone(store.result())
            self.assertTrue(exchange(PROGRAM)[1].startswith(b"<Run|"))
            self.assertEqual(store.snapshot()["timed_revision"], 1)

    def test_bad_input_during_timed_playback_invalidates_and_cancels(self):
        for tail in (b"\x00\n", b"X" * 16385 + b"\n", b"\x84"):
            with self.subTest(size=len(tail)), self.sender() as (store, exchange):
                exchange(PROGRAM)
                output, status = exchange(tail)
                self.assertIn(b"error:", output)
                self.assertEqual(status, b"<Idle>")
                self.assertIsNone(store.snapshot()["timed_revision"])
                self.assertEqual(store.snapshot()["last_stream"]["outcome"], "rejected")
                self.assertIsNone(store.result(1))
                self.assertEqual(store.player.snapshot()["state"], "cancelled")
                self.assertEqual(exchange(b"~")[1], b"<Idle>")

    def test_paused_replay_survives_a_second_program_and_sender_disconnect(self):
        with self.sender() as (store, exchange):
            item = store.preview(PROGRAM, "G-code file")
            play_action(store, {"action": "play", "revision": item["revision"]})
            held = play_action(store, {"action": "pause"})
            output, status = exchange(PROGRAM + b"~\x91")
            self.assertIn(b"error:8", output)
            self.assertNotIn(b"ok\r\n", output)
            self.assertTrue(status.startswith(b"<Hold:0|"))
            self.assertIsNone(store.snapshot()["last_stream"])
            self.assertEqual(store.player.snapshot(), held)
        self.assertEqual(store.player.snapshot(), held)
        self.assertEqual(play_action(store, {"action": "resume"})["state"], "running")

    def test_disconnect_leaves_dashboard_replay_of_same_revision_alone(self):
        with self.sender(read_terminal=True) as (store, exchange, replies):
            exchange(PROGRAM)
            self.now = 20
            self.assertIn(b"playback ended", replies.readline())
            self.assertEqual(replies.readline(), b"ok\r\n")
            play_action(store, {"action": "play", "revision": 1})
        self.assertEqual(store.player.snapshot()["state"], "running")
        self.assertEqual(store.snapshot()["last_stream"]["outcome"], "played")

    def test_sender_jog_cancel_and_disconnect_do_not_cancel_dashboard_jog(self):
        with self.sender() as (store, exchange):
            self.assertTrue(exchange(b"$J=G91X5F600\n")[1].startswith(b"<Jog|"))
            self.now = 2
            self.assertEqual(store.player.snapshot()["state"], "finished")
            dashboard = play_action(store, {"action": "jog", "x": 15, "y": 0, "feed_mm_min": 300})
            self.assertTrue(exchange(b"\x85")[1].startswith(b"<Jog|"))
        self.assertEqual(store.player.snapshot(), dashboard)
        self.assertEqual(play_action(store, {"action": "cancel"})["state"], "cancelled")

    def test_eviction_does_not_lose_a_timed_receipt_or_undo_clear(self):
        for clear in (False, True):
            with self.subTest(clear=clear), self.sender(read_terminal=True) as (store, exchange, replies):
                self.assertTrue(exchange(PROGRAM + b"!")[1].startswith(b"<Hold:0|"))
                for _ in range(8):
                    store.preview(PROGRAM, "G-code file")
                self.assertIsNone(store.result(1))
                if clear:
                    store.clear()
                    self.assertIsNone(store.snapshot()["timed_revision"])
                    self.assertIn(b"cancelled", replies.readline())
                    self.assertIsNone(store.snapshot()["last_stream"])
                    self.assertEqual(store.snapshot()["history"], [])
                else:
                    self.assertTrue(exchange(b"~")[1].startswith(b"<Run|"))
                    self.now = 20
                    self.assertIn(b"playback ended", replies.readline())
                    self.assertEqual(replies.readline(), b"ok\r\n")
                    self.assertEqual(store.snapshot()["last_stream"]["outcome"], "played")
                    self.assertIsNone(store.snapshot()["timed_revision"])

    def test_held_jog_releases_footer_once_without_affecting_next_program(self):
        with self.sender(read_terminal=True) as (store, exchange, replies):
            exchange(b"G21G91\n!G1X5F600\nM2\n;footer\nM2\n")
            output, status = exchange(b"~")
            self.assertTrue(status.startswith(b"<Jog|"))
            self.assertEqual(output.count(b"ok\r\n"), 3)
            self.now = 5
            exchange(PROGRAM)
            self.now = 20
            self.assertIn(b"playback ended", replies.readline())
            self.assertEqual(replies.readline(), b"ok\r\n")
            self.assertEqual(exchange(b""), (b"", b"<Idle>"))

    def test_rejected_tail_invalidates_timed_preview_and_file_comparison(self):
        with self.sender() as (store, exchange):
            self.assertTrue(exchange(PROGRAM)[1].startswith(b"<Run|"))
            revision = store.snapshot()["timed_revision"]
            self.assertIsNotNone(revision)
            output, status = exchange(b"G0X20\n")
            self.assertIn(b"error:", output)
            self.assertEqual(status, b"<Idle>")
            self.assertIsNone(store.snapshot()["timed_revision"])
            with self.subTest(check="retained previews"):
                for result in (store.result(), store.result(revision)):
                    if result is not None:
                        self.assertTrue(result["errors"])
                        self.assertIsNone(result["handoff"])
                        with self.assertRaises(ValueError):
                            artwork_svg(result)
            with self.subTest(check="subsequent comparison"):
                saved = store.preview(PROGRAM, "G-code file")
                self.assertFalse(saved["errors"])
                comparison = saved.get("comparison") or {}
                self.assertFalse(comparison.get("same_movements"))
                self.assertFalse(comparison.get("same_modal_program"))

    def test_numbered_and_reordered_relative_jogs_use_virtual_cursor(self):
        for header in (b"N10G91G21", b"G94G91G21"):
            with self.subTest(header=header), self.sender() as (store, exchange):
                store.player.jog(50, 10, 600)
                self.now = 10
                self.assertEqual(store.player.snapshot()["state"], "finished")
                output, status = exchange(header + b"\nG1X5F600\nM2\n")
                self.assertNotIn(b"error:", output)
                self.assertTrue(status.startswith(b"<Jog|"))
                self.assertEqual(store.result()["segments"], [[50, 10, 55, 10, 0]])
                self.now += 1
                player = store.player.snapshot()
                self.assertEqual((player["state"], player["x"], player["y"]), ("finished", 55, 10))

    def test_parenthesized_comment_after_end_completes_capture(self):
        with self.sender() as (store, exchange):
            output, status = exchange(PROGRAM.replace(b"M5M2", b"M5M2 (end)"))
            self.assertNotIn(b"error:", output)
            self.assertTrue(status.startswith(b"<Run|"))
            self.assertTrue(store.result()["program_end"])
            self.assertFalse(store.result()["errors"])
            self.assertEqual(store.snapshot()["received"], 0)
            self.now = 10
            self.assertEqual(exchange(b"")[1], b"<Idle>")
            self.assertEqual(store.player.snapshot()["state"], "finished")


class ArtworkEligibilityTests(unittest.TestCase):
    def test_manual_svg_requires_explicit_program_end(self):
        preview = PreviewStore().preview(PROGRAM.replace(b"M5M2", b"M5"), "G-code file")
        self.assertFalse(preview["program_end"])
        with self.assertRaises(ValueError):
            artwork_svg(preview)
