"""siboot's links (links.py): what they stand for, `siboot open` with a siboot
that runs or without one, what the page is told; and the Home Screen icons that
are made of them (home.py, png.py).

    python3 -I tests/test_links.py"""

import base64
import contextlib
import io
import os
import plistlib
import socket
import struct
import sys
import threading
import time
import unittest
import urllib.parse
import urllib.request
import zlib
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
import standins  # noqa: E402
from siboot import app as app_mod, ashell, home, links, main, png, share, sources, state, web  # noqa: E402

SOURCE = "https://x.y/s.json?a=1&b=é"
b64 = lambda text: base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class Links(unittest.TestCase):
    def test_what_they_stand_for(self):
        link = lambda **k: dict({"kind": "", "url": "", "app": "", "error": ""}, **k)
        for words, means in (
                (["source", "https://x.y/s.json"], link(kind="source", url="https://x.y/s.json")),
                (["source." + b64(SOURCE)], link(kind="source", url=SOURCE)),
                (["ipa", "https://x.y/a b.ipa".replace(" ", "%20")], link(kind="ipa", url="https://x.y/a%20b.ipa")),
                (["app", "com.a.b"], link(kind="app", app="com.a.b")),
                (["sourceapp." + b64("https://x.y/s.json") + "." + b64("com.a.b")],
                 link(kind="sourceapp", url="https://x.y/s.json", app="com.a.b")),
                (["jit", "com.a.b.TEAM123456"], link(kind="jit", app="com.a.b.TEAM123456")),
                (["lcjit", "com.a.b", ""], link(kind="lcjit", app="com.a.b"))):
            self.assertEqual(links.read(words), means, words)
        for words, why in (
                ([], "doesn't know this kind"), (["nothing"], "doesn't know this kind"), (["source"], "doesn't know this kind"),
                (["source", "https://a", "https://b"], "doesn't know this kind"), (["app", "a" * 5000], "doesn't know this kind"),
                (["source", "http://x.y/s.json"], "https://"), (["ipa", "file:///etc/passwd"], "https://"),
                (["ipa", "https://me:pw@x.y/a.ipa"], "https://"), (["ipa", "https://x.y:0/a.ipa"], "https://"),
                (["source", "https://x.y/a b"], "https://"), (["source", "https://[bad"], "https://"),
                (["app", "a b; rm -rf"], "bundle ID"), (["source.%%%"], "damaged"), (["source." + b64("é")[:-1]], "damaged")):
            got = links.read(words)
            self.assertIn(why, got["error"], words)
            self.assertEqual((got["kind"], got["url"], got["app"]), ("", "", ""), words)

    def test_an_address_a_shell_is_opened_with(self):
        for url, words in (("ashell://siboot%20open%20app%20a.b", ["app", "a.b"]), ("ashellmini:siboot%20open%20app%20a.b", ["app", "a.b"]),
                           ("ASHELLPLUS://siboot%20open%20source%20'https%3A%2F%2Fx.y%2F%3Fa%26b'", ["source", "https://x.y/?a&b"]),
                           ("ashell://siboot", []), ("ashell://siboot%20refresh", None), ("ashell://ls", None), ("ashell:", None),
                           ("ashell://siboot%20open%20'", None), ("https://siboot%20open", None), ("", None)):
            self.assertEqual(links.from_url(url), words, url)
        for words in (("open", "jit", "com.a-b.C"), ("open", "source", SOURCE.replace("'", ""))):
            self.assertEqual(links.from_url(links.address(*words)), list(words[1:]) if "&" not in words[2] else links.from_url(
                links.address(*words)))

    def test_the_pages_own_link(self):
        """web.html's `linkTo`, in Python: what it copies is read here."""
        self.assertEqual(links.read(links.from_url("ashell://siboot%20open%20source." + b64(SOURCE)))["url"], SOURCE)


