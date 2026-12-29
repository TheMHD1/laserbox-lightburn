"""Local GRBL preview transport. No method in this module sends printer data."""
from __future__ import annotations

from collections import deque
import hashlib
import re
import select
import socket
import socketserver
import threading
import time

from ..preview import _COMMENT, _block, analyze_preview, MAX_BYTES, MAX_LINES
from .device import OwnPort
from .controls import adjust, jog, OVERRIDES, status_report
from .ordered import compare_previews
from .playback import Playback
from .scanlines import review_scanlines
from .path_review import review_segments

GREETING = b"Grbl 1.1h ['$' for help]\r\n[MSG:Laserbox local preview - type $LB for USB status]\r\n"
OK = b"ok\r\n"
def program_end(line):
    """Use the same comment, numbering and modal rules as a file preview."""
    if b"M" not in line.upper():
        return False
    try:
        clean = _COMMENT.sub(" ", line.decode("ascii")).strip(" \t")
        modes, words = _block(clean)
    except ValueError:
        return False
    return "end" in modes


def fresh_header(line):
    """A reset during transfer must not turn an in-flight tail into a new job."""
    try:
        modes, words = _block(_COMMENT.sub(" ",line.decode("ascii")).strip(" \t"))
    except ValueError:
        return False
    return not words and "units" in modes and "distance" in modes and not modes.keys() & {"motion","laser","end"}


# GRBL-v1.1 sender defaults: restore 100% feed, rapid or spindle override.
# They are single-byte messages without a trailing newline or an acknowledgement.
OVERRIDE_RESETS = {0x90: "feed", 0x95: "rapid", 0x99: "spindle"}


class PreviewStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.player = Playback()
        # A dashboard replay can use the same revision as an earlier stream.
        # Track who started the current timeline separately from its drawing.
        self.playback_owner = None
        self.journal = None
        self.hold_requests = self.resets = self.jog_cancels = 0
        self.capture_held = False
        self.timed_revision = None
        self.epoch = 0
        self.clear_generation = 0
        self.last_stream = None
        self.last = None
        self.history = deque(maxlen=8)
        self.active = False
        self.last_query = None
        self.sessions = 0
        self.last_block = None
        self.status_count = 0
        self.capture_bytes = 0
        self.notice = "Waiting for a local preview"
        self.overrides = {name: 0 for name in OVERRIDE_RESETS.values()}
        self.controls_rejected = 0
        self.cycle_requests = 0
        self.last_control = None
        self.sequence = 0
        self.processing = threading.Lock()

    def lid_alert(self):
        return self.journal.lid_alert() if self.journal else None

    def snapshot(self):
        with self.lock:
            return {"client": self.active, "sessions": self.sessions, "polls": self.status_count,
                    "last_poll": self.last_query, "received": self.capture_bytes, "notice": self.notice,
                    "revision": self.sequence, "last_block": self.last_block,
                    "override_resets": self.overrides.copy(), "controls_rejected": self.controls_rejected,
                    "last_control": self.last_control, "cycle_requests": self.cycle_requests,
                    "holds":self.hold_requests, "resets":self.resets,
                    "jog_cancels":self.jog_cancels, "capture_held":self.capture_held,
                    "timed_revision":self.timed_revision,
                    "last_stream":dict(self.last_stream) if self.last_stream else None,
                    "history": [{"revision": row["revision"], "source": row["source"], "lines": row["lines"],
                                 "stream_outcome":row.get("stream_outcome"),
                                 "segments": row["segment_count"], "time": row["time"],
                                 "issues": len(row["errors"])} for row in reversed(self.history)]}

    def preview(self, raw, source, *, relative_origin=(0.,0.), epoch=None):
        if not self.processing.acquire(blocking=False):
            raise ValueError("Another preview is being checked.")
        try:
            with self.lock:
                generation = self.clear_generation
            if len(raw) > MAX_BYTES:
                raise ValueError("The preview exceeds the 16 MiB limit.")
            result = analyze_preview(raw.decode("utf-8-sig"), relative_origin=relative_origin)
            if result["handoff"]:
                result["review"] = review_segments(result["segments"])
                result["scans"] = review_scanlines(result["segments"])
            result["source"] = source
            result["sha256"] = hashlib.sha256(raw).hexdigest()
            result["time"] = time.time()
            # A failed parse cannot become a ready preview.
            with self.lock:
                if self.clear_generation != generation or (epoch is not None and self.epoch!=epoch):
                    raise ValueError("Preview interrupted while parsing.")
                self.sequence += 1
                result["revision"] = self.sequence
                other = {"GRBL preview":"G-code file","G-code file":"GRBL preview"}.get(source)
                if other:
                    prior = next((p for p in reversed(self.history) if p["source"] == other), None)
                    if prior:
                        try:
                            result["comparison"] = compare_previews(prior, result)
                        except ValueError:
                            pass  # An incomplete drawing cannot be called equivalent.
                self.last = result
                self.history.append(result)
                if source=="GRBL preview":
                    # A receiver supplies an epoch. Direct construction in
                    # offline tools has no outstanding TCP transmission.
                    self.receipt(result["revision"],"rejected" if result["errors"] else
                                 "received" if epoch is not None else "captured")
                while len(self.history)>1 and sum(len(item["segments"]) for item in self.history)>100000:
                    self.history.popleft()
                self.notice = "Check the reported issues" if result["errors"] else "Local preview received"
            return result
        finally:
            self.processing.release()

    def result(self, revision=None):
        with self.lock:
            if revision is None:
                return self.last
            return next((row for row in self.history if row["revision"] == revision), None)

    def receipt(self, revision, state):
        with self.lock:
            row=self.result(revision) if revision is not None else None
            if row is not None:
                row["stream_outcome"]=state
            self.last_stream={"revision":revision,"outcome":state,"simulated":True}

    def reject(self,revision):
        """Expire the accepted prefix and remove any comparison against it."""
        with self.lock:
            previous=self.result(revision)
            self.history=deque((p for p in self.history if p["revision"]!=revision),maxlen=8)
            for p in self.history:
                if revision in p.get("comparison",{}).get("revisions",[]):
                    p.pop("comparison",None)
            if not previous:
                if self.last_stream and self.last_stream["revision"] == revision:
                    self.receipt(revision, "rejected")
                return
            self.sequence+=1
            rejected=dict(previous,errors=["Unexpected data after program end. Preview rejected."],
                          revision=self.sequence,program_end=False,handoff=None,normalized_sha256=None)
            for key in ("review","comparison","scans"):
                rejected.pop(key,None)
            self.last=rejected
            self.history.append(rejected)
            self.receipt(self.sequence,"rejected")

    def interrupt(self,reset=False):
        with self.lock:
            self.epoch+=1
            self.capture_bytes=0
            self.capture_held=False
            self.playback_owner = None
            if self.timed_revision is not None:
                self.receipt(self.timed_revision, "cancelled")
                self.timed_revision = None
            self.notice="Virtual controller reset" if reset else "Virtual playback cancelled"
            return self.player.reset() if reset else self.player.cancel()

    def clear(self):
        with self.lock:
            self.clear_generation+=1
            self.interrupt(reset=True)
            self.last_stream=None
            self.history.clear()
            self.last = None
            self.sequence += 1
            self.notice = "Preview cleared"


class Receiver(OwnPort, socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, store, device, port=20003, *, timed=False, report_cursor=False):
        self.store = store
        self.device = device
        self.timed = timed
        self.report_cursor = report_cursor
        self.owner = threading.Lock()
        super().__init__(("127.0.0.1", port), Session)


