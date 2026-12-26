"""The tools as SideInstaller 2.7.0 has them: what a page reads by itself asks
for nothing and fails without a word, a .p12 imported on Certificates, a
revoke that stays one when only the list can't be read again, nothing of an
Apple ID left after it's signed out, the sources' versions this iPhone's iOS
runs, and the page's colors.

    python3 -I tests/test_tools.py"""

import base64
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import identity, rmtree, scratch  # noqa: E402
from siboot import app as app_mod, catalog, http, install, sources, state, web  # noqa: E402
from siboot.apple import gsa, portal  # noqa: E402
from siboot.sign import p12  # noqa: E402

TEAM = portal.Team("TEAM123456", "Test", "", True)


class Case(unittest.TestCase):
    def setUp(self):
        rmtree(state.home())
        os.makedirs(state.home())
        self.lines = []
        self.patch(app_mod, "log", self.lines.append)
        self.siboot = app_mod.App()

    def patch(self, owner, name, value):
        p = mock.patch.object(owner, name, value)
        p.start()
        self.addCleanup(p.stop)

    def act(self, action, **r):
        return web.action(self.siboot, dict(r, action=action), None)

    def until(self, cond, what="it"):
        for _ in range(500):
            v = cond()
            if v:
                return v
            time.sleep(0.01)
        self.fail("timed out waiting for " + what)

    def ended(self):
        self.until(lambda: not self.siboot.busy(), "the task's end")
        return self.siboot.snapshot()["task"]

    def said(self, text):
        return any(text in line for line in self.lines)


class Apple(Case):
    """An Apple ID signed in, its portal stood in for."""

    @classmethod
    def setUpClass(cls):
        cls.ident, cls.key_pem, cls.cert_der = identity()

    def setUp(self):
        super().setUp()
        gsa.Account("old@example.com", xcode_token="t", xcode_expiry_ms=(time.time() + 86400) * 1000).save()
        self.siboot = app_mod.App()
        self.listed = [portal.CertSummary("SERIAL1", "SideInstaller", 1900000000, False),
                       portal.CertSummary("SERIAL2", "siboot", 1900000000, True)]
        self.revoked, self.broken = [], None

        class Portal:
            def certificate_list(_, team, key=None):
                if self.broken:
                    raise self.broken
                return [c for c in self.listed if c.serial not in self.revoked]

            certificate_with_key = lambda _, team, key: portal.Portal.certificate_with_key(_, team, key)
            revoke = lambda _, team, serial: self.revoked.append(serial)
            teams = lambda _: [TEAM]
            app_ids_and_room = lambda _, team: ([portal.AppId("A1", "com.example.app.TEAM123456", "App", {}, 0)], 9)

        self.patch(app_mod.App, "portal", lambda a, apple: Portal())
        self.resumes = []

        def resume(keep=None):
            self.resumes.append(1)
            return None, gsa.Account.load()

        self.patch(gsa, "resume", resume)


class QuietLoads(Apple):
    """What a page reads by itself as it opens: nobody asked for it."""

    def test_one_that_works_fills_the_page(self):
        self.assertEqual(self.act("certs", auto=True), {"ok": True})
        self.assertEqual(self.ended()["error"], "")
        self.assertEqual([c["serial"] for c in self.siboot.snapshot()["certs"]], ["SERIAL1", "SERIAL2"])

    def test_one_that_fails_shows_nothing(self):
        self.broken = portal.Lost("connection reset")
        self.act("certs", auto=True)
        self.assertIsNone(self.ended())
        self.assertTrue(self.said("nobody asked for it: siboot lost the connection to Apple"), self.lines)
        # Tapped, the same load says it.
        self.act("certs")
        self.assertIn("lost the connection to Apple", self.ended()["error"])

    def test_it_never_asks_for_a_password_or_a_team(self):
        def expired(keep=None):
            raise RuntimeError("the sign-in expired")

        self.patch(gsa, "resume", expired)
        self.act("certs", auto=True)
        self.assertIsNone(self.ended())
        self.assertTrue(self.said("not asked in its own load: Sign in with your Apple ID"), self.lines)
        self.act("certs")
        q = self.until(lambda: self.siboot.snapshot()["question"], "the sign-in")
        self.assertEqual((q["kind"], q["email"]), ("signin", "old@example.com"))
        self.siboot.cancel_task()
        self.ended()
        self.patch(gsa, "resume", lambda keep=None: (None, gsa.Account.load()))
        self.patch(app_mod.App, "portal", lambda a, apple: mock.Mock(teams=lambda: [
            TEAM, portal.Team("OTHER", "Work", "", False)]))
        self.act("app_ids", auto=True)
        self.assertIsNone(self.ended())
        self.assertTrue(self.said("not asked in its own load: Which team signs?"), self.lines)
        self.assertIsNone(app_mod.saved_team())


