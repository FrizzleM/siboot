"""Downloads, over real HTTP: how far one is when the server doesn't say its
size, a Cancel that ends it at once even when the server went quiet, nothing
left behind, the last imported IPA kept when the new file isn't an app, and
the developer disk image's (SideInstaller 2.7.0's fixes).

    python3 -I tests/test_downloads.py"""

import hashlib
import json
import os
import plistlib
import re
import socket
import sys
import threading
import time
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import macho, make_ipa, rmtree, scratch  # noqa: E402
from siboot import app as app_mod, catalog, http, sources, state  # noqa: E402
from siboot.device import jit  # noqa: E402

MB = 1000000


def ipa(bid="com.example.app", minimum=None):
    """An app of a little over 2 MB, as an IPA's bytes."""
    info = {"CFBundleIdentifier": bid, "CFBundleExecutable": "A", "CFBundleName": bid.rsplit(".", 1)[-1],
            "CFBundleShortVersionString": "1.0"}
    if minimum:
        info["MinimumOSVersion"] = minimum
    path = os.path.join(scratch("ipa"), "a.ipa")
    make_ipa(path, [("Payload/A.app/Info.plist", plistlib.dumps(info), 0o644),
                    ("Payload/A.app/A", macho(0x8000), 0o755),
                    ("Payload/A.app/random.bin", os.urandom(2 * MB), 0o644)])
    with open(path, "rb") as f:
        return f.read()