class Opened(unittest.TestCase):
    """What the page is told of a link."""

    def setUp(self):
        helpers.rmtree(state.home())
        self.siboot = app_mod.App()
        self.siboot.refresh_catalog = lambda said=None: None
        self.siboot.i["catalog"] = sources.parse_source({"name": "S", "apps": [{"name": "Player", "bundleIdentifier": "a.b", "versions": [
            {"version": "1.0", "downloadURL": "https://x.y/1.ipa"}]}]}, {"name": "S", "url": "https://x.y/s.json"})[1]

    def opened(self, *words):
        self.assertTrue(web.action(self.siboot, {"action": "link", "words": list(words)}, None)["ok"])
        return self.siboot.snapshot()["link"]

    def test_what_is_known_of_it(self):
        self.assertIsNone(self.siboot.snapshot()["link"])
        link = self.opened("sourceapp", "https://x.y/s.json", "a.b")
        self.assertEqual((link["kind"], link["have"], link["key"]), ("sourceapp", False, "a.b"))
        web.action(self.siboot, {"action": "add_source", "url": link["url"]}, None)
        self.assertTrue(self.siboot.snapshot()["link"]["have"])
        self.assertEqual(self.opened("sourceapp", "https://other/s.json", "a.b")["key"], "", "another source's")
        self.assertEqual((self.opened("app", "a.b")["key"], self.opened("app", "c.d")["key"]), ("a.b", ""))
        last = self.opened("nonsense")
        self.assertIn("doesn't know", last["error"])
        web.action(self.siboot, {"action": "link_done", "id": last["id"] - 1}, None)
        self.assertEqual(self.siboot.snapshot()["link"]["id"], last["id"], "an earlier one's answer")
        web.action(self.siboot, {"action": "link_done", "id": last["id"]}, None)
        self.assertIsNone(self.siboot.snapshot()["link"])

    def test_a_source_thats_off_is_turned_on(self):
        web.action(self.siboot, {"action": "add_source", "url": "https://x.y/s.json"}, None)
        web.action(self.siboot, {"action": "set_source", "url": "https://x.y/s.json", "off": True}, None)
        self.assertFalse(self.opened("source", "https://x.y/s.json")["have"])
        self.assertTrue(web.action(self.siboot, {"action": "add_source", "url": "https://x.y/s.json"}, None)["ok"])
        self.assertTrue(self.siboot.snapshot()["link"]["have"])

    def test_jit_starts_at_once(self):
        ran = []
        self.siboot.enable_jit = lambda bundle_id, name, script=None: ran.append((bundle_id, name))
        self.siboot.enable_jit_lc = lambda bundle_id, script=None: ran.append(("lc", bundle_id))
        for kind, want in (("jit", ("a.b", "a.b")), ("lcjit", ("lc", "a.b"))):
            link = self.opened(kind, "a.b")
            self.assertEqual((link["kind"], link["error"]), (kind, ""))
            end = time.monotonic() + 3
            while self.siboot.busy_lock.locked() and time.monotonic() < end:
                time.sleep(.01)
            self.assertEqual(ran.pop(), want)
        with self.siboot.busy_lock:
            self.assertEqual(self.opened("jit", "a.b")["error"], app_mod.BUSY)


class Command(unittest.TestCase):
    def setUp(self):
        for name, value in (("show_page", lambda url: self.shown.append(url)), ("serve", self.serve)):
            p = mock.patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.shown, self.served = [], []

    def serve(self, saved, restarted, kept, page="", steps=None):
        self.served.append((saved, steps))
        return 0

    def test_with_a_siboot_that_runs_and_without(self):
        asked = []

        class There:
            url, answers = lambda s: "http://127.0.0.1:1/k/", lambda s: s.up
            ask = lambda s, path, body: asked.append((path, body))
        there = There()
        want = ("api/action", {"action": "link", "words": ["app", "a.b"]})
        with mock.patch.object(main.Running, "load", lambda: there), contextlib.redirect_stdout(io.StringIO()):
            there.up = True
            self.assertEqual(main.main(["open", "app", "a.b"]), 0)
            self.assertEqual((asked, self.shown, self.served), ([want], [there.url()], []))
            there.up = False
            asked.clear()
            self.assertEqual(main.main(["open", "app", "a.b"]), 0)
            self.served[0][1](there)
            self.assertEqual((asked, len(self.served)), ([want], 1), "the siboot it starts gets it")


