"""Pictures for LightBurn's camera wizards. Loopback only, no LightBurn and no machine."""
from http.client import HTTPConnection
from io import BytesIO
import threading
import unittest

try:
    from PIL import Image
except ImportError:
    raise unittest.SkipTest("Pillow is not installed")

from laserbox.tools import lightburn_camera_feed as feed


def read_tag(image, x, y, size):
    """The code printed at a bed position, read cell by cell, or None without a black border."""
    step = size/8
    def white(i, j):
        return image.getpixel((round((x-size/2+(i+.5)*step)*4), round((y-size/2+(j+.5)*step)*4))) > 127
    if any(white(i, j) for i in range(8) for j in range(8) if i in (0, 7) or j in (0, 7)):
        return None
    code = 0
    for j in range(1, 7):
        for i in range(1, 7):
            code = code*2+white(i, j)
    return code


class PictureTests(unittest.TestCase):
    def test_tags_are_all_there_and_different(self):
        self.assertEqual(62, len(feed.TAGS))
        self.assertEqual(62, len(set(feed.TAGS.values())))
        self.assertTrue(all(0 < c < 1 << 36 for c in feed.TAGS.values()))

    def test_target_sits_where_the_wizard_puts_it(self):
        self.assertEqual([(55, 35), (435, 35), (435, 255), (55, 255)], feed.fiducials(400, 240, 20))
        image = feed.align_view()
        self.assertEqual(feed.SIZE, image.size)
        for x, y in feed.fiducials(400, 240, 20):
            # Two pixel wide lines, so the crossing is on the pixel edge at 4 px per mm.
            dark = {image.getpixel((x*4+dx, y*4+20)) < 100 for dx in (-1, 0)}
            pale = {image.getpixel((x*4+dx, y*4+20)) > 200 for dx in (-2, 1)}
            self.assertEqual(({True}, {True}), (dark, pale))
        for tag, x, y in ((260, 55, 65), (261, 85, 65), (262, 435, 65), (263, 405, 65),
                          (264, 435, 225), (265, 405, 225), (266, 55, 225), (267, 85, 225)):
            self.assertEqual(feed.TAGS[tag], read_tag(image, x, y, 20))

    def test_check_picture_is_not_symmetrical(self):
        image = feed.check_view()
        self.assertLess(image.getpixel((400, 300)), 100)         # X100 Y75, edge of the rectangle
        for x, y in ((1960-400, 300), (400, 1160-300), (1560, 860)):
            self.assertGreater(image.getpixel((x, y)), 100)

    def test_lens_pictures_stay_inside_their_boxes(self):
        for name, ((cx, cy), _, share) in feed.LENS.items():
            image = feed.lens_view(name)
            self.assertEqual(feed.SIZE, image.size)
            x0, y0, x1, y1 = image.point(lambda v: 255 if v > 150 else 0).getbbox()
            w, h = feed.SIZE[0]*share, feed.SIZE[1]*share
            self.assertGreaterEqual(x0, cx*feed.SIZE[0]-w/2)
            self.assertLessEqual(x1, cx*feed.SIZE[0]+w/2)
            self.assertGreaterEqual(y0, cy*feed.SIZE[1]-h/2)
            self.assertLessEqual(y1, cy*feed.SIZE[1]+h/2)
            self.assertGreater(max((x1-x0)/w, (y1-y0)/h), .9)    # and fill them


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = feed.Feed(0, photo=b"saved")
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port

    def call(self, method, path, **headers):
        link = HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(link.close)
        link.request(method, path, headers=headers)
        reply = link.getresponse()
        return reply.status, reply.read()

    def test_picture_changes_only_when_asked(self):
        first = self.call("GET", "/snapshot.jpg")
        self.assertEqual(200, first[0])
        with Image.open(BytesIO(first[1])) as image:
            self.assertEqual(("JPEG", feed.SIZE), (image.format, image.size))
        self.assertEqual(first, self.call("GET", "/snapshot.jpg"))
        self.assertEqual((True, "Showing align"), feed.ask("align", self.port))
        self.assertNotEqual(first, self.call("GET", "/snapshot.jpg"))
        self.assertFalse(feed.ask("nonsense", self.port)[0])
        self.assertEqual("align", self.server.showing)
        self.assertTrue(feed.ask("photo", self.port)[0])
        self.assertEqual((200, b"saved"), self.call("GET", "/snapshot.jpg"))

    def test_only_this_mac_and_no_web_pages(self):
        self.assertEqual("127.0.0.1", self.server.server_address[0])
        self.assertEqual(404, self.call("GET", "/snapshot.jpg", Host="example.com")[0])
        self.assertEqual(404, self.call("GET", "/show/align")[0])
        self.assertEqual(403, self.call("POST", "/show/align", Origin="http://example.com")[0])
        self.assertEqual("check", self.server.showing)


if __name__ == "__main__":
    unittest.main()