class Server:
    """A web server that says a file's size or not ("sized", "unsized"), goes
    quiet halfway ("quiet") or hangs up there ("cut"). "ranges": it sends the
    parts asked for, a third of the file at most each time. `redirects`:
    {path: where to}; `tag`: the ETag; `refuse`: a path's next answers, their
    status lines and headers."""

    def __init__(self):
        self.files, self.asked, self.redirects, self.tag, self.refuse = {}, [], {}, b"", {}
        self.ranges = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.url = "http://127.0.0.1:%d" % self.sock.getsockname()[1]
        self.halfway, self.gone = threading.Event(), threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.answer, args=(conn,), daemon=True).start()

    def answer(self, conn):
        with conn:
            head = b""
            while b"\r\n\r\n" not in head:
                piece = conn.recv(4096)
                if not piece:
                    return
                head += piece
            method, path = head.split(b" ", 2)[:2]
            self.asked.append((method.decode(), path.decode()))
            if self.refuse.get(path.decode()):
                conn.sendall(b"HTTP/1.1 %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n" %
                             self.refuse[path.decode()].pop(0))
                return
            if path.decode() in self.redirects:
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n" %
                             self.redirects[path.decode()].encode())
                return
            data, how = self.files.get(path.decode(), (None, ""))
            if how == "ranges":
                asked = re.search(rb"(?i)^range: bytes=(\d+)-", head, re.M)
                at = int(asked[1]) if asked else 0
                self.ranges.append(at)
                tag = self.tag and b"ETag: %s\r\n" % self.tag
                first = b"HTTP/1.1 206 Part\r\nContent-Range: bytes %d-%d/%d\r\n" % (at, len(data) - 1, len(data)) \
                    if asked else b"HTTP/1.1 200 OK\r\n"
                conn.sendall(first + tag + b"Content-Length: %d\r\nConnection: close\r\n\r\n" % (len(data) - at))
                try:
                    conn.sendall(data[at:at + len(data) // 3 + 1])
                except OSError:
                    pass        # the other end wanted another part, and hung up
                return
            if data is None:
                conn.sendall(b"HTTP/1.1 404 No\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            size = b"" if "unsized" in how else b"Content-Length: %d\r\n" % len(data)
            conn.sendall(b"HTTP/1.1 200 OK\r\n%sConnection: close\r\n\r\n" % size)
            if method == b"HEAD":
                return
            if how in ("quiet", "quiet unsized", "cut"):
                conn.sendall(data[:len(data) // 2])
                self.halfway.set()
                if how != "cut":
                    # Nothing more, until the other end hangs up.
                    try:
                        while conn.recv(4096):
                            pass
                    except OSError:
                        pass
                    self.gone.set()
                return
            conn.sendall(data)

    def close(self):
        self.sock.close()


class Local(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.dir = catalog.downloads_dir()
        rmtree(self.dir)
        os.makedirs(self.dir)

    def tearDown(self):
        self.server.close()

    def app(self, job):
        self.siboot = app_mod.App()
        self.said = []
        shown = self.siboot.progress

        def progress(text, pct=None, stops=False):
            shown(text, pct)
            self.said.append((text, self.siboot.snapshot()["task"]["progress"]))

        self.siboot.progress = progress
        self.assertTrue(self.siboot.spawn_task("install", "Downloading", job))

    def ended(self, seconds=10):
        deadline = time.monotonic() + seconds
        while self.siboot.busy():
            self.assertLess(time.monotonic(), deadline, "siboot is still busy")
            time.sleep(0.01)
        return self.siboot.snapshot()["task"]

    def files(self):
        return sorted(os.listdir(self.dir))


class Downloads(Local):
    def test_how_far_in_words(self):
        self.assertEqual(catalog.amount(3 * MB, 48 * MB), "3 of 48 MB")
        self.assertEqual(catalog.amount(3 * MB, 0), "3 MB")
        self.assertEqual(catalog.amount(49 * MB, 48 * MB), "49 of 49 MB", "a server that said too little")

    def test_a_size_the_server_says_or_not(self):
        data = ipa()
        for how in ("sized", "unsized"):
            self.server.files["/a.ipa"] = data, how
            seen, dest = [], os.path.join(scratch("part"), "x.part")
            size, _ = catalog.fetch(self.server.url + "/a.ipa", dest, lambda *a: seen.append(a))
            total = len(data) if how == "sized" else 0
            self.assertEqual((size, seen[0], seen[-1]), (len(data), (0, total), (len(data), total)), how)
            self.assertEqual({t for _, t in seen}, {total}, how)
        # On the page: a percentage, or only how much has arrived.
        self.app(lambda a: a.custom_from_link(self.server.url + "/a.ipa"))
        self.assertEqual(self.ended()["error"], "")
        self.assertEqual(self.said[-1], ("Downloading 2 MB", None))
        self.server.files["/a.ipa"] = data, "sized"
        self.app(lambda a: a.custom_from_link(self.server.url + "/a.ipa"))
        self.assertEqual(self.ended()["result"], "app is ready to install.")
        self.assertEqual(self.said[-1], ("Downloading 2 of 2 MB", 100))
        self.assertEqual(self.files(), ["Custom.ipa"])

    def test_a_cancel_ends_a_quiet_download_at_once(self):
        """The server stops halfway: siboot was busy until its 20 minutes were over."""
        kept, checked = ipa("com.example.kept"), []
        self.server.files["/kept.ipa"] = kept, "sized"
        self.app(lambda a: a.custom_from_link(self.server.url + "/kept.ipa"))
        self.assertEqual(self.ended()["error"], "")
        for how in ("quiet", "quiet unsized"):
            self.server.files["/a.ipa"] = ipa(), how
            self.server.halfway.clear()
            self.server.gone.clear()
            with mock.patch.object(catalog, "is_zip", lambda path: checked.append(path)):
                self.assertTrue(self.siboot.spawn_task("install", "Downloading", lambda a: a.custom_from_link(
                    self.server.url + "/a.ipa")))
                self.assertTrue(self.server.halfway.wait(5))
                time.sleep(0.2)             # it has read all there is
                self.siboot.cancel_task()
                self.assertEqual(self.ended(2)["error"], "Cancelled.", how)
            self.assertTrue(self.server.gone.wait(2), "the connection is closed")
            # The last import stays, and nothing of the other one.
            self.assertEqual((self.files(), checked), (["Custom.ipa"], []), how)
        with open(os.path.join(self.dir, "Custom.ipa"), "rb") as f:
            self.assertEqual(f.read(), kept)
        self.assertEqual(self.siboot.snapshot()["custom"]["bundle_id"], "com.example.kept")

    def test_only_downloads_are_hung_up_on(self):
        """An answer of Apple's may be the only copy of what it made."""
        self.server.files["/a"] = b"x" * 100, "quiet"
        r = http.Client(timeout=5).get(self.server.url + "/a")
        http.hang_up(threading.get_ident())
        self.assertEqual(r.chunk(), b"x" * 50)
        r.stoppable()
        self.assertIn(threading.get_ident(), http._reading)
        http.hang_up(threading.get_ident())
        self.assertEqual(r.chunk(), b"")
        self.assertNotIn(threading.get_ident(), http._reading)
        http.hang_up(None)

    def test_a_download_cut_short_leaves_nothing(self):
        self.server.files["/a.ipa"] = ipa(), "cut"
        with mock.patch.object(catalog, "PAUSES", (0, 0, 0)), self.assertRaises(catalog.CatalogError) as e:
            catalog.fetch(self.server.url + "/a.ipa", os.path.join(self.dir, "x.part"), lambda d, t: None)
        self.assertRegex(str(e.exception), r"The download stopped at \d+ of \d+ bytes")
        self.assertEqual(self.files(), [])
        # This server only knows how to start over, which never gets any further.
        self.assertEqual(len(self.server.asked), 5)

    def resume(self, progress=lambda d, t: None):
        """/start through a redirect to /storage: (size, SHA-256), and the file."""
        dest = os.path.join(self.dir, "x.part")
        with mock.patch.object(catalog.time, "sleep", lambda s: None), mock.patch.object(catalog, "PAUSES", (0, 0, 0)), \
                mock.patch.object(catalog, "FIRST_PAUSES", (0, 0)), mock.patch.object(catalog.time, "monotonic", self.clock):
            got = catalog.fetch(self.server.url + "/start", dest, progress)
        with open(dest, "rb") as f:
            return got, f.read()

    def clock(self):
        self.now = getattr(self, "now", 0) + 10
        return self.now

    def test_a_download_goes_on_from_where_it_stopped(self):
        data = ipa()
        third = len(data) // 3 + 1
        self.server.redirects["/start"] = self.server.url + "/storage"
        self.server.files["/storage"], self.server.tag = (data, "ranges"), b'"one"'
        seen = []
        got, file = self.resume(lambda d, t: seen.append((d, t)))
        self.assertEqual((got, file == data), ((len(data), hashlib.sha256(data).hexdigest()), True))
        self.assertEqual(self.server.ranges, [0, third, 2 * third])
        self.assertEqual([p for _, p in self.server.asked], ["/start", "/storage", "/storage", "/storage"])
        self.assertEqual((seen, seen[-1]), (sorted(seen), (len(data), len(data))), "what's shown never goes back")

    def test_an_expired_storage_link_is_asked_for_again(self):
        data = ipa()
        self.server.redirects["/start"] = self.server.url + "/storage"
        self.server.files["/storage"] = data, "ranges"
        answer, asked = self.server.answer, []
        # Refused the second time the storage is asked.
        self.server.answer = lambda conn: (asked.append(1), self.server.refuse.update(
            {"/storage": [b"403 Expired"]} if len(asked) == 3 else {}), answer(conn))
        got, file = self.resume()
        self.assertEqual(file, data)
        self.assertEqual([p for _, p in self.server.asked], ["/start", "/storage", "/storage", "/start", "/storage",
                                                              "/storage"])

    def test_another_file_there_since_starts_over(self):
        old, new = ipa(), ipa()
        self.server.redirects["/start"] = self.server.url + "/storage"
        self.server.files["/storage"], self.server.tag = (old, "ranges"), b'"old"'
        swapped = []

        def progress(done, total):
            if done and not swapped:
                swapped.append(1)
                self.server.files["/storage"], self.server.tag = (new, "ranges"), b'"new"'

        got, file = self.resume(progress)
        self.assertTrue(file == new and got[1] == hashlib.sha256(new).hexdigest())
        self.assertEqual(self.server.ranges[2], 0)

    def test_which_refusals_are_asked_again(self):
        self.server.files["/start"] = ipa(), "sized"
        self.server.refuse["/start"] = [b"503 Busy", b"502 Busy"]
        self.resume()
        self.assertEqual(len(self.server.asked), 3)
        for refusal, times in ((b"404 No", 1), (b"503 Busy\r\nRetry-After: 60", 1), (b"500 Broken", 3)):
            self.server.asked.clear()
            self.server.refuse["/start"] = [refusal] * 9
            with self.assertRaises(catalog.CatalogError) as e:
                self.resume()
            self.assertIn("answered HTTP " + refusal[:3].decode(), str(e.exception))
            self.assertEqual((len(self.server.asked), self.files()), (times, []), refusal)

    def test_a_cancel_between_two_tries(self):
        self.server.files["/a.ipa"] = ipa(), "cut"
        self.app(lambda a: a.custom_from_link(self.server.url + "/a.ipa"))
        self.assertTrue(self.server.halfway.wait(5))
        time.sleep(0.3)
        self.siboot.cancel_task()
        self.assertEqual(self.ended(2)["error"], "Cancelled.")
        self.assertEqual(self.files(), [])

    def test_a_file_that_is_no_app_leaves_the_last_import(self):
        empty = os.path.join(scratch("zip"), "z.zip")
        with zipfile.ZipFile(empty, "w") as z:
            z.writestr("readme.txt", "no app here")
        with open(empty, "rb") as f:
            self.server.files["/zip"] = f.read(), "sized"
        self.server.files["/a.ipa"] = ipa("com.example.kept", minimum="18.0"), "sized"
        self.app(lambda a: a.custom_from_link(self.server.url + "/a.ipa"))
        self.ended()
        self.assertTrue(self.siboot.spawn_task("install", "t", lambda a: a.custom_from_link(self.server.url + "/zip")))
        self.assertEqual(self.ended()["error"], "This IPA has no app in Payload/.")
        self.assertEqual(self.files(), ["Custom.ipa"])
        custom = self.siboot.snapshot()["custom"]
        self.assertEqual((custom["bundle_id"], custom["minimum_os"], custom["path"]),
                         ("com.example.kept", "18.0", os.path.join(self.dir, "Custom.ipa")))
        self.assertEqual(os.path.getsize(custom["path"]), custom["size"])


IDENTITY = {"Info": {"Variant": "Research Developer Disk Image Cryptex"}, "Manifest": {
    key: {"Info": {"Path": "%d.bin" % i}} for i, key in enumerate(jit.PAYLOADS)}}


class Beta(Local):
    """The SideInstaller a beta of siboot installs: the one on its own site."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(catalog, "BETA", self.server.url)
        patch.start()
        self.addCleanup(patch.stop)

    def publish(self, build, data, **changed):
        about = dict({"version": "2.7.2", "build": build, "sha256": hashlib.sha256(data).hexdigest(), "date": "2026-12-26"},
                     **changed)
        self.server.files["/sideinstaller.json"] = json.dumps(about).encode(), "sized"
        self.server.files["/SideInstaller.ipa"] = data, "sized"

    def get(self, build=catalog.SIDEINSTALLER):
        siboot = app_mod.App()
        siboot.mobile.require_internet = lambda what: None
        return siboot.get_build(build, {"channel": catalog.STABLE, "version": None}, "27.2")

    def test_the_beta_is_installed_not_the_release(self):
        first, second = ipa(), ipa() + b"\0"
        self.publish("20261226.3", first)
        # What an earlier siboot left: the public release.
        with open(os.path.join(self.dir, "SideInstaller.ipa"), "wb") as f:
            f.write(first)
        catalog.keep_info(f.name, {"build": catalog.SIDEINSTALLER, "channel": catalog.STABLE, "version": "2.7.1",
                                   "key": "v2.7.1", "size": len(first), "sha256": ""})
        path, release = self.get()
        self.assertEqual((os.path.basename(path), release.version), ("SideInstaller-beta.ipa", "2.7.2 beta (20261226.3)"))
        self.get()
        self.assertEqual(self.server.asked.count(("GET", "/SideInstaller.ipa")), 1, "kept: not downloaded again")
        self.publish("20261226.4", second)
        path, release = self.get()
        with open(path, "rb") as f:
            self.assertEqual(f.read(), second, "a newer beta takes its place")
        self.assertEqual(catalog.kept(path)["version"], "2.7.2 beta (20261226.4)")
        # A release picked under Advanced is kept as one, and the other apps are theirs as ever.
        self.assertEqual(os.path.basename(catalog.kept_path(catalog.SIDEINSTALLER, catalog.STABLE, "2.7.1")),
                         "SideInstaller (2.7.1).ipa")
        self.assertEqual(os.path.basename(catalog.kept_path(catalog.SIDESTORE, catalog.STABLE)), "SideStore.ipa")
        with mock.patch.object(catalog, "redirect_of", lambda url: "https://github.com/x/y/releases/download/0.6.2/SideStore.ipa"):
            self.assertEqual(catalog.latest(catalog.SIDESTORE, catalog.STABLE, "27.2").version, "0.6.2")

    def test_without_the_site_no_release_is_installed_instead(self):
        with open(os.path.join(self.dir, "SideInstaller.ipa"), "wb") as f:
            f.write(ipa())
        catalog.keep_info(f.name, {"build": catalog.SIDEINSTALLER, "channel": catalog.STABLE, "version": "2.7.1",
                                   "key": "v2.7.1", "size": len(ipa()), "sha256": ""})
        with self.assertRaises(app_mod.Failure) as e:
            self.get()
        self.assertEqual(str(e.exception), "Couldn't get the SideInstaller beta (HTTP 404). Try again in a few minutes.")
        for wrong in ({"sha256": "no"}, {"sha256": None}):
            self.publish("1", ipa(), **wrong)
            self.assertRaises(catalog.CatalogError, catalog.latest, catalog.SIDEINSTALLER, catalog.STABLE, "27.2")
        self.publish("1", ipa(), sha256="0" * 64)
        with self.assertRaises(catalog.CatalogError) as e:
            self.get()
        self.assertIn("isn't the file expected", str(e.exception))
        self.assertEqual(self.files(), ["SideInstaller.ipa", "SideInstaller.json"])


class DiskImage(Local):
    """The developer disk image's files, from this server standing in for both of its hosts."""

    def setUp(self):
        super().setUp()
        rmtree(state.path("ddi"))
        self.data = [os.urandom(n) for n in (3 * MB, 1000, 200, 300)]
        self.server.files = {"/one/%s/%d.bin" % (jit.DDI_PATH, i): (d, "sized") for i, d in enumerate(self.data)}
        self.server.files["/one/%s/BuildManifest.plist" % jit.DDI_PATH] = plistlib.dumps(
            {"BuildIdentities": [IDENTITY]}), "sized"
        self.server.files.update({k.replace("/one/", "/two/"): v for k, v in self.server.files.items()})
        for p in (mock.patch.object(jit, "DDI_MIRRORS", (self.server.url + "/one", self.server.url + "/two")),
                  mock.patch.object(jit, "ddi_urls", lambda name, variant=jit.CRYPTEX_DDI: [
                      "%s/%s/%s" % (m, variant[0], name) for m in jit.DDI_MIRRORS])):
            p.start()
            self.addCleanup(p.stop)
        self.size = sum(len(d) for d in self.data)

    def path(self, i, mirror="one"):
        return "/%s/%s/%d.bin" % (mirror, jit.DDI_PATH, i)

    def test_how_far_it_is(self):
        client, said = sources.client(), []
        self.assertEqual(jit.ddi_download_size(client), self.size)
        _, files = jit._ddi_files(client, lambda text, pct=None: said.append((text, pct)), self.size)
        self.assertEqual(files, self.data)
        self.assertEqual(said[0], ("Downloading the developer disk image", 0))
        self.assertEqual(said[-1], ("Downloading the developer disk image · 3 of 3 MB", 100))
        self.assertEqual([p for _, p in said], sorted(p for _, p in said), "it only grows")
        # Kept: nothing is asked for again, and nothing said about a download.
        asked, said[:] = len(self.server.asked), []
        self.assertEqual((jit.ddi_download_size(client), jit._ddi_files(client, said.append, 0)[1]), (0, self.data))
        self.assertEqual((len(self.server.asked), said), (asked, []))

    def test_one_host_breaks_off(self):
        """A file cut short was kept as if it were whole, and JIT failed until siboot was installed again."""
        self.server.files[self.path(0)] = self.data[0], "cut"
        said = []
        _, files = jit._ddi_files(sources.client(), lambda text, pct=None: said.append(pct), self.size)
        self.assertEqual(files, self.data)
        self.assertIn(("GET", self.path(0, "two")), self.server.asked)
        self.assertEqual(said[-1], 100, "the half that came first isn't counted")

    def test_cancelled_it_keeps_only_whole_files(self):
        self.server.files[self.path(0)] = self.data[0], "quiet"
        self.app(lambda a: jit._ddi_files(sources.client(), a.progress, self.size))
        self.assertTrue(self.server.halfway.wait(5))
        time.sleep(0.2)
        self.siboot.cancel_task()
        self.assertEqual(self.ended(2)["error"], "Cancelled.")
        self.assertEqual(os.listdir(state.path("ddi")), ["BuildManifest.plist"])
        self.assertNotIn(("GET", self.path(0, "two")), self.server.asked, "the other host isn't tried")

    def test_what_is_left_of_it_is_asked_for_again(self):
        """After a cancelled download: siboot says how much, and asks."""
        siboot = app_mod.App()
        session, asked, made = mock.Mock(properties={"OSVersion": "27.3"}), [], []
        for owner, name, value in ((siboot, "device_for_tool", lambda: session),
                                   (siboot, "services_again", lambda s: s),
                                   (siboot, "confirm", lambda title, text, button: asked.append(text) or True),
                                   (jit, "ddi_installed", lambda s: False),
                                   (jit, "ensure_ddi", lambda s, client, progress, size: made.append(size))):
            p = mock.patch.object(owner, name, value)
            p.start()
            self.addCleanup(p.stop)
        siboot.jit_device()
        self.assertTrue(jit.ddi_kept(session), "the manifest is, since its size was looked up")
        siboot.jit_device()
        self.assertEqual(made, [self.size, self.size])
        self.assertEqual(asked, ["JIT needs it on this iPhone. siboot downloads it once (3 MB)."] * 2)
        jit._ddi_files(sources.client(), lambda text, pct=None: None, 0)
        siboot.jit_device()
        self.assertEqual((made[-1], len(asked)), (0, 2), "all of it kept: nothing to ask")


if __name__ == "__main__":
    unittest.main()
