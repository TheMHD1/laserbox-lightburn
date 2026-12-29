"""Exercise the exact Windows downloads in disposable user folders. No real device."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile

from build import APP, ARTIFACTS, ROOT, VERSION, sha


def run(args, env, *, timeout=60, payload=None):
    done = subprocess.run(args, cwd=env["LASERBOX_SMOKE_DIR"], env=env, capture_output=True, input=payload,
                          timeout=timeout)
    if done.returncode:
        raise RuntimeError(f"{args[0]} failed ({done.returncode}): " +
                           (done.stderr or done.stdout)[-1800:].decode("utf-8", "replace"))
    return done.stdout.decode("utf-8", "replace").strip()


def local(path, *, body=None, token=None):
    link = http.client.HTTPConnection("127.0.0.1", 21004, timeout=10)
    try:
        headers = {"X-Laserbox-Session": token} if token else {}
        link.request("GET" if body is None else "POST", path, body=body, headers=headers)
        reply = link.getresponse()
        data = reply.read()
        if reply.status != 200:
            raise RuntimeError(f"Simulator route {path} returned {reply.status}: {data[:160]!r}")
        return json.loads(data) if reply.headers.get_content_type() == "application/json" else data
    finally:
        link.close()


def state_when(predicate, wait=75):
    end = time.monotonic() + wait
    while time.monotonic() < end:
        state = local("/api/live/state")
        if state.get("running") and predicate(state):
            return state
        time.sleep(.2)
    raise RuntimeError("The simulated driver did not reach the expected state.")


def demo(program, env, examples):
    process = subprocess.Popen([*program, "laserbox.desktop", "demo"], cwd=env["LASERBOX_SMOKE_DIR"], env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        ready = json.loads(run([*program, "laserbox.desktop", "demo-ready"], env))
        assert ready["url"] == "http://127.0.0.1:21004"
        assert process.poll() is None
        session = local("/api/session")
        assert session["simulated"] is True and session["has_grid"] is True
        token = session["session"]
        assert b"Laserbox dashboard" in local("/")
        assert b"SIMULATION" in local("/live.js")
        assert len(local("/api/shop")["scripts"]) >= 7
        assert local("/api/live/materials")["materials"]
        state_when(lambda s: s["machine"].get("online") is True and s["machine"].get("state") == "P_IDLE")
        backup = local("/api/live/backup", body=b"", token=token)
        assert backup["saved"] >= 2 and backup["name"].startswith("machine-")
        assert local("/api/live/backup")["saved"] == [backup["name"]]
        local("/api/observation", body=b'"begin"', token=token)
        local("/api/status")
        local("/api/observation", body=b'"mark"', token=token)
        for name, power in [("01-Motion-and-Air-ZERO-POWER.gcode", 0), ("02-POWERED-10pct-8mms.gcode", 10)]:
            # Never address a machine. Abort unless both the isolated demo
            # session and the local child process are still present.
            current = local("/api/session")
            assert current["session"] == token and current["simulated"] is True and process.poll() is None
            local("/api/live/action", body=b'{"action":"thickness","mm":3}', token=token)
            local("/api/live/jobs?name=Fixture", body=(examples / name).read_bytes(), token=token)
            state = state_when(lambda s: (s.get("job") or {}).get("phase") == "waiting")
            job = state["job"]
            assert job["peak_power_pct"] == power, job
            assert job["air"] == ("on" if power else "mixed"), job
            local("/api/live/action", body=b'{"action":"stop"}', token=token)
            state_when(lambda s: not s.get("job"))
            print("Simulator accepted and cancelled", name)
            local("/api/status")
        local("/api/observation", body=b'"finish"', token=token)
        exported = local("/api/observation", body=b'"export"', token=token)
        assert exported["audit"]["outcome"] == "review"
        assert exported["log"]["summary"]["status_samples"] >= 3
        assert b"Laserbox LIVE" in local("/device-live.lbdev")
        print("Simulator backup, status recording and profile download verified.")
    finally:
        try:
            out, err = process.communicate(input=b"end\n", timeout=28)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        if process.returncode:
            raise RuntimeError("Simulator did not close cleanly: " + (err or out).decode(errors="replace")[-1500:])


def check(folder, env, *, run_demo):
    program = [folder / "runtime/python.exe", "-I", "-B", "-X", "utf8", "-m"]
    assert run([*program, "laserbox", "_check"], env) == VERSION
    assert run([*program, "laserbox", "version"], env) == VERSION
    assert "laserbox" in run([*program, "laserbox", "--help"], env)
    run([folder / (APP + ".exe"), "--check"], env)
    info = json.loads(run([*program, "laserbox.desktop", "state"], env))
    assert not info["bound"] and not info["active"]
    exported = Path(json.loads(run([*program, "laserbox.desktop", "files"], env))["folder"])
    for name in ("Laserbox-LIVE.lbdev", "Laserbox-preview.lbdev", "Laserbox-materials.clb"):
        assert (exported / name).is_file()
    assert json.loads((exported / "Laserbox-LIVE.lbdev").read_bytes())["DeviceList"][0]["Settings"]["NetworkPort"] == 20005
    cameras = Path(json.loads(run([*program, "laserbox.desktop", "camera"], env))["folder"])
    assert len(list(cameras.glob("*.lbcm"))) == 3
    assert (folder / "Start Here.html").is_file()
    assert (folder / "Test guide.html").is_file()
    if run_demo:
        demo(program, env, folder / "examples")
    assert not (Path(env["LASERBOX_HOME"]) / "private/device.json").exists()
    print("Launcher, local device profiles, camera files and package verified:", folder.name)


def main():
    out = ROOT / "dist/windows"
    if os.name != "nt":
        raise SystemExit("Run on a disposable Windows test machine.")
    expected = [sha(out / name) + "  " + name for name in ARTIFACTS]
    assert (out / "SHA256SUMS.txt").read_text("ascii").splitlines() == expected
    with tempfile.TemporaryDirectory(prefix="Laserbox desktop ") as directory:
        tmp = Path(directory)
        # Inno owns its cleanup helper in the system temp folder. Keep the
        # working directory and the user's data separate from that folder.
        env = dict(os.environ, LASERBOX_HOME=str(tmp / "User files"), LASERBOX_SMOKE_DIR=str(tmp))
        for key in ("LASERBOX_SIMULATOR", "LASERBOX_PORTS", "PYTHONPATH", "PYTHONHOME"):
            env.pop(key, None)
        with zipfile.ZipFile(out / ARTIFACTS[1]) as archive:
            assert archive.testzip() is None
            archive.extractall(tmp)
        check(tmp / APP, env, run_demo=True)
        installed = tmp / "Installed copy"
        flags = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
        run([out / ARTIFACTS[0], *flags, "/DIR=" + str(installed), "/NOICONS"], env, timeout=150)
        try:
            check(installed, env, run_demo=False)
            note = Path(env["LASERBOX_HOME"]) / "keep-me.txt"
            note.write_text("owner data")
        finally:
            run([installed / "unins000.exe", *flags], env, timeout=90)
        # Check every installed file and the preserved user data. Windows
        # handles the remaining lifetime of its own temporary uninstaller.
        deadline = time.monotonic() + 30
        while any(p.is_file() for p in installed.rglob("*")) and time.monotonic() < deadline:
            time.sleep(.25)
        leftovers = [p.name for p in installed.rglob("*") if p.is_file()]
        assert not leftovers, f"Installed files remained after uninstall: {leftovers[:5]}"
        assert (tmp / APP / (APP + ".exe")).is_file()
        assert note.read_text() == "owner data"
        print("Installer and uninstall preserve user data.")


if __name__ == "__main__":
    main()