class Messages(Apple):
    def test_dismissing_a_tools_message_leaves_the_installs_card(self):
        """Its × is the message's: what the install leaves to do stays."""
        done = dict(self.siboot.i["run"], done={"title": "SideInstaller is installed", "trust": True})
        self.siboot.i["run"] = done
        self.act("certs")
        self.assertEqual(self.ended()["error"], "")
        self.assertEqual(self.act("dismiss"), {"ok": True})
        s = self.siboot.snapshot()
        self.assertEqual((s["task"], s["run"]["done"]), (None, done["done"]))


class SignOut(Apple):
    def test_not_while_something_works_with_it(self):
        go = threading.Event()
        self.addCleanup(go.set)
        self.assertTrue(self.siboot.spawn_task("apps", "Refreshing", lambda a: go.wait(5) and ""))
        for action in ("sign_out", "forget_team"):
            self.assertEqual(self.act(action), {"ok": False, "message": app_mod.BUSY})
        self.assertEqual(gsa.Account.load().email, "old@example.com")
        go.set()
        self.ended()
        self.assertEqual(self.act("sign_out"), {"ok": True})
        self.assertIsNone(gsa.Account.load())
        self.assertEqual(self.siboot.snapshot()["account"]["email"], "")

    def test_what_was_loading_for_it_is_dropped(self):
        """The load was cancelled, and Apple answers it after the sign-out."""
        go, began = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def wait(value):
            began.set()
            go.wait(5)
            return value

        def resume(keep):
            account = wait(gsa.Account.load())
            keep(account)               # renewed: saved again
            return None, account

        for load, slow in (("certs", "resume"), ("certs", "list"), ("app_ids", "list")):
            go.clear()
            began.clear()
            gsa.Account("old@example.com", xcode_token="t").save()
            self.siboot = app_mod.App()
            with mock.patch.object(gsa, "resume", resume if slow == "resume" else
                                   lambda keep=None: (None, gsa.Account.load())), \
                    mock.patch.object(app_mod.App, "portal", lambda a, apple: mock.Mock(
                        teams=lambda: [TEAM], certificate_list=lambda team: wait(self.listed),
                        app_ids_and_room=lambda team: wait(([portal.AppId("A1", "a", "A", {}, 0)], None)))):
                self.assertEqual(self.act(load), {"ok": True})
                self.assertTrue(began.wait(5))
                self.siboot.cancel_task()
                self.assertEqual(self.act("sign_out"), {"ok": True}, (load, slow))
                go.set()
                self.ended()
            s = self.siboot.snapshot()
            self.assertEqual((s["certs"], s["app_ids"], s["account"]["email"], s["account"]["team"]),
                             (None, None, "", ""), (load, slow))
            self.assertIsNone(self.siboot.apple_pair, (load, slow))
            self.assertIsNone(gsa.Account.load(), (load, slow))
            self.assertIsNone(app_mod.saved_team(), (load, slow))

    def test_another_team_has_its_own_lists(self):
        for load in ("certs", "app_ids"):
            self.act(load)
            self.assertEqual(self.ended()["error"], "")
        self.assertEqual(self.siboot.snapshot()["account"]["team"], "TEAM123456")
        self.act("forget_team")
        s = self.siboot.snapshot()
        self.assertEqual((s["certs"], s["app_ids"], s["account"]["team"]), (None, None, ""))


