"""An app installed straight into LiveContainer: a source's by its link, the
imported IPA from siboot's own address, which LiveContainer (played here)
downloads.

    python3 -I tests/test_livecontainer.py"""

import os
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
import standins  # noqa: E402
from siboot import app as app_mod, share, sources, state, web  # noqa: E402

URL = "https://example.com/Player 3.2.ipa?a=1&b=2"


class Case(unittest.TestCase):
    def setUp(self):
        helpers.rmtree(state.home())
        self.siboot = app_mod.App()
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        self.web = web.Web(self.siboot, port, "k" * 32, lambda: None)
        self.web.start()
        self.addCleanup(self.web.stop)
        self.opened, self.opens = [], True
        self.siboot.open_app = lambda url: self.opened.append(url) or self.opens

    def ended(self, **args):
        """How the task the page's tap starts ends."""
        self.assertTrue(web.action(self.siboot, dict(args, action="into_livecontainer"), self.web)["ok"])
        end = time.monotonic() + 8
        while time.monotonic() < end:
            task = self.siboot.snapshot()["task"]
            if not task["running"]:
                return task["error"] or task["result"]
            time.sleep(.01)
        self.fail("it went on")

    def given(self):
        """The IPA's address in the link LiveContainer was opened with."""
        end = time.monotonic() + 5
        while not self.opened and time.monotonic() < end:
            time.sleep(.01)
        link = urllib.parse.urlsplit(self.opened[-1])
        self.assertEqual((link.scheme, link.netloc), ("livecontainer", "install"))
        return dict(urllib.parse.parse_qsl(link.query))["url"]


class FromASource(Case):
    def setUp(self):
        super().setUp()
        self.siboot.i["catalog"] = sources.parse_source({"name": "S", "apps": [{
            "name": "Player", "bundleIdentifier": "p", "versions": [
                {"version": "3.2", "downloadURL": URL}, {"version": "3.1", "downloadURL": "https://example.com/1.ipa",
                                                        "minOSVersion": "99.0"}]}]}, {"name": "S", "url": "https://s"})[1]

    def test_livecontainer_downloads_it_itself(self):
        with mock.patch.dict(os.environ, {"SIBOOT_IOS": "27.3"}):
            self.assertEqual(self.ended(key="p", url=URL), "LiveContainer downloads and installs Player 3.2.")
            self.assertEqual(self.given(), URL)
            self.assertIn("needs iOS 99.0", self.ended(key="p", url="https://example.com/1.ipa"))
            self.assertEqual(self.ended(key="p", url="https://elsewhere/x.ipa"), "That version is no longer listed.")
            self.assertEqual(len(self.opened), 1)
            self.opens = False
            self.assertIn("LiveContainer didn't open.", self.ended(key="p", url=URL))


class Imported(Case):
    def setUp(self):
        super().setUp()
        self.path = standins.ipa("org.example.player", "Player", "3.2")
        self.siboot.set_custom(self.path)["name"] = "Player: 100% / é"

    def test_it_is_handed_over_whole(self):
        got = {}

        def livecontainer():
            url = self.given()
            self.assertTrue(url.startswith("http://127.0.0.1:%d/share/" % self.web.port), url)
            self.assertNotIn("k" * 32, url, "not the page's key")
            got["url"] = url
            with urllib.request.urlopen(url, timeout=5) as r:
                got["name"], got["data"] = urllib.parse.unquote(url.rsplit("/", 1)[1]), r.read()
        t = threading.Thread(target=livecontainer, daemon=True)
        t.start()
        self.assertEqual(self.ended(), "LiveContainer has Player: 100% / é and installs it now.")
        t.join(5)
        with open(self.path, "rb") as f:
            self.assertEqual(got["data"], f.read())
        self.assertEqual(got["name"], "Player_ 100_ _ é.ipa", "LiveContainer wants a name that ends in .ipa")
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(got["url"], timeout=5)
        self.assertEqual(e.exception.code, 404, "gone once LiveContainer has it")
        self.assertEqual(share.Share.open, {})

    def test_livecontainer_that_does_not_ask_or_stops(self):
        self.siboot.LC_ASKS = .3
        self.assertIn("LiveContainer didn't ask for the app.", self.ended())
        self.siboot.LC_ASKS, self.siboot.LC_READS = 5, .3
        self.opened.clear()

        def leaves():
            url = urllib.parse.urlsplit(self.given())
            with socket.create_connection(("127.0.0.1", url.port)) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                s.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (url.path, url.netloc)).encode())
                s.recv(100)
        with mock.patch.object(share, "PIECE", 512), \
                mock.patch.object(share.Share, "whole", property(lambda s: False, lambda s, v: None), create=True):
            threading.Thread(target=leaves, daemon=True).start()
            self.assertEqual(self.ended(), "LiveContainer stopped reading the app. Try again.")
        self.assertEqual(share.Share.open, {})

    def test_cancelled(self):
        threading.Thread(target=lambda: (self.given(), self.siboot.cancel_task()), daemon=True).start()
        self.assertEqual(self.ended(), "Cancelled.")
        with self.siboot.busy_lock:         # its thread ends a moment later
            self.assertEqual(share.Share.open, {})

    def test_only_what_is_shared_is_served(self):
        for path, host in (("/share/%s/x" % ("0" * 32), None), ("/share/", None), ("/share", None)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.web.port, path), timeout=5)
            self.assertEqual(e.exception.code, 404)
        file = share.Share(self.path, "a b.ipa")
        self.addCleanup(file.close)
        request = urllib.request.Request(file.url(), headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(e.exception.code, 403, "a web page's own name for this address (DNS rebinding)")

    def test_with_no_ipa(self):
        self.siboot.i["custom"] = None
        self.assertEqual(self.ended(), "Choose an IPA first.")


if __name__ == "__main__":
    unittest.main()
