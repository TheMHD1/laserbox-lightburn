"""Write LightBurn camera files (.lbcm) for the corrected bed picture. Local files only.

    pbpaste | make_lightburn_camera.py --url - --out DIR
    make_lightburn_camera.py --height 3 --out DIR            # without an address
    ... --beam beam.json --points points.json                # with a measured camera-to-beam map

The dashboard's editor feed is already flat: 1960 x 1160 px, 4 px per mm, from the bed's top
left. So the lens is an identity and the alignment is exact. Three files are written, to be
tried in this order until the picture lies right:

    1-down   Y counts down from the top left, as this LightBurn device does (expected)
    2-up     Y counts up from the bottom left
    3-lens   as 1, with the 12 lens numbers LightBurn 2.2 writes itself

A file without an address serves the two Import buttons in LightBurn's Edit Camera window,
which take only the lens and the alignment. Use "Import Camera" only for a file with an address.

The address contains a private key. It is never printed, "-" reads it from standard input, and
a file that holds it is readable by you only and is refused inside this checkout.
What is certain and what is inferred: analysis/live/lightburn_camera.md.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from laserbox.camera import CameraError
from laserbox.grid_camera import GridCamera
from laserbox.shop.align import AlignError, BeamMap
from laserbox.stock_camera import SIZE, VIEW_MM

ROOT = Path(__file__).resolve().parents[2]

PX = SIZE[0] / VIEW_MM[0]                        # 4 px per mm
MARKS = ((55, 35), (435, 35), (435, 255), (55, 255))    # as LightBurn's wizard numbers its crosshairs
VARIANTS = {"1-down": (False, 5), "2-up": (True, 5), "3-lens": (False, 12)}


class CameraFileError(ValueError):
    """The camera file cannot be made. The message never contains the address."""


def feed_height(url):
    """Height in mm that an editor feed address fixes, or None for /editor/auto/."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        host = None
    if (host not in ("127.0.0.1", "localhost") or parts.scheme != "http" or parts.query
            or not url.isprintable() or " " in url):
        raise CameraFileError("The address must be the dashboard's own, on this computer.")
    found = re.fullmatch(r"/feed/[^/]+/editor(?:-balanced)?/(auto|0|[1-9][0-9]{0,2})/snapshot\.jpg", parts.path)
    if not found:
        raise CameraFileError("Use the corrected picture: an address that ends in /editor/30/snapshot.jpg. "
                              "The raw and /view/ pictures are not flat or are turned round.")
    if found[1] == "auto":
        return None
    if int(found[1]) > 210:
        raise CameraFileError("The height in the address must be 0 to 210 tenths of a mm.")
    return int(found[1])/10


def solve(rows, values):
    """Least squares by the normal equations. Three unknowns."""
    n = len(rows[0])
    m = [[sum(r[i]*r[j] for r in rows) for j in range(n)] + [sum(r[i]*v for r, v in zip(rows, values))]
         for i in range(n)]
    for i in range(n):
        pivot = max(range(i, n), key=lambda k: abs(m[k][i]))
        m[i], m[pivot] = m[pivot], m[i]
        for k in range(n):
            if k != i:
                share = m[k][i]/m[i][i]
                m[k] = [a-share*b for a, b in zip(m[k], m[i])]
    return [m[i][n]/m[i][i] for i in range(n)]


def bed_from_photo(beam, height):
    """((a, b, c), (d, e, f)) with bed x = a*x+b*y+c and y = d*x+e*y+f, and the largest misfit.

    Identity without a calibration. LightBurn's alignment cannot bend, so a smooth map is
    replaced by the best flat one over the area that was measured.
    """
    if not beam.calibrated:
        return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)), 0.0
    points = [(x*5.0, y*5.0) for x in range(99) for y in range(59)]
    points = [p for p in points if beam.covers(*beam.photo_to_bed(*p, height), height)]
    if len(points) < 20:
        raise CameraFileError("The camera-to-beam map was not measured for this height. "
                              "Leave it out, or measure this thickness.")
    middle = VIEW_MM[0]/2, VIEW_MM[1]/2
    rows = [(x-middle[0], y-middle[1], 1.0) for x, y in points]
    there = [beam.photo_to_bed(*p, height) for p in points]
    flat = []
    for axis in (0, 1):
        a, b, c = solve(rows, [t[axis] for t in there])
        flat.append((a, b, c-a*middle[0]-b*middle[1]))
    worst = max(math.dist(t, place(flat, *p)) for p, t in zip(points, there))
    return tuple(flat), worst


def place(flat, x, y):
    return tuple(a*x+b*y+c for a, b, c in flat)


def projection(flat, up):
    """Pixel to workspace mm as LightBurn stores a 3 x 3 matrix, column after column.

    Pixel centres are whole numbers, so pixel 0 lies at 0.125 mm.
    """
    (a, b, c), (d, e, f) = flat
    if up:
        d, e, f = -d, -e, VIEW_MM[1]-f
    half = .5/PX
    return [a/PX, d/PX, 0.0, b/PX, e/PX, 0.0, c+(a+b)*half, f+(d+e)*half, 1.0]


