"""LightBurn's GRBL controls applied only to the local in-memory timeline."""
from __future__ import annotations

from ..preview import _block, _COMMENT
from .playback import Playback

# GRBL 1.1 realtime controls. Values are absolute for the three rapid presets
# and resets. Other values are signed percentage-point changes.
OVERRIDES = {
    0x90:("feed",100), 0x91:("feed",10), 0x92:("feed",-10), 0x93:("feed",1), 0x94:("feed",-1),
    0x95:("rapid",100), 0x96:("rapid",50), 0x97:("rapid",25),
    0x99:("power",100), 0x9a:("power",10), 0x9b:("power",-10), 0x9c:("power",1), 0x9d:("power",-1),
}


def adjust(player: Playback, byte):
    category, value = OVERRIDES[byte]
    if value != 100 and category != "rapid":
        value += player.snapshot()[category+"_override"]
    return player.override(category, value)


def jog(player: Playback, block: str):
    """Recognize $J= and reject any accessory, output or offset request."""
    if not block.startswith("$J="):
        raise ValueError("Expected a GRBL jog")
    commands, words = _block(_COMMENT.sub(" ",block[3:]).strip(" \t"))
    if (not set(commands) <= {"units","distance"} or not set(words) <= {"X","Y","F"}
            or not ({"X","Y"} & words.keys()) or not 0 < words.get("F",0) <= 60000):
        raise ValueError("Jog requires a positive feed and a virtual XY target.")
    status = player.snapshot()
    relative = commands.get("distance")=="G91"
    def axis(letter):
        current=status[letter.lower()]
        if relative:
            return current + words.get(letter,0)
        return words.get(letter,current)
    return player.jog(axis("X"),axis("Y"),words["F"])


def status_report(player, *, pending_hold=False, include_idle=False):
    """No motion-controller coordinates are inferred from a status message."""
    v=player.snapshot()
    if pending_hold:
        return b"<Hold:0>\r\n"
    if not include_idle and v["state"] not in ("running","held"):
        return None
    state = {"held":"Hold:0","running":"Jog" if v["kind"]=="jog" else "Run"}.get(v["state"],"Idle")
    # The entire device is named Preview. These values describe its virtual
    # cursor. Spindle feedback remains zero regardless of the preview request.
    return (f'<{state}|MPos:{v["x"]:.3f},{v["y"]:.3f},0.000'
            f'|FS:{v["feed_mm_min"]:.1f},0'
            f'|Ov:{v["feed_override"]},{v["rapid_override"]},{v["power_override"]}>\r\n').encode("ascii")


def play_action(store, payload):
    """Dashboard playback can only select a stored preview or a bounded jog."""
    if not isinstance(payload,dict) or not isinstance(payload.get("action"),str):
        raise ValueError("Expected a virtual player action")
    name=payload["action"]
    player=store.player
    if name in ("play","frame","hull","jog","resume") and store.lid_alert():
        raise ValueError("Waiting for a lid-close event. No playback started.")
    if name in ("play","frame","hull") and set(payload)=={"action","revision"}:
        if type(payload["revision"]) is not int:
            raise ValueError("Select a preview first.")
        with store.lock:
            if store.capture_bytes or store.timed_revision is not None:
                raise ValueError("Wait for LightBurn to finish sending.")
            preview=store.result(payload["revision"])
            if not preview:
                raise ValueError("The preview has expired.")
            result=player.start(preview,frame="hull" if name=="hull" else name=="frame")
            store.playback_owner=None
            return result
    if name=="jog" and set(payload)=={"action","x","y","feed_mm_min"}:
        if type(payload["feed_mm_min"]) not in (int,float) or not 0 < payload["feed_mm_min"] <= 60000:
            raise ValueError("Choose a virtual feed up to 60,000 mm/min.")
        with store.lock:
            if store.capture_bytes or store.timed_revision is not None:
                raise ValueError("Wait for LightBurn to finish sending.")
            result=player.jog(payload["x"],payload["y"],payload["feed_mm_min"])
            store.playback_owner=None
            return result
    if name=="override" and set(payload)=={"action","category","percent"}:
        return player.override(payload["category"],payload["percent"])
    if name in ("cancel","reset") and set(payload)=={"action"}:
        return store.interrupt(reset=name=="reset")
    if name in ("pause","resume") and set(payload)=={"action"}:
        return {"pause":player.pause,"resume":player.resume}[name]()
    raise ValueError("Unknown virtual player action")