class Certificates(Apple):
    def openssl(self, *args, password="pw"):
        """The test identity as a .p12 of OpenSSL's, in base64."""
        cert, out = os.path.join(scratch("p12"), "c.pem"), os.path.join(scratch("p12"), "c.p12")
        subprocess.run(["openssl", "x509", "-inform", "DER", "-in", self.cert_der, "-out", cert], check=True)
        subprocess.run(["openssl", "pkcs12", "-export", "-inkey", self.key_pem, "-in", cert, "-out", out,
                        "-passout", "pass:" + password] + list(args), check=True, capture_output=True)
        with open(out, "rb") as f:
            return base64.b64encode(f.read()).decode()

    def signing_key(self):
        try:
            with open(state.path("signing-key.der"), "rb") as f:
                return f.read()
        except OSError:
            return None

    def test_a_p12_is_signed_with_from_then_on(self):
        self.listed = [portal.CertSummary("SERIAL1", "SideInstaller", 1900000000, True)]
        data = base64.b64encode(p12.pkcs12(self.ident.leaf, self.ident.key, "pw", "SideInstaller")).decode()
        # The password is checked in the popup it's typed in: no task yet.
        self.assertEqual(self.act("import_cert", data=data, password="typo"),
                         {"ok": False, "message": "Wrong password. Nothing was changed."})
        self.assertIsNone(self.siboot.snapshot()["task"])
        own = portal.load_or_create_key()
        self.assertFalse(portal.signs_with(self.ident.key))
        self.assertEqual(self.act("import_cert", data=data, password="pw"), {"ok": True})
        t = self.ended()
        self.assertEqual((t["tool"], t["error"], t["result"]), ("certs", "", "siboot now signs with “SideInstaller”."))
        self.assertTrue(portal.signs_with(self.ident.key))
        self.assertFalse(portal.signs_with(own))
        self.assertTrue(os.path.isfile(state.path("signing-key.previous.der")), "the key it had is kept")
        self.assertEqual([c["serial"] for c in self.siboot.snapshot()["certs"]], ["SERIAL1"])
        self.act("import_cert", data=data, password="pw")
        self.assertEqual(self.ended()["result"], "siboot already uses “SideInstaller”.")
        self.assertEqual(self.revoked, [])
        self.assertFalse(any("pw" in line or "typo" in line for line in self.lines), self.lines)

    def test_every_kind_of_p12_opens(self):
        """SideInstaller's export (Triple-DES and SHA-1, which a Mac reads
        too), OpenSSL 3's and an older OpenSSL's."""
        triple = ("-keypbe", "PBE-SHA1-3DES", "-certpbe", "PBE-SHA1-3DES", "-macalg", "sha1")
        public = self.ident.key.public_key().public_numbers()
        for args, password in (((), "pw"), (triple, "pw"), (triple, ""), (("-legacy",), "a “long” one")):
            key = self.siboot.open_certificate(self.openssl(*args, password=password), password)
            self.assertEqual(key.public_key().public_numbers(), public, args)
        # An export without a password, and something typed all the same.
        self.siboot.open_certificate(self.openssl(password=""), "typed")

    def test_another_apple_ids_or_a_revoked_one_changes_nothing(self):
        self.listed = [portal.CertSummary("SERIAL1", "SideInstaller", 1900000000, False)]
        portal.load_or_create_key()
        before = self.signing_key()
        self.act("import_cert", data=self.openssl(), password="pw")
        self.assertEqual(self.ended()["error"], "That certificate isn't one of this Apple ID's: it has been revoked, or "
                                                "it belongs to another Apple ID. Nothing was changed.")
        self.assertEqual(self.signing_key(), before)

    def test_what_isnt_a_p12_is_said_so(self):
        good = base64.b64decode(self.openssl())
        for data in (b"", b"PK\x03\x04 not one", b"\x30", b"\x30\x82\xff\xff", good[:200], good[:-9], os.urandom(3000)):
            with self.assertRaises(app_mod.Failure) as e:
                self.siboot.open_certificate(base64.b64encode(data).decode(), "pw")
            self.assertIn("Nothing was changed.", str(e.exception), data[:12])
        # Damaged anywhere, it's refused in words, never with a traceback.
        for at in range(0, len(good), 23):
            broken = good[:at] + bytes([good[at] ^ 0x55]) + good[at + 1:]
            try:
                self.siboot.open_certificate(base64.b64encode(broken).decode(), "pw")
            except app_mod.Failure:
                pass
        with self.assertRaises(app_mod.Failure):
            self.siboot.open_certificate("not base64!", "pw")
        self.assertIsNone(self.signing_key())

    def test_a_revoke_apple_accepted_is_one(self):
        """Only the list couldn't be read again: it said "failed"."""
        self.act("certs")
        self.ended()
        accept = app_mod.App.portal(self.siboot, None).revoke

        def revoke(team, serial):
            accept(team, serial)
            self.broken = portal.Lost("connection reset")

        now = app_mod.App.portal
        self.patch(app_mod.App, "portal", lambda a, apple: mock.Mock(
            wraps=now(a, apple), revoke=revoke, certificate_list=now(a, apple).certificate_list))
        self.act("revoke", serial="SERIAL1")
        t = self.ended()
        self.assertEqual((t["error"], t["result"], self.revoked), ("", "Revoked.", ["SERIAL1"]))
        self.assertEqual([c["serial"] for c in self.siboot.snapshot()["certs"]], ["SERIAL2"])

    def test_a_revoke_apple_refused_isnt(self):
        self.act("certs")
        self.ended()

        def refuse(team, serial):
            raise portal.PortalError("There is no 'ios' certificate with serial number SERIAL1", 7252)

        self.patch(app_mod.App, "portal", lambda a, apple: mock.Mock(revoke=refuse, teams=lambda: [TEAM]))
        self.act("revoke", serial="SERIAL1")
        self.assertIn("There is no 'ios' certificate", self.ended()["error"])
        self.assertEqual(len(self.siboot.snapshot()["certs"]), 2)