def pair(x, y):
    return ",".join(f"{v:.6f}".rstrip("0").rstrip(".") for v in (x, y))


def camera(variant, *, height, url=None, flat=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)), matched=False):
    """The contents of one .lbcm file. height None means the picture follows the material."""
    up, terms = VARIANTS[variant]
    size = "any height" if height is None else f"{height:g} mm"
    lens = "laserbox_flat"
    name = f"Laserbox bed {size}{' matched' if matched else ''} {variant}"
    seen, known = {}, {}
    for n, (x, y) in enumerate(MARKS, 1):
        seen[f"FIDUCIAL:{n}"] = pair(x*PX-.5, y*PX-.5)
        bx, by = place(flat, x, y)
        known[f"FIDUCIAL:{n}"] = pair(bx, VIEW_MM[1]-by if up else by)
    known["WORKSPACE:CENTER"] = pair(VIEW_MM[0]/2, VIEW_MM[1]/2)
    data = {
        "CameraType": "http",
        "DisplayName": f"Laserbox bed {size}",
        "ImageAlignments": [{
            "AlignmentFeatures": known,
            "AlignmentName": name,
            "CalibrationName": lens,
            "DetectedFeatures": seen,
            "ImageDPM": round(1000*PX),
            "ImageProjection": projection(flat, up),
            "ImageSizeX": SIZE[0],
            "ImageSizeY": SIZE[1],
            "MaterialHeight": height or 0,
            "MountType": "over",
        }],
        "LensCalibrations": [{
            "CalibrationName": lens,
            # Without distortion any focal length gives the same picture back.
            "CameraMatrix": [SIZE[0], 0, 0, 0, SIZE[0], 0, SIZE[0]/2, SIZE[1]/2, 1],
            "CameraName": "",
            "CameraSizeX": SIZE[0],
            "CameraSizeY": SIZE[1],
            "DistortionMatrix": [0]*terms,
            "IsFisheye": False,
        }],
        "MountType": "over",
        "SelectedAlignmentName": name,
        "SelectedCalibrationName": lens,
    }
    if url:
        data |= {"CameraURL": url, "CameraURLDownloadLimit": 20, "CameraURLRate": 1,
                 "CameraWarmUpFrames": 0, "OverlayInclude": True, "PreviewFPS": 1}
    return dict(sorted(data.items()))


def write(path, data):
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        if os.name != "nt":
            os.fchmod(out.fileno(), 0o600)
        json.dump(data, out, indent=4, allow_nan=False)
        out.write("\n")


def run(args):
    url = sys.stdin.readline().strip() if args.url == "-" else args.url
    if args.url and not url:
        raise CameraFileError("No address was given.")
    height = args.height
    if url:
        fixed = feed_height(url)
        if height is not None and height != fixed:
            raise CameraFileError("The address and --height do not agree. The height is part of the address.")
        height = fixed
        if args.out.resolve().is_relative_to(ROOT):
            raise CameraFileError("The address is private. Choose a folder outside this checkout.")
    elif height is None:
        raise CameraFileError("Give --height, or the address of the corrected picture.")
    if height is not None and not 0 <= height <= 21:
        raise CameraFileError("The height must be 0 to 21 mm.")

    beam = BeamMap.identity()
    if args.beam:
        if not args.points:
            raise CameraFileError("--beam also needs --points, to check that both belong together.")
        if height is None:
            raise CameraFileError("A camera-to-beam map needs one fixed height.")
        if args.beam.exists():
            beam = BeamMap.load(args.beam, GridCamera.load(args.points).grid_id)
    flat, misfit = bed_from_photo(beam, height)
    args.out.mkdir(parents=True, exist_ok=True)
    label = "any" if height is None else f"{height:g}mm"
    for variant in VARIANTS:
        path = args.out / f"laserbox-{label}-{variant}.lbcm"
        write(path, camera(variant, height=height, url=url, flat=flat, matched=beam.calibrated))
        print(path)
    if beam.calibrated:
        print(f"{beam.describe()['text']} LightBurn cannot bend the picture: up to {misfit:.2f} mm more.")
    else:
        print("Not matched to the beam. Check placement across the bed before relying on this image.")
    print("Use Import Camera, or the Import buttons in Edit Camera." if url else
          "No address inside. Use the Import buttons in Edit Camera, on the camera you already have.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", help="address of the corrected picture, or - to read it from standard input")
    parser.add_argument("--height", type=float, help="material height in mm, when no address is given")
    parser.add_argument("--beam", type=Path, help="camera-to-beam map from make_alignment_job.py")
    parser.add_argument("--points", type=Path, help="the camera grid the map belongs to")
    parser.add_argument("--out", type=Path, required=True, help="folder for the files")
    try:
        run(parser.parse_args(argv))
    except (CameraFileError, AlignError, CameraError, OSError) as exc:
        print(f"Not written. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
