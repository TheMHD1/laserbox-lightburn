from contextlib import redirect_stderr
from importlib import invalidate_caches
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest

from laserbox.shop.web import load


class ShopRoutesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = "shop_fixture_" + Path(folder.name).name.replace("-", "_").lower()
        self.folder = Path(folder.name) / self.package
        self.folder.mkdir()
        (self.folder / "__init__.py").write_text("")
        sys.path.insert(0, folder.name)
        self.addCleanup(sys.path.remove, folder.name)

    def load(self, **files):
        for name, text in files.items():
            (self.folder / (name + ".py")).write_text(text)
        invalidate_caches()
        self.said = StringIO()
        with redirect_stderr(self.said):
            return load(self.folder, self.package)

    def test_a_broken_tool_does_not_hide_the_others(self):
        good = "ROUTES = {'%s/go': lambda app, params: {'tool': '%s'}}\n"
        routes, broken = self.load(web_a=good % ("a", "a"), web_b="def broken(:\n", web_c="import not_there\n",
                                   web_d="raise RuntimeError('no')\n", web_e="", web_f=good % ("f", "f"))
        self.assertEqual(sorted(routes), ["a/go", "f/go"])
        self.assertEqual(routes["f/go"](None, {}), {"tool": "f"})
        self.assertEqual(sorted(broken), ["web_b", "web_c", "web_d", "web_e"])
        self.assertIn("web_c was left out", self.said.getvalue())

    def test_two_tools_cannot_share_a_route(self):
        same = "ROUTES = {'a/go': lambda app, params: {'tool': %d}, 'b%d/go': None}\n"
        routes, broken = self.load(web_a=same % (1, 1), web_b=same % (2, 2))
        self.assertEqual(routes["a/go"](None, {}), {"tool": 1})
        self.assertNotIn("b2/go", routes)
        self.assertIn("a/go", broken["web_b"])

    def test_no_tools_is_an_empty_table(self):
        self.assertEqual(self.load(), ({}, {}))


if __name__ == "__main__":
    unittest.main()
