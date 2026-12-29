"""Exercise the dashboard lab over loopback, with neither editor nor machine."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

from laserbox.connect.artwork import artwork_svg
from laserbox.connect.companion import Companion, PROFILE
from laserbox.connect.playback import Playback
from laserbox.connect.receiver import PreviewStore, Receiver
from laserbox.connect.server import Workspace

PROGRAM = b"G21 G90\nG0X10Y10\nM4G1X15S100F60\nY15\nM5M2\n"


class EditorDetails(unittest.TestCase):
    def test_allowlisted_snapshot_conversions_and_device_changes(self):
        with TemporaryDirectory() as tmp:
            app=Companion(Path(tmp))
            with patch.object(app,"status",return_value={"profile_matches":True,"link":True}) as state, \
                    patch.object(app,"_client") as get:
                client=get.return_value
                client.layers.return_value={"layers":[{"name":"Private"}]*32}
                client.material_library.return_value={"entries":[{"path":"Private"}]}
                client.saved_positions.return_value={"positions":[{"label":"Private"}]*4}
                data={"settings":{"distance_units":"in","units":"in/min","xy_distance":.5,"xy_speed":60},
                      "connection":{"connected":True,"device_name":PROFILE},
                      "position":{"machine":{"x":2,"y":3}}, "job":{"state":"idle"},
                      "overrides":{"speed_percent":120,"power_percent":80}}
                client.poll_events.return_value=data
                result=app.details()
                self.assertEqual(result,dict(virtual_position_mm=[2,3],
                    stream_state="idle",xy_step_mm=12.7,xy_rate_mm_s=25.4,speed_pct=120,power_pct=80,
                    layer_slots=32,saved_positions=4,material_entries=1))
                data["settings"].update(units="unknown",xy_distance=False)
                data["position"]["machine"]["y"]=float("inf")
                d=app.details()
                self.assertIsNone(d["xy_step_mm"])
                self.assertIsNone(d["xy_rate_mm_s"])
                self.assertEqual(d["virtual_position_mm"],[2,None])
                data["connection"]["device_name"]="Ruida"
                with self.assertRaises(ValueError):app.details()
                state.return_value={}
                with self.assertRaises(ValueError):app.details()


class Stub:
    def status(self,force=False):
        return {"grbl":"Idle","state":"P_IDLE","online":True}

    def details(self):
        return {"layer_slots":32}


class LabRoutes(unittest.TestCase):
    def setUp(self):
        self.store=PreviewStore()
        self.now=0.
        self.store.player=Playback(lambda:self.now)
        self.http=Workspace(Stub(),Stub(),self.store,"unused",port=0)
        self.tcp=Receiver(self.store,Stub(),port=0,timed=True,report_cursor=True)
        for api in (self.http,self.tcp):
            thread=threading.Thread(target=api.serve_forever,args=(.01,),daemon=True)
            thread.start()
            self.addCleanup(api.server_close)
            self.addCleanup(api.shutdown)
        self.open=build_opener(ProxyHandler({})).open

    def query(self,path,body=None,auth=True):
        if body is not None and not isinstance(body,bytes):
            body=json.dumps(body).encode()
        req=Request(self.http.url+path,body,{"X-Laserbox-Session":self.http.session} if auth else {})
        with self.open(req,timeout=3) as reply:
            return json.load(reply) if "json" in reply.headers["Content-type"] else reply.read()

    def invalid(self,path,body=None,auth=True,code=400):
        with self.assertRaises(HTTPError) as err:
            self.query(path,body,auth)
        self.assertEqual(err.exception.code,code)
        err.exception.close()

    def test_analysis_scopes_bounds_expiration_and_freshness(self):
        for name in ("app.js","lab.js","offcuts.js","fiducial.js"):
            self.assertGreater(len(self.query("/"+name)),2000)
        for name in ("quality","exposure","lightburn/details","process-review"):
            self.invalid("/api/"+name,b"",False,403)
            self.invalid("/api/"+name,b"x")
        self.invalid("/api/quality",b" "*65537)
        self.invalid("/api/exposure",{"revision":True})
        self.invalid("/api/exposure",{"revision":1})
        self.assertEqual(self.query("/api/lightburn/details",b"")["layer_slots"],32)
        report=self.query("/api/quality",{"mode":"scanning_offset","measurements":[
            {"speed_mm_s":50,"separation_mm":.15}]*3})
        self.assertEqual(report["summary"]["by_speed"][0]["offset_mm"],.075)
        p=self.query("/api/preview",PROGRAM)
        selection={"revision":p["revision"]}
        process=self.query("/api/process-review",dict(selection,center=[245,145]))
        self.assertEqual(process["moves"],3)
        self.invalid("/api/process-review",dict(selection,center=[245,145],execute=True))
        with self.http.analysis_lock:
            self.invalid("/api/exposure",selection,True,409)
        heat=self.query("/api/exposure",selection)
        self.assertEqual(heat["revision"],p["revision"])
        self.assertEqual(heat["weighted_s"],1.)
        self.query("/api/clear",b"")
        self.invalid("/api/exposure",selection)
        self.assertEqual(self.store.player.snapshot()["state"],"idle")

    def sender(self):
        sock=socket.create_connection(self.tcp.server_address,timeout=3)
        self.addCleanup(sock.close)
        stream=sock.makefile("rb")
        self.addCleanup(stream.close)
        self.assertIn(b"Grbl",stream.readline())
        self.assertIn(b"preview",stream.readline())
        def send(data):
            sock.sendall(data+b"?")
            for _ in range(20):
                line=stream.readline()
                if line.startswith(b"<"):
                    return line
            self.fail("No virtual status report")
        return send,stream,sock

    def test_idle_virtual_position_and_reset(self):
        send,stream,sock=self.sender()
        self.assertIn(b"<Idle|MPos:0.000,0.000",send(b""))
        self.assertIn(b"<Jog|",send(b"$J=G91X5F600\n"))
        self.now+=1
        self.assertIn(b"<Idle|MPos:5.000,0.000",send(b""))
        self.assertIn(b"<Idle|MPos:0.000,0.000",send(b"\x18"))

    def test_pending_and_cancelled_streams_have_no_export(self):
        send,stream,sock=self.sender()
        self.assertIn(b"<Run|",send(PROGRAM))
        self.invalid("/preview.svg?revision=1")
        self.assertIn(b"<Idle|",send(b"\x18"))
        self.assertEqual(self.store.result()["stream_outcome"],"cancelled")
        self.invalid("/preview.svg?revision=1")
        self.assertIn(b"<Run|",send(PROGRAM))
        self.now+=15
        self.assertIn(b"Virtual playback ended",stream.readline())
        self.assertEqual(stream.readline(),b"ok\r\n")
        self.assertIn(b"<svg",self.query("/preview.svg?revision=2"))
        self.assertEqual(self.store.snapshot()["last_stream"],{"outcome":"played",
            "revision":2,"simulated":True})
        self.invalid("/preview.svg?revision=1")
        stream.close();sock.close()

    def test_disconnected_stream_receipt(self):
        send,stream,sock=self.sender()
        send(PROGRAM)
        stream.close();sock.close()
        end=time.monotonic()+2
        while self.store.snapshot()["client"] and time.monotonic()<end:
            time.sleep(.01)
        self.assertEqual(self.store.result()["stream_outcome"],"disconnected")
        self.invalid("/preview.svg?revision=1")

    def test_clear_or_interrupt_during_parsing_cannot_publish_a_stale_result(self):
        from laserbox.preview import analyze_preview
        for source,action in (("GRBL preview","cancel"),("GRBL preview","clear"),("G-code file","clear")):
            with self.subTest(source=source,action=action):
                entered=threading.Event();released=threading.Event()
                def analyze(*a,**kw):
                    result=analyze_preview(*a,**kw)
                    entered.set()
                    if not released.wait(3):raise AssertionError("Test release missed")
                    return result
                errors=[]
                def parse():
                    try:self.store.preview(PROGRAM,source,epoch=self.store.epoch if source=="GRBL preview" else None)
                    except Exception as e:errors.append(e)
                with patch("laserbox.connect.receiver.analyze_preview",side_effect=analyze):
                    thread=threading.Thread(target=parse)
                    thread.start()
                    try:
                        self.assertTrue(entered.wait(3))
                        if action=="clear":self.store.clear()
                        else:self.store.interrupt()
                    finally:
                        released.set();thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors),1)
                self.assertIsInstance(errors[0],ValueError)
                self.assertEqual(self.store.snapshot()["history"],[])
                self.assertIsNone(self.store.result())
