"""Optional local flat-field compensation derived from a saved white reference."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import stat
import statistics
import zipfile

from ..camera import CameraError
from ..grid_camera import DEFAULT_SIZE, GridCamera
from ..stock_camera import SIZE


def gain(reference, target):
    """Bound gain in odds space. Leave dark occlusions and saturation alone."""
    if not 0 <= reference <= 255 or not 0 < target < 255:
        raise CameraError("Unexpected reference brightness")
    if reference <= 68 or reference >= 243:
        return 1.0
    scale = target*(255-reference)/(reference*(255-target))
    confidence = min(1.0, (reference-68)/32, (243-reference)/20)
    return 1 + confidence*(max(.52, min(1.85, scale))-1)


def field(image):
    from PIL import Image, ImageFilter
    if image.size != SIZE:
        raise CameraError("Expected the rectified reference")
    # 5 mm cells exclude fine printed detail. Smooth before interpolation.
    coarse = image.convert("L").resize((98,58), Image.Resampling.BOX).filter(ImageFilter.GaussianBlur(1.15))
    values = list(coarse.tobytes())
    mid = statistics.median(values)
    if not 90 <= mid <= 210:
        raise CameraError("The reference is too dark or too bright")
    correction = Image.new("F", coarse.size)
    correction.putdata([gain(v,mid) for v in values])
    return correction.resize(SIZE, Image.Resampling.BILINEAR)


def _read(path: Path, limit: int, mode: int | None = None) -> bytes:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ValueError from exc
    if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and (info.st_uid != os.getuid()
            or (mode is not None and stat.S_IMODE(info.st_mode) != mode))):
        raise ValueError
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError
    return raw


def from_snapshot(root: Path, plane):
    """Read the local camera reference archive. Return gains, never the photograph."""
    if not root:
        raise CameraError("The local reference is missing")
    from PIL import Image
    try:
        digest = _read(root/"private/reference.sha256",65,0o600).decode("ascii").strip()
        raw = _read(root/"reference/camera-white.zip",16*1024*1024,0o600)
        if sha256(raw).hexdigest() != digest:
            raise ValueError
        with zipfile.ZipFile(BytesIO(raw)) as backup:
            import json
            if GridCamera.from_dict(json.loads(backup.read("config/points.json"))).grid_id != plane.grid_id:
                raise ValueError
            data = backup.read("config/cam_calibration.zip")
        with zipfile.ZipFile(BytesIO(data)) as camera:
            if camera.getinfo("light.jpg").file_size > 12*1024*1024:
                raise ValueError
            with Image.open(BytesIO(camera.read("light.jpg")),formats=("JPEG",)) as frame:
                if frame.size != DEFAULT_SIZE:
                    raise ValueError
                return field(plane.render(frame.convert("RGB")))
    except (KeyError,ValueError,TypeError,zipfile.BadZipFile,OSError,Image.DecompressionBombError) as exc:
        raise CameraError("Reference unavailable. Check the camera reference or turn off lighting correction.") from exc


def balance(image, correction):
    """Monotone mapping with exact black and white endpoints for each channel."""
    from PIL import Image, ImageMath
    if image.size != SIZE or correction.size != SIZE or image.mode != "RGB" or correction.mode != "F":
        raise CameraError("Invalid illumination inputs")

    def apply(args):
        px, scale = args["px"],args["scale"]
        return (px*scale*255/(255 + (scale-1)*px)) + .5

    return Image.merge("RGB", [ImageMath.lambda_eval(apply, px=channel.convert("F"),
                                                      scale=correction).convert("L")
                               for channel in image.split()])