# --- icons -------------------------------------------------------------------------

def made(width, height, pixels, kind=6, filters=(0,), apple=False):
    """A PNG of RGBA `pixels`, its rows filtered in turn by `filters`."""
    n = {2: 3, 6: 4}[kind]
    rows, prior = b"", bytes(width * n)
    for y in range(height):
        row = b"".join(bytes((p[2], p[1], p[0]) if apple else p[:3]) + bytes(p[3:4] if n == 4 else ()) for p in
                       pixels[y * width:(y + 1) * width])
        f, out = filters[y % len(filters)], bytearray()
        for i, v in enumerate(row):
            a, b, c = row[i - n] if i >= n else 0, prior[i], prior[i - n] if i >= n else 0
            near = min((a, b, c), key=lambda x: (abs(a + b - c - x), (a, b, c).index(x)))
            out.append((v - (0, a, b, (a + b) // 2, near)[f]) & 255)
        rows, prior = rows + bytes([f]) + out, row
    if apple:
        z = zlib.compressobj(9, zlib.DEFLATED, -15)
        packed = z.compress(rows) + z.flush()
    else:
        packed = zlib.compress(rows)
    chunk = lambda name, body: struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
    return png.SIGNATURE + (chunk(b"CgBI", b"\x50\0\x20\2") if apple else b"") + chunk(b"IHDR", struct.pack(
        ">IIBBBBB", width, height, 8, kind, 0, 0, 0)) + chunk(b"IDAT", packed) + chunk(b"IEND", b"")


class Icons(unittest.TestCase):
    def test_png_both_ways(self):
        pixels = [((x * 9) & 255, (y * 31 + x) & 255, (x * y) & 255, 255) for y in range(10) for x in range(12)]
        plain = b"".join(bytes(p) for p in pixels)
        for kind in (2, 6):
            for filters in ((0,), (1,), (2,), (3,), (4,), (0, 1, 2, 3, 4)):
                for apple in (False, True):
                    self.assertEqual(png.decode(made(12, 10, pixels, kind, filters, apple)), (12, 10, plain), (kind, filters, apple))
        rgb = b"".join(bytes(p[:3]) for p in pixels)
        self.assertEqual(png.decode(png.encode(12, 10, rgb))[2], plain)
        good = made(12, 10, pixels)
        for bad in (b"", b"GIF89a", good[:40], good[:-30], good.replace(b"IHDR", b"XXXX"), png.SIGNATURE,
                    good[:24] + bytes([16]) + good[25:]):
            with self.assertRaises(ValueError):
                png.decode(bad)

    def test_see_through_corners_get_their_rows_color(self):
        clear, red, half = (0, 0, 0, 0), (200, 0, 0, 255), (200, 0, 0, 128)
        rows = [[clear] * 4, [clear, red, red, clear], [half, red, half, red]]
        rgb = png.filled(4, 3, b"".join(bytes(p) for row in rows for p in row))
        at = lambda x, y: tuple(rgb[(y * 4 + x) * 3:][:3])
        self.assertEqual([at(0, 0), at(0, 1), at(3, 1), at(0, 2)], [(200, 0, 0)] * 4)
        self.assertEqual(at(2, 2), (227, 127, 127), "inside, white shows through")

    def test_the_badge(self):
        blue = png.encode(60, 60, bytes((0, 0, 90)) * 3600)
        width, height, rgba = png.decode(home.icon(blue, "FF0000"))
        self.assertEqual((width, height), (180, 180))
        at = lambda x, y: tuple(rgba[(y * 180 + x) * 4:][:3])
        self.assertEqual((at(10, 10), at(90, 170), at(140, 10)), ((0, 0, 90), (0, 0, 90), (255, 255, 255)))
        self.assertEqual(at(140, 40), (255, 0, 0), "the bolt")

    def test_a_profile(self):
        for app, scheme in (("a-Shell", "ashellplus"), ("a-Shell-mini", "ashellmini")):
            with mock.patch.dict(os.environ, {"APPNAME": app}):
                d = plistlib.loads(home.profile("Play & Go", "a.b.TEAM", False, b"PNG"))
            clip, = d["PayloadContent"]
            self.assertEqual((clip["PayloadType"], clip["Label"], clip["Icon"]), ("com.apple.webClip.managed", "Play & Go", b"PNG"))
            self.assertEqual(clip["URL"], scheme + "://siboot%20open%20jit%20a.b.TEAM")
            self.assertEqual(links.read(links.from_url(clip["URL"]))["app"], "a.b.TEAM")
        again, other = (plistlib.loads(home.profile("X", i, lc, None)) for i, lc in (("a.b.TEAM", False), ("a.b.TEAM", True)))
        self.assertEqual((again["PayloadIdentifier"], again["PayloadUUID"]), (d["PayloadIdentifier"], d["PayloadUUID"]), "it replaces it")
        self.assertNotEqual(other["PayloadUUID"], again["PayloadUUID"])
        self.assertNotIn("Icon", other["PayloadContent"][0])
        self.assertIn("lcjit", other["PayloadContent"][0]["URL"])
        self.assertEqual((home.file_name("A/B: c"), home.file_name("...")), ("A_B_ c.mobileconfig", "App.mobileconfig"))


class HomeScreen(unittest.TestCase):
    def setUp(self):
        self.world = standins.World(self)
        self.siboot = self.world.siboot
        self.siboot.i["device"]["reach"] = app_mod.DIRECT
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        server = web.Web(self.siboot, port, "k" * 32, lambda: None)
        server.start()
        self.addCleanup(server.stop)
        self.got = []
        self.siboot.open_app = lambda url: threading.Thread(target=self.safari, args=(url,), daemon=True).start() or True
        self.asks = 2

    def safari(self, url):
        for _ in range(self.asks):
            with urllib.request.urlopen(url, timeout=5) as r:
                self.got.append((r.headers["Content-Type"], urllib.parse.unquote(url.rsplit("/", 1)[1]), r.read()))
            time.sleep(.3)

    def ended(self, **args):
        self.assertTrue(web.action(self.siboot, dict(args, action="home_icon"), None)["ok"])
        end = time.monotonic() + 8
        while time.monotonic() < end:
            task = self.siboot.snapshot()["task"]
            if not task["running"]:
                return task["error"] or task["result"]
            time.sleep(.01)
        self.fail("it went on")

    def clip(self):
        return plistlib.loads(self.got[-1][2])["PayloadContent"][0]

    def test_safari_gets_the_profile(self):
        self.world.iphone.icons["a.b"] = png.encode(60, 60, bytes((9, 120, 9)) * 3600)
        self.assertEqual(self.ended(bundle_id="a.b", name="Player", lc=False),
                         "Safari has the profile. In Settings, tap Profile Downloaded, then Install.")
        self.assertEqual([g[:2] for g in self.got], [("application/x-apple-aspen-config", "Player.mobileconfig")] * 2)
        self.assertEqual(png.decode(self.clip()["Icon"])[2][:3], bytes((9, 120, 9)))
        self.assertEqual((share.Share.open, os.path.exists(state.path("home.mobileconfig"))), ({}, False))

    def test_an_app_with_no_icon_gets_siboots(self):
        for broken in (b"", b"not a PNG"):
            self.world.iphone.icons["a.b"] = broken
            self.ended(bundle_id="a.b", name="Player", lc=False)
            self.assertEqual("Icon" in self.clip(), broken == b"", "one that can't be read leaves iOS's own")

    def test_safari_that_does_not_ask(self):
        self.asks, self.siboot.SAFARI_ASKS = 0, .3
        self.assertEqual(self.ended(bundle_id="a.b", name="Player", lc=False),
                         "Safari didn't take the profile. Try again, and tap Allow when Safari asks.")
        self.siboot.open_app = lambda url: False
        self.assertEqual(self.ended(bundle_id="a.b", name="Player", lc=False), "Safari didn't open.")
        self.assertEqual(share.Share.open, {})


if __name__ == "__main__":
    unittest.main()