def version(v, low="", high="", **extra):
    return dict({"version": v, "downloadURL": "https://x/%s.ipa" % v, "size": 5}, **dict(
        extra, **{k: t for k, t in (("minOSVersion", low), ("maxOSVersion", high)) if t}))


class Sources(Case):
    """An app's newest version this iPhone's iOS runs."""

    def parse(self, *apps, url="https://s", name="S"):
        return sources.parse_source({"name": name, "apps": list(apps)}, {"url": url, "name": name, "error": ""})[1]

    def on(self, ios):
        """This iPhone, connected to, on `ios`."""
        with self.siboot.lock:
            self.siboot.i["device"]["ios"] = ios

    def test_the_newest_this_ios_runs(self):
        app = {"name": "A", "bundleIdentifier": "a", "versions": [
            version("3.0", "28.0"), version("2.0", "27.2"), version("1.5", "15.0", "26.9"), version("1.0")]}
        apps = self.parse(app)
        self.assertEqual([v["version"] for v in apps[0]["versions"]], ["3.0", "2.0", "1.5", "1.0"])
        for ios, major, offered in (("27.3.1", False, "2.0"), ("27.2", False, "2.0"), ("27.1", False, "1.0"),
                                    ("26.4", False, "1.5"), ("28.0", False, "3.0"), ("14.8", False, "1.0"),
                                    # Only iOS 27 is sure: 27.2 may run.
                                    ("27.0", True, "2.0"), ("26.9", True, "1.5"), ("", True, "3.0")):
            listed = sources.shown(apps, ios, major)[0]
            self.assertEqual(([v["version"] for v in listed["versions"]], listed["more"]), ([offered], 3), ios)
            self.assertEqual(listed["versions"][0]["why"], "", ios)
            rest = [v["version"] for v in sources.history(apps[0], ios, major)]
            self.assertEqual(rest, [v for v in ("3.0", "2.0", "1.5", "1.0") if v != offered])

    def test_none_that_runs_says_why(self):
        apps = self.parse({"name": "A", "bundleIdentifier": "a", "versions": [version("2.0", "28.0"),
                                                                             version("1.0", "28.0")]},
                          {"name": "B", "bundleIdentifier": "b", "versions": [version("1.0", "14.0", "17.6")]},
                          {"name": "C", "bundleIdentifier": "c", "versions": [version("1.0", "", "17.6.1")]})
        a, b, c = [x["versions"][0] for x in sources.shown(apps, "27.3", False)]
        self.assertEqual((a["version"], a["why"], a["ios"]),
                         ("2.0", "A needs iOS 28.0 or later. This iPhone runs iOS 27.3.", "iOS 28.0+"))
        self.assertEqual((b["why"], b["ios"]), ("B is for iOS 17.6 and earlier. This iPhone runs iOS 27.3.",
                                                "iOS 14.0–17.6"))
        self.assertEqual(c["ios"], "iOS ≤ 17.6.1")
        self.assertEqual(sources.shown(apps, "27.3", True)[0]["versions"][0]["why"],
                         "A needs iOS 28.0 or later. This iPhone runs iOS 27.", "only the sure number is said")
        # A bound that isn't a version is none.
        odd = self.parse({"name": "D", "bundleIdentifier": "d", "versions": [version("1.0", "any", "latest")]})
        self.assertEqual(sources.shown(odd, "27.3", False)[0]["versions"][0]["why"], "")

    def test_the_older_formats(self):
        flat = self.parse({"name": "A", "bundleIdentifier": "a", "version": "1", "downloadURL": "https://x/a.ipa",
                           "minOSVersion": "28.0", "maxOSVersion": "29.0"})
        self.assertEqual(sources.shown(flat, "27.3", False)[0]["versions"][0]["ios"], "iOS 28.0–29.0")
        # A catalog siboot 2.4.0 kept has no `max_os`.
        kept = [dict(flat[0], versions=[{k: v for k, v in flat[0]["versions"][0].items() if k != "max_os"}])]
        self.assertEqual(sources.shown(kept, "28.1", False)[0]["versions"][0]["why"], "")

    def test_each_track_and_source_has_its_own(self):
        track = lambda name, *versions: {"track": name, "releases": list(versions)}
        apps = self.parse({"name": "S", "bundleIdentifier": "s", "versions": [version("0.6.4"), version("0.6.3")],
                           "releaseChannels": [track("nightly", version("0.8", "28.0"), version("0.7")),
                                               track("stable", version("0.6.4")), track("empty")]})
        listed = sources.shown(apps, "27.3", False)[0]
        self.assertEqual([(v["channel"], v["version"]) for v in listed["versions"]], [("", "0.6.4"), ("nightly", "0.7")])
        self.assertEqual([(v["version"], v["why"] != "") for v in sources.history(apps[0], "27.3", False)],
                         [("0.6.3", False), ("0.8", True)])
        self.assertNotIn("notes", listed["versions"][0], "the page's state stays small")

    def test_an_update_counts_only_if_it_runs(self):
        entry = install.Installed(bundle_id="a.TEAM", original_id="a", name="A", ipa="", team="TEAM", cert_serial="S",
                                  version="1.0")
        app = {"name": "A", "bundleIdentifier": "a", "versions": [version("3.0", "28.0"), version("2.0"), version("1.0")]}
        updates = lambda ios: [(u["version"], u["url"]) for u in app_mod.sources_updates(
            sources.shown(self.parse(app), ios, False), [entry])]
        self.assertEqual(updates("27.3"), [("2.0", "https://x/2.0.ipa")])
        self.assertEqual(updates("28.1"), [("3.0", "https://x/3.0.ipa")])
        app["versions"] = [version("3.0", "28.0")]
        self.assertEqual(updates("27.3"), [])

    def test_the_page_gets_what_it_shows(self):
        """The state has what's offered; the history comes when its page asks."""
        self.siboot.i["catalog"] = self.parse({"name": "A", "bundleIdentifier": "a", "versions": [
            version("3.0", "28.0", sha256="AB"), version("2.0", "27.2"), version("1.0")]})
        with mock.patch.dict(os.environ, {"SIBOOT_IOS": "27.0"}):
            first = self.siboot.snapshot()
            self.assertEqual([v["version"] for v in first["catalog"][0]["versions"]], ["2.0"])
            self.assertIs(self.siboot.snapshot()["catalog"], first["catalog"], "made once")
            # Connected: this iPhone's iOS is known whole.
            self.on("27.1")
            now = self.siboot.snapshot()
            self.assertEqual([v["version"] for v in now["catalog"][0]["versions"]], ["1.0"])
            self.assertGreater(now["catalog_at"], first["catalog_at"])
            self.assertEqual([(v["version"], v["ios"]) for v in self.act("source_history", key="a")["versions"]],
                             [("3.0", "iOS 28.0+"), ("2.0", "iOS 27.2+")])
            self.assertFalse(self.act("source_history", key="gone")["ok"])

    def test_the_version_tapped_is_the_one_downloaded(self):
        self.siboot.i["catalog"] = self.parse({"name": "A", "bundleIdentifier": "a", "versions": [
            version("3.0", "28.0"), version("2.0", sha256="AB"), version("1.0")]})
        self.on("27.3")
        got = []
        self.patch(app_mod.App, "_downloaded_custom", lambda a, url, sha256="": got.append((url, sha256)))
        for v, said in (("2.0", "A 2.0 is ready to install."), ("1.0", "A 1.0 is ready to install.")):
            self.act("source_get", key="a", url="https://x/%s.ipa" % v)
            self.assertEqual(self.ended()["result"], said)
        self.assertEqual(got, [("https://x/2.0.ipa", "AB"), ("https://x/1.0.ipa", "")])
        self.act("source_get", key="a", url="https://x/3.0.ipa")
        self.assertEqual(self.ended()["error"], "A 3.0 needs iOS 28.0 or later. This iPhone runs iOS 27.3.")
        self.act("source_get", key="a", url="https://elsewhere/a.ipa")
        self.assertEqual(self.ended()["error"], "That version is no longer listed.")
        self.assertEqual(len(got), 2)

    def test_a_source_that_cant_be_fetched_keeps_its_apps(self):
        """It's marked with why, and the apps it had stay; another source's
        versions of them don't come back with it."""
        app = lambda *versions: {"name": "A", "bundleIdentifier": "a", "versions": list(versions)}
        docs = {sources.BUILT_IN: {"name": "Own", "apps": []},
                "https://one": {"name": "One", "apps": [app(version("2.0"), version("1.0"))]},
                "https://two": {"name": "Two", "apps": [app(version("1.9"), version("1.8"))]}}

        def get(c, url, accept):
            if isinstance(docs[url], str):
                raise http.HttpError(docs[url])
            return mock.Mock(ok=True, json=lambda: docs[url])

        self.patch(sources, "get", get)
        sources.save_sources([{"url": u, "name": u} for u in ("https://one", "https://two")])
        fetched, listed = sources.refresh()
        self.assertEqual([v["version"] for v in fetched[0]["versions"]], ["2.0", "1.0", "1.9", "1.8"])
        docs["https://two"] = "connection refused"
        fetched, listed = sources.refresh()
        self.assertEqual([v["version"] for v in fetched[0]["versions"]], ["2.0", "1.0", "1.9", "1.8"])
        self.assertEqual([(s["name"], bool(s["error"])) for s in listed], [("Own", False), ("One", False), ("Two", True)])
        self.assertIn("connection refused", listed[2]["error"])
        sources.save_sources([{"url": "https://two", "name": "Two"}])
        fetched, _ = sources.refresh()
        self.assertEqual([v["version"] for v in fetched[0]["versions"]], ["1.9", "1.8"])


class Colors(Case):
    def test_only_a_color_is_kept(self):
        self.assertEqual(state.settings()["main_color"], "")
        self.act("settings", settings={"main_color": "DB2B33", "secondary_color": "118a41"})
        s = state.settings()
        self.assertEqual((s["main_color"], s["secondary_color"]), ("DB2B33", "118A41"))
        for bad in ("12", "red", "GGGGGG", '"><script>', "1234567", "１２３４５６"):
            self.act("settings", settings={"main_color": bad})
            self.assertEqual(state.settings()["main_color"], "", bad)
        self.act("settings", settings={"main_color": 5})
        self.assertEqual(state.settings()["secondary_color"], "118A41")

    def test_the_page_starts_in_them(self):
        self.assertIn(b'<html lang="en" data-colors=",">', web.page())
        self.act("settings", settings={"main_color": "DB2B33"})
        self.assertIn(b'<html lang="en" data-colors="DB2B33,">', web.page())


if __name__ == "__main__":
    unittest.main()
