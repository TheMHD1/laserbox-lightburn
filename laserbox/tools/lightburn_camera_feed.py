"""Perfect pictures for LightBurn's own camera wizards. No laser, no camera, no engraving.

    lightburn_camera_feed.py                     # serve http://127.0.0.1:20007/snapshot.jpg
    lightburn_camera_feed.py --show align        # in another window: change the picture
    lightburn_camera_feed.py --photo bed.jpg     # also offer a saved bed picture as "photo"

Every picture is 1960 x 1160, 4 px per mm, like the dashboard's editor feed, so what
LightBurn learns from it also holds for the real feed.

    check           known lines and labels. Shows whether an alignment is right.
    align           LightBurn's alignment target, where its wizard believes it was engraved
    lens1 ... lens5 LightBurn's calibration tags in the five boxes its lens wizard asks for
    lens6           the same tags filling the picture, as an additional capture

The tags match LightBurn's CalibrationTags.pdf, read on 29 December 2026. The layout of the
alignment target is explained in analysis/live/lightburn_camera.md. Loopback only. Standard
library and Pillow.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import math
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont

PORT = 20007
SIZE, BED, PX = (1960, 1160), (490, 290), 4      # as laserbox/stock_camera.py
OVER = 4                                         # supersampling of the tag pictures
FOCAL = 1960                                     # of the imagined camera, any value would do
INK, PAPER = 20, 235

# AprilTag 36h11 as LightBurn prints them, rows from the top, 1 is white. Tags 42-95, then 260-267.
CODES = [int(c, 16) for c in """
    d290aa77b d9e28b305 e4dd5c454 fad2fe6f2 181a8151a 26be42c2e
    2e10237b8 405cd5491 7742eab1c 85e6ac230 8d388cdba 9f853ea93
    c41ea2445 cf1973594 14a34a333 31eacd15b 6c79d2dab 73cbb3935
    89c155bd3 8d6a46198 91133675d a708d89fb ae5ab9585 b9558a6d4
    b98743ab2 d6cec68da 1506bcaef 4becd217a 4f95c273f 658b649dd
    a76c4b1b7 ecf621f56 1c8a56a57 3628e92ba 53706c0e2 5e6b3d231
    7809cfa94 e97eead6f 5af40604a 7492988ad ed5994712 5eceaf9ed
    7c1632815 c1a0095b4 e9e25d52b 3a6705419 a8333012f 4ce5704d0
    508e60a95 877476120 a864e950d ea45cfce7 19da047e8 24d4d5937
    585c1f538 bddd00e43 5590b74df 729404a1f 65320855e d3d4b6956 7ae374f14 2d7a60e06""".split()]
IDS = [*range(42, 96), *range(260, 268)]
TAGS = dict(zip(IDS, CODES))

# Middle of each box the wizard highlights (a quarter of the picture), and the tilt of the sheet.
# Without tilt the wizard could not tell the focal length from the distance.
LENS = {"lens1": ((.25, .25), (22, -18), .5), "lens2": ((.75, .25), (22, 18), .5),
        "lens3": ((.75, .75), (-22, 18), .5), "lens4": ((.25, .75), (-22, -18), .5),
        "lens5": ((.5, .5), (12, 24), .5), "lens6": ((.5, .5), (0, 0), 1)}


def cells(tag, x, y, size):
    """The black square and the white cells of a tag centred on x, y, as corner lists."""
    def box(x0, y0, x1, y1):
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    left, top, step = x-size/2, y-size/2, size/8
    yield INK, box(left, top, left+size, top+size)
    for i in range(36):
        if TAGS[tag] >> (35-i) & 1:
            a, b = left+(i % 6+1)*step, top+(i//6+1)*step
            yield PAPER, box(a, b, a+step, b+step)


def sheet():
    """LightBurn's calibration sheet in mm around its middle: 20 mm tags every 30 mm, on its side."""
    yield PAPER, [(-145, -100), (145, -100), (145, 100), (-145, 100)]
    for n, tag in enumerate(range(42, 96)):
        x, y = (n % 6-2.5)*30, (4-n//6)*30
        for shade, corners in cells(tag, x, y, 20):
            yield shade, [(-v, u) for u, v in corners]          # turned a quarter, not mirrored


def lens_view(name):
    """The sheet as a camera without any distortion sees it, inside the wizard's box."""
    (cx, cy), (tilt, turn), share = LENS[name]
    a, b = math.radians(tilt), math.radians(turn)
    want = cx*SIZE[0], cy*SIZE[1]
    room = SIZE[0]*share*.94, SIZE[1]*share*.94

    def project(x, y, place):
        px, py, distance = place
        x, z = x*math.cos(b), -x*math.sin(b)
        y, z = y*math.cos(a)-z*math.sin(a), y*math.sin(a)+z*math.cos(a)
        z += distance
        return SIZE[0]/2+FOCAL*(x+px)/z, SIZE[1]/2+FOCAL*(y+py)/z

    place = [0.0, 0.0, 1500.0]
    outline = next(sheet())[1]
    for _ in range(60):
        xs, ys = zip(*(project(x, y, place) for x, y in outline))
        place[0] += (want[0]-(min(xs)+max(xs))/2)*place[2]/FOCAL
        place[1] += (want[1]-(min(ys)+max(ys))/2)*place[2]/FOCAL
        place[2] *= max((max(xs)-min(xs))/room[0], (max(ys)-min(ys))/room[1])
    image = Image.new("L", (SIZE[0]*OVER, SIZE[1]*OVER), 90)
    pen = ImageDraw.Draw(image)
    for shade, corners in sheet():
        pen.polygon([(u*OVER-.5, v*OVER-.5) for u, v in (project(x, y, place) for x, y in corners)],
                    fill=shade)
    return image.resize(SIZE, Image.Resampling.BOX)


class Bed:
    """Draws in bed millimetres from the top left, exactly on the 4 px per mm grid."""
    def __init__(self):
        self.image = Image.new("L", SIZE, PAPER)
        self.pen = ImageDraw.Draw(self.image)

    def box(self, x0, y0, x1, y1, shade=INK):
        self.pen.rectangle((round(x0*PX), round(y0*PX), round(x1*PX)-1, round(y1*PX)-1), fill=shade)

    def line(self, x0, y0, x1, y1, width=.5, shade=INK):
        """Horizontal or vertical, with its middle exactly on the given position."""
        h = width/2
        if y0 == y1:
            self.box(x0, y0-h, x1, y0+h, shade)
        else:
            self.box(x0-h, y0, x0+h, y1, shade)

    def cross(self, x, y, size):
        self.line(x-size/2, y, x+size/2, y)
        self.line(x, y-size/2, x, y+size/2)

    def text(self, x, y, words, mm, shade=INK):
        self.pen.text((x*PX, y*PX), words, fill=shade, font=ImageFont.load_default(mm*PX), anchor="mm")

    def tag(self, tag, x, y, size):
        for shade, corners in cells(tag, x, y, size):
            self.box(*corners[0], *corners[2], shade)


def fiducials(width, height, feature):
    """Bed positions of LightBurn's crosshairs 1 to 4: top left, top right, bottom right, bottom left.

    The pattern is centred on the bed. Its size counts to the outside of the features, so a
    crosshair sits half a feature inside. Seen in alignments LightBurn 2.1 stored.
    """
    x, y = (width-feature)/2, (height-feature)/2
    mx, my = BED[0]/2, BED[1]/2
    return [(mx-x, my-y), (mx+x, my-y), (mx+x, my+y), (mx-x, my+y)]


def align_view(width=400, height=240, feature=20, numbers="1234"):
    """Crosshairs, numbers and tags. `numbers` are those at top left, top right, bottom right, bottom left."""
    bed = Bed()
    for corner, (x, y) in enumerate(fiducials(width, height, feature)):
        dx = 1.5*feature*(1 if x < BED[0]/2 else -1)       # towards the middle
        dy = 1.5*feature*(1 if y < BED[1]/2 else -1)
        bed.cross(x, y, feature)
        bed.text(x+dx, y, numbers[corner], feature*.8)
        bed.tag(260+2*corner, x, y+dy, feature)
        bed.tag(261+2*corner, x+dx, y+dy, feature)
    return bed.image


def check_view():
    """Lines every 50 mm with their positions, and a rectangle at X100-200 Y50-110."""
    bed = Bed()
    for x in range(50, BED[0], 50):
        bed.line(x, 0, x, BED[1], .5, 150)
        bed.text(x, 5, str(x), 6)
    for y in range(50, BED[1], 50):
        bed.line(0, y, BED[0], y, .5, 150)
        bed.text(8, y, str(y), 6)
    for x, y in ((100, 50), (100, 110)):
        bed.line(x, y, x+100, y, 1)
    for x in (100, 200):
        bed.line(x, 50, x, 110, 1)
    bed.text(150, 72, "X 100-200", 9)
    bed.text(150, 88, "Y 50-110", 9)
    bed.text(75, 30, "TOP LEFT", 8)
    bed.text(425, 260, "BOTTOM RIGHT", 8)
    for x in (20, 470):
        for y in (20, 270):
            bed.cross(x, y, 10)
    return bed.image


class Feed(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port=PORT, photo=None, **target):
        self.target, self.photo = target, photo
        self.names = ["check", "align", *LENS] + (["photo"] if photo else [])
        self.showing = "check"
        self.picture = lru_cache(maxsize=None)(self._picture)
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"

    def _picture(self, name):
        if name == "photo":
            return self.photo
        image = (align_view(**self.target) if name == "align" else
                 check_view() if name == "check" else lens_view(name))
        out = BytesIO()
        image.convert("RGB").save(out, "JPEG", quality=95, subsampling=0)
        return out.getvalue()

    def show(self, name):
        if name not in self.names:
            raise ValueError("Choose one of: " + ", ".join(self.names))
        self.picture(name)                       # drawn before LightBurn can ask for it
        self.showing = name


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data, kind="text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        feed = self.server
        if self.headers.get("Host") != feed.host or self.path != "/snapshot.jpg":
            return self.reply(404, b"Use /snapshot.jpg\n")
        self.reply(200, feed.picture(feed.showing), "image/jpeg")

    def do_POST(self):
        feed = self.server
        if self.headers.get("Host") != feed.host or self.headers.get("Origin"):
            return self.reply(403, b"Refused\n")
        try:
            feed.show(self.path.removeprefix("/show/"))
        except ValueError as exc:
            return self.reply(400, f"{exc}\n".encode())
        self.reply(200, f"Showing {feed.showing}\n".encode())


def ask(name, port):
    link = HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        link.request("POST", "/show/"+name)
        reply = link.getresponse()
        return reply.status == 200, reply.read().decode().strip()
    except OSError:
        return False, "The picture server is not running."
    finally:
        link.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--show", metavar="NAME", help="change the picture of the running server")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--width", type=float, default=400, help="Pattern Width in the wizard, mm")
    parser.add_argument("--height", type=float, default=240, help="Pattern Height in the wizard, mm")
    parser.add_argument("--feature", type=float, default=20, help="Feature Width in the wizard, mm")
    parser.add_argument("--numbers", default="1234",
                        help="crosshair numbers at top left, top right, bottom right, bottom left")
    parser.add_argument("--photo", type=Path, help="a saved 1960 x 1160 JPEG of the bed")
    parser.add_argument("--save", type=Path, metavar="DIR", help="write the pictures there and exit")
    args = parser.parse_args(argv)
    if args.show:
        fine, text = ask(args.show, args.port)
        print(text)
        return 0 if fine else 1
    # Two features and a gap must fit between the corners, and whole pixels keep the target exact.
    if not (10 <= args.feature <= 40 and 5*args.feature <= args.width <= BED[0]
            and 5*args.feature <= args.height <= BED[1]):
        parser.error("The target must fit the bed and leave room between its features.")
    if any(round(v*PX, 6) % PX for v in (args.width, args.height, args.feature)):
        parser.error("Use whole millimetres.")
    if sorted(args.numbers) != list("1234"):
        parser.error("--numbers needs each of 1, 2, 3 and 4 once.")
    photo = None
    if args.photo:
        photo = args.photo.read_bytes()
        with Image.open(BytesIO(photo), formats=("JPEG",)) as image:
            if image.size != SIZE:
                parser.error("The photo must be the 1960 x 1160 editor picture.")
    feed = Feed(args.port if not args.save else 0, photo, width=args.width, height=args.height,
                feature=args.feature, numbers=args.numbers)
    if args.save:
        for name in feed.names:
            (args.save / f"{name}.jpg").write_bytes(feed.picture(name))
        feed.server_close()
        return 0
    spots = ", ".join(f"{n} at X{x:g} Y{y:g}" for n, (x, y) in
                      zip(args.numbers, fiducials(args.width, args.height, args.feature)))
    print(f"http://{feed.host}/snapshot.jpg\nPictures: {', '.join(feed.names)}\n"
          f"Wizard: Feature Width {args.feature:g}, Pattern Width {args.width:g}, "
          f"Pattern Height {args.height:g}\nCrosshairs: {spots}\nCtrl-C stops.", flush=True)
    try:
        feed.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        feed.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