class Session(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.owner.acquire(blocking=False):
            self.request.sendall(b"error:8\r\n")
            return
        self.store = self.server.store
        self.owner = object()
        self.busy = False
        self.epoch = self.store.epoch
        self.after_abort = False
        self.block = bytearray()
        self.line = bytearray()
        self.held = self.pending = False
        self.terminal_acks = 0
        self.trailing = 0
        self.trailing_m2 = False
        self.revision = None
        self.discard = False
        self.rejected = False
        self.nlines = 0
        with self.store.lock:
            self.store.active = True
            self.store.sessions += 1
        try:
            self.request.settimeout(60)
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.request.sendall(GREETING)
            last_input = time.monotonic()
            while True:
                if self.terminal_acks or (self.pending and self.server.timed):
                    if time.monotonic() - last_input >= 60:
                        break
                    if not select.select([self.request],[],[],.08)[0]:
                        response = self.check_interrupt() or self.end_report()
                        if response:
                            self.request.sendall(response)
                        continue
                chunk = self.request.recv(32768)
                if not chunk:
                    break
                last_input = time.monotonic()
                responses = bytearray()
                for byte in chunk:
                    if self.epoch != self.store.epoch:
                        responses.extend(self.check_interrupt())
                    if byte == 24:  # Only the virtual queue is reset.
                        with self.store.lock:
                            self.store.resets += 1
                            interrupted=bool(self.terminal_acks or self.block or self.line)
                            self.after_abort |= bool((self.block or self.line) and not self.pending)
                            self.store.player.reset()
                            self.store.playback_owner = None
                            self.busy = False
                            self.reset("Preview reset")
                        if interrupted:
                            responses.extend(b"[MSG:Virtual job cancelled]\r\n")
                        responses.extend(GREETING)
                        continue
                    if byte == 63:  # Status polls can occur in the middle of a line.
                        responses.extend(self.state())
                        continue
                    if self.busy and (byte in OVERRIDES or byte in (33, 126, 0x85)):
                        # A rejected second stream cannot resume an unrelated
                        # paused dashboard path or change its overrides.
                        if self.store.player.snapshot()["state"] in ("running", "held"):
                            continue
                        self.busy = False
                    if byte in OVERRIDES:
                        adjust(self.store.player,byte)
                        if byte in OVERRIDE_RESETS:
                            with self.store.lock:
                                self.store.overrides[OVERRIDE_RESETS[byte]] += 1
                        continue
                    if byte == 0x85:
                        with self.store.lock:
                            self.store.jog_cancels += 1
                            if self.store.player.snapshot()["kind"] == "jog":
                                self.cancel_owned()
                        continue
                    if byte == 33:  # Feed hold even while the program is arriving.
                        self.store.player.pause()
                        with self.store.lock:
                            self.store.hold_requests += 1
                            self.held = self.store.capture_held = bool(self.block or self.line)
                        continue
                    if byte == 126:  # Cycle start/resume has no line ACK.
                        with self.store.lock:
                            self.store.cycle_requests += 1
                        if self.store.lid_alert():
                            continue
                        with self.store.lock:
                            self.held = self.store.capture_held = False
                        self.store.player.resume()
                        if self.pending:
                            # In timed mode the last ACK also waits for playback.
                            answer=self.finish_capture()
                            responses.extend(answer if self.server.timed else answer.removesuffix(OK))
                        continue
                    if self.discard:
                        if byte in (10, 13):
                            self.discard = False
                        continue
                    if byte >= 128:
                        with self.store.lock:
                            self.store.controls_rejected += 1
                            self.store.last_control = "0x%02x" % byte
                        self.reject_input("Unknown realtime control. Preview rejected.")
                        responses.extend(b"error:9\r\n")
                    elif byte in (10, 13):
                        if self.line:
                            responses.extend(self.accept(bytes(self.line).strip()))
                            self.line.clear()
                    elif (byte < 32 and byte != 9) or len(self.line) >= 16384:
                        self.reject_input("Malformed or oversized preview line")
                        self.discard = True
                        responses.extend(b"error:11\r\n")
                    else:
                        self.line.append(byte)
                responses.extend(self.end_report())
                if responses:
                    self.request.sendall(responses)
        except OSError:
            pass
        finally:
            with self.store.lock:
                self.cancel_owned()
                self.clear_terminal("disconnected")
                if self.block or self.line:
                    self.reset("Discarded an incomplete preview on disconnect")
                self.store.active = False
            self.server.owner.release()

    def cancel_owned(self):
        with self.store.lock:
            if self.store.playback_owner is self.owner:
                self.store.player.cancel()
                self.store.playback_owner = None

    def reject_input(self, notice):
        with self.store.lock:
            self.cancel_owned()
            if self.revision is not None and self.store.timed_revision == self.revision:
                self.store.reject(self.revision)
            self.reset(notice)
            self.rejected = True

    def check_interrupt(self):
        """Notify a waiting sender even when a held M2 never started playback."""
        with self.store.lock:
            if self.epoch == self.store.epoch:
                return b""
            self.epoch = self.store.epoch
            self.busy = False
            waiting = self.terminal_acks or (self.pending and self.server.timed)
            if self.block or self.line or waiting:
                self.after_abort |= not waiting and not self.pending
                self.reset("Discarded interrupted preview")
            if waiting:
                return b"[MSG:Virtual playback cancelled]\r\n" + GREETING
            return b""

    def clear_terminal(self, outcome="cancelled"):
        # Opening files can evict the playing row. Finish its receipt anyway,
        # except after clear, interruption or an explicit rejection.
        with self.store.lock:
            if self.revision is not None and self.store.timed_revision == self.revision:
                stream = self.store.last_stream
                if stream and stream["revision"] == self.revision and stream["outcome"] == "playing":
                    self.store.receipt(self.revision, outcome)
                self.store.timed_revision = None
                if self.store.playback_owner is self.owner:
                    self.store.playback_owner = None
        self.terminal_acks=0
        self.trailing = 0
        self.trailing_m2 = False
        self.revision=None

    def end_report(self):
        if not self.terminal_acks:
            return b""
        with self.store.lock:
            if self.epoch != self.store.epoch:
                return self.check_interrupt()
            v=self.store.player.snapshot()
            if v["revision"]==self.revision and v["state"] in ("running","held"):
                return b""
            count=self.terminal_acks+self.trailing
            finished=v["revision"]==self.revision and v["state"]=="finished"
            self.clear_terminal("played" if finished else "cancelled")
        if finished:
            return b"[MSG:Virtual playback ended - machine unchanged]\r\n"+OK*count
        # A local cancellation is not a positive receipt for the end of a job.
        return b"[MSG:Virtual playback cancelled]\r\n"+GREETING

    def reset(self, notice):
        self.clear_terminal()
        self.block.clear()
        self.line.clear()
        self.nlines = 0
        self.held = self.pending = False
        self.discard = False
        self.rejected = False
        with self.store.lock:
            self.store.capture_bytes = 0
            self.store.capture_held = False
            self.store.notice = notice

    def state(self):
        with self.store.lock:
            self.store.status_count += 1
            self.store.last_query = time.time()
        door = self.store.lid_alert()
        if door:
            self.store.player.pause()
            return ("<"+door+">\r\n").encode("ascii")
        report = status_report(self.store.player, pending_hold=self.held)
        if report is not None:
            return report
        # Refer only to the virtual cursor. Update idle position too, otherwise
        # LightBurn retains the last interpolated mid-move sample after a reset.
        status = self.server.device.status()
        if self.server.report_cursor and status["grbl"]=="Idle":
            return status_report(self.store.player,include_idle=True)
        return ("<" + status["grbl"] + ">\r\n").encode("ascii")

    def accept(self, line):
        value = line.upper()
        if self.terminal_acks or (self.pending and self.server.timed):
            # Existing LightBurn profiles can include a second M2 in the
            # transmitter footer. Never acknowledge an intervening program.
            duplicate = value in (b"M2",b"M02") and not self.trailing_m2
            if self.trailing<64 and (duplicate or not value or value.startswith(b";")):
                self.trailing_m2 |= duplicate
                self.trailing+=1
                return b""
            self.reject_input("Unexpected data after program end. Local playback cancelled.")
            return b"error:9\r\n"
        if not value or value.startswith(b";"):
            return OK
        if value == b"$I":
            return b"[VER:1.1h.20261229:Laserbox Preview]\r\n[OPT:V,15,128]\r\n" + OK
        if value == b"$$":
            return b"$13=0\r\n$22=0\r\n$30=1000\r\n$31=0\r\n$32=1\r\n$130=500\r\n$131=300\r\n" + OK
        if value == b"$G":
            return b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\n" + OK
        if value == b"$#":
            return b"[MSG:Position not measured]\r\n" + OK
        if self.after_abort:
            if program_end(line):
                self.after_abort=False
                return OK
            if fresh_header(line):
                self.after_abort=False
            elif not value.startswith(b"$"):
                return b"error:9\r\n"
        if not self.block and not self.rejected:
            if value.startswith(b"$LB"):
                from .console import CONSOLE_REQUESTS,console_reply
                if value in CONSOLE_REQUESTS:
                    data={} if value==b"$LBHELP" else self.server.device.status()
                    journal=self.store.journal
                    return console_reply(value,data,journal.snapshot() if journal else None)
            if value == b"$H":
                with self.store.lock:
                    self.store.player.reset()
                    self.store.playback_owner = None
                    self.busy = False
                return b"[MSG:Preview origin reset]\r\n"+OK
            if value.startswith(b"$J="):
                if self.store.lid_alert():
                    return b"error:9\r\n"
                try:
                    with self.store.lock:
                        jog(self.store.player,value.decode("ascii"))
                        self.store.playback_owner = self.owner
                        self.busy = False
                except ValueError:
                    return b"error:15\r\n"
                return OK
        if value.startswith(b"$"):
            if self.block:
                self.reset("Preview rejected. Unsupported configuration command.")
                self.rejected = True
            return b"error:3\r\n"
        if self.rejected:
            if program_end(line):
                self.reset("Discarded a rejected preview")
            return b"error:9\r\n"
        if self.pending:
            if program_end(line):
                return OK
            self.reset("Additional data after held program. Local preview discarded.")
            self.rejected=True
            return b"error:9\r\n"
        # Deliberately collect local blocks only. Completion requires an explicit end.
        if len(self.block) + len(line) + 1 > MAX_BYTES or self.nlines >= MAX_LINES:
            self.reset("Preview exceeded size limit")
            self.rejected = True
            return b"error:11\r\n"
        if not self.block and value in (b"M5", b"M05", b"G0", b"G00", b"M2", b"M02", b"M30"):

            return OK
        with self.store.lock:
            if not self.block:
                if self.store.player.snapshot()["state"] in ("running", "held"):
                    self.busy = self.store.playback_owner is not self.owner
                    self.rejected = not program_end(line)
                    return b"error:8\r\n"
                self.busy = False
            self.block.extend(line + b"\n")
            self.nlines += 1
            tag = re.match(rb"[GM][0-9]+", value)
            self.store.last_block = tag.group().decode() if tag else "parameters"
            self.store.capture_bytes = len(self.block)
            self.store.notice = "Receiving local preview"
        if program_end(line):
            if self.held:
                self.pending = True
                return b"" if self.server.timed else OK
            return self.finish_capture()
        return OK

    def finish_capture(self):
        raw = bytes(self.block)
        try:
            # Relative jog previews start at the virtual cursor. Absolute
            # programs start at the nominal origin, like their file exports.
            state = self.store.player.snapshot()
            result = self.store.preview(raw, "GRBL preview", relative_origin=(state["x"],state["y"]),
                                        epoch=self.epoch)
        except ValueError:
            self.reset("Could not analyze the preview")
            return b"error:2\r\n"
        with self.store.lock:
            self.pending = False
            self.block.clear()
            self.nlines = 0
            self.store.capture_bytes = 0
            if self.store.epoch!=self.epoch or self.store.result(result["revision"]) is None:
                if self.store.last_stream and self.store.last_stream["revision"] == result["revision"]:
                    self.store.receipt(result["revision"], "cancelled")
                self.clear_terminal()
                return b"[MSG:Virtual job cancelled]\r\n"+GREETING
            response = self.schedule(result)
            if not self.terminal_acks and self.trailing:
                if response.endswith(OK):
                    response += OK * self.trailing
                self.clear_terminal()
            return response

    def schedule(self,result):
        if result["errors"]:
            return b"[MSG:Preview rejected - see the Laserbox dashboard]\r\nerror:2\r\n"
        if self.store.lid_alert():
            self.store.receipt(result["revision"],"lid_event")
            return b"[MSG:Preview buffered locally - check the lid event]\r\n"+OK
        try:
            if result["relative_moves"] and not result["peak_power"] and result["segment_count"]==1:
                step=result["segments"][0]
                self.store.player.jog(step[2],step[3],result["rates_mm_min"][0] or 8000)
                self.store.playback_owner = self.owner
                self.store.receipt(result["revision"],"jog")
            else:
                self.store.player.start(result)
                self.store.playback_owner = self.owner
                if self.server.timed:
                    self.terminal_acks = 1
                    self.revision=result["revision"]
                    with self.store.lock:
                        self.store.timed_revision = self.revision
                        self.store.receipt(self.revision,"playing")
                    return b"[MSG:Playing local preview]\r\n"
                self.store.receipt(result["revision"],"captured")
        except ValueError:
            self.store.receipt(result["revision"],"skipped")
            return b"[MSG:Preview captured locally - playback skipped, see Connect]\r\n"+OK
        return b"[MSG:Preview captured locally]\r\n" + OK
