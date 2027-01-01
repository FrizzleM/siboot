"""Refreshing and updating what siboot installed: a new profile alone or
signed again, an app another tool installed over it, an IPA that's gone, every
update in one go, and the old profiles that leave. With the iPhone and Apple
stood in for (standins.py)."""

import datetime
import os
import plistlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402,F401  (a scratch home)
from standins import GROUPS, MEMORY, TEAM, World, ipa  # noqa: E402
from siboot import catalog, install, web  # noqa: E402
from siboot.device import services  # noqa: E402

A, B = "com.example.a." + TEAM, "com.example.b." + TEAM


class Refreshes(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.answers["Use an App ID?"] = True
        self.assertEqual(self.w.install(ipa())["error"], "")
        self.w.later(3)

    def refresh(self, *a, **k):
        return self.w.task(lambda s: s.refresh(*a, **k))

    def count(self):
        """(installs so far, profiles on the iPhone)"""
        return len(self.w.iphone.installs), len(self.w.iphone.profiles)

    def test_a_new_profile_alone_and_the_old_one_leaves(self):
        old = install.installed()[0].expires
        self.assertEqual(self.refresh(), ("", "Refreshed A."))
        self.assertEqual(self.count(), (1, 1))
        self.assertEqual(install.installed()[0].expires, old + 3 * 86400)
        self.assertEqual(self.w.siboot.snapshot()["unused"], [])

    def test_sign_again(self):
        self.assertEqual(self.refresh(A, again=True), ("", "Refreshed A."))
        self.assertEqual(self.count(), (2, 1))

    def test_another_tool_installed_it_over(self):
        """The same version, so its certificate may be another: a new profile
        would leave an app that doesn't open (BariStore 1.7.2)."""
        self.w.iphone.put(A, "A", **{"Entitlements": self.w.iphone.apps[A]["Entitlements"]})
        self.assertEqual(self.refresh(), ("", "Refreshed A."))
        self.assertEqual(self.count()[0], 2, "signed again")
        self.w.later(1)
        self.assertEqual(self.refresh(), ("", "Refreshed A."))
        self.assertEqual(self.count()[0], 2, "siboot's own again: a profile will do")

    def test_another_version_stays(self):
        """siboot has only the old one's IPA: signing it again would undo the
        update."""
        self.w.iphone.put(A, "A", "2.0", **{"Entitlements": self.w.iphone.apps[A]["Entitlements"]})
        self.assertEqual(self.refresh(), ("", "Refreshed A."))
        self.assertEqual((self.count()[0], self.w.iphone.apps[A]["CFBundleShortVersionString"]), (1, "2.0"))

    def test_what_the_app_may_do_that_the_profile_doesnt(self):
        app = self.w.iphone.apps[A]
        app["Entitlements"] = dict(app["Entitlements"], **{"com.apple.developer.healthkit": True})
        self.assertEqual(self.refresh(), ("", "Refreshed A."))
        self.assertEqual(self.count()[0], 2)
        for signed, lacks in (({GROUPS: ["g"]}, ["g"]), ({GROUPS: []}, []), ({MEMORY: False}, []),
                              ({MEMORY: True, "get-task-allow": True}, [MEMORY]), (None, [])):
            self.assertEqual(install.lacks({"Entitlements": signed}, {"Entitlements": {GROUPS: ["x"]}}), lacks)

    def test_an_app_deleted_since_is_forgotten(self):
        self.w.iphone.apps.clear()
        self.w.iphone.put("com.other")
        self.assertEqual(self.refresh(), ("", "Refreshed nothing."))
        self.assertEqual(install.installed(), [])


class GoneIpa(unittest.TestCase):
    """The IPA was deleted under Downloads to make room."""

    def setUp(self):
        self.w = World(self)
        self.w.answers["Use an App ID?"] = True
        self.ipa = ipa()
        self.assertEqual(self.w.install(self.ipa)["error"], "")
        os.remove(install.installed()[0].ipa)

    def again(self):
        return self.w.task(lambda s: s.refresh(A, again=True))

    def test_from_where_it_was_downloaded(self):
        url = "https://example.com/a.ipa"
        entry = install.installed()[0]
        entry.url = url
        install.remember(entry)
        self.w.serve({url: self.ipa})
        self.assertEqual(self.again(), ("", "Refreshed A."))
        self.assertTrue(os.path.isfile(install.installed()[0].ipa), "kept again")
        self.assertEqual(self.again(), ("", "Refreshed A."))
        self.assertEqual(self.w.fetched, [url], "downloaded once")

    def test_from_its_source_only_that_version(self):
        self.w.source(("com.example.a", "A", [("2.0", "https://x.com/2.ipa"), ("1.0", "https://x.com/1.ipa")]))
        self.w.serve({"https://x.com/2.ipa": ipa(version="2.0"), "https://x.com/1.ipa": self.ipa})
        self.assertEqual(self.again(), ("", "Refreshed A."))
        self.assertEqual(self.w.fetched, ["https://x.com/1.ipa"])

    def test_not_another_app_or_version(self):
        self.w.source(("com.example.a", "A", [("1.0", "https://x.com/1.ipa"), ("1.0", "https://y.com/1.ipa")]))
        self.w.serve({"https://x.com/1.ipa": ipa(version="1.1"), "https://y.com/1.ipa": ipa("com.example.b", "B")})
        self.assertEqual(self.again()[0], "Refreshed 0 of 1. A: its IPA is gone, and siboot found version 1.0 nowhere. "
                                          "Install it again from the Install tab")
        self.assertEqual(len(self.w.fetched), 2)
        self.assertEqual([n for n in os.listdir(catalog.downloads_dir()) if not n.endswith(".json")], [],
                         "nothing of it is left behind")

    def test_a_new_profile_needs_none(self):
        self.w.later(2)
        self.assertEqual(self.w.task(lambda s: s.refresh()), ("", "Refreshed A."))


class Updates(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.answers["Use an App ID?"] = True
        self.assertEqual(self.w.install(ipa(), name="Mine")["error"], "")
        self.w.apple.fill("com.gone.app." + TEAM)
        self.assertEqual(self.w.install(ipa("com.example.b", "B"), app_id="com.gone.app." + TEAM)["error"], "")
        self.w.iphone.put("com.example.c", "C")         # another tool's
        two = lambda n: ("com.example." + n, n.upper(), [("2.0", "https://x.com/%s.ipa" % n)])
        self.w.source(two("a"), two("b"), two("c"))
        self.files = {"https://x.com/a.ipa": ipa(version="2.0"), "https://x.com/b.ipa": ipa("com.example.b", "B", "2.0")}

    def there(self):
        return {i: (a["CFBundleDisplayName"], a["CFBundleShortVersionString"]) for i, a in self.w.iphone.apps.items()}

    def test_all_in_one_go(self):
        w = self.w
        w.serve(self.files)
        w.task(lambda s: s.load_apps())
        self.assertEqual(sorted((u["name"], u["mine"]) for u in w.siboot.snapshot()["updates"]),
                         [("A", True), ("B", True), ("C", False)])
        self.assertEqual(w.task(lambda s: s.update_apps()), ("", "Updated Mine, B."))
        self.assertEqual(self.there(), {A: ("Mine", "2.0"), "com.gone.app." + TEAM: ("B", "2.0"), "com.example.c": ("C", "1.0")},
                         "under the App IDs and with the changes they had")
        by_id = {e.original_id: e for e in install.installed()}
        self.assertEqual({(e.version, e.url[-5:]) for e in by_id.values()}, {("2.0", "a.ipa"), ("2.0", "b.ipa")})
        self.assertEqual([install.bundle.peek(e.ipa).version for e in by_id.values()], ["2.0", "2.0"])
        self.assertEqual([u["name"] for u in w.siboot.snapshot()["updates"]], ["C"])
        self.assertEqual(w.task(lambda s: s.update_apps())[0], "Your apps are up to date.")

    def test_one_alone(self):
        self.w.serve(self.files)
        self.assertEqual(self.w.task(lambda s: s.update_apps(A)), ("", "Updated Mine."))
        self.assertEqual(self.w.fetched, ["https://x.com/a.ipa"])

    def test_one_that_fails_leaves_the_others(self):
        self.w.serve({"https://x.com/a.ipa": ipa("com.impostor", "Z", "2.0"), "https://x.com/b.ipa": self.files["https://x.com/b.ipa"]})
        error, _ = self.w.task(lambda s: s.update_apps())
        self.assertEqual(error, "Updated 1 of 2. Mine: its source has another app now (Z). Install it from the Sources tab "
                                "to go on with it")
        self.assertEqual(self.there()[A], ("Mine", "1.0"))
        self.assertTrue(os.path.isfile(next(e for e in install.installed() if e.bundle_id == A).ipa), "its IPA stays")


class Taps(unittest.TestCase):
    """What the page sends (web.action)."""

    def setUp(self):
        self.w = World(self)
        self.w.answers["Use an App ID?"] = True
        self.assertEqual(self.w.install(ipa())["error"], "")

    def tap(self, action, **args):
        self.assertTrue(web.action(self.w.siboot, dict(args, action=action), None)["ok"])
        self.w.wait(lambda: self.w.siboot.snapshot()["task"]["running"])
        t = self.w.siboot.snapshot()["task"]
        return t["title"], t["error"], t["result"]

    def test_refresh_sign_again_and_update(self):
        w = self.w
        self.assertEqual(self.tap("refresh", bundle_id=A), ("Refreshing", "", "Refreshed A."))
        self.assertEqual(len(w.iphone.installs), 1)
        self.assertEqual(self.tap("refresh", bundle_id=A, again=True), ("Signing it again", "", "Refreshed A."))
        self.assertEqual(len(w.iphone.installs), 2)
        w.source(("com.example.a", "A", [("2.0", "https://x.com/a.ipa")]))
        w.serve({"https://x.com/a.ipa": ipa(version="2.0")})
        self.assertEqual(self.tap("update_apps", bundle_id="com.other"), ("Updating", "Your apps are up to date.", ""))
        self.assertEqual(self.tap("update_apps", bundle_id=A), ("Updating", "", "Updated A."))
        self.assertEqual(self.tap("update_apps")[1], "Your apps are up to date.")

    def test_which_app_ids_are_free(self):
        w = self.w
        w.apple.fill("com.gone.app." + TEAM)
        used = lambda: {a["identifier"]: a["user"] for a in w.siboot.snapshot()["app_ids"]}
        real = type(w.siboot).device

        def off(s):
            raise RuntimeError("out of reach")
        w.patch(type(w.siboot), "device", off)
        self.assertEqual(self.tap("app_ids")[1], "")
        self.assertEqual(used(), {A: "A", "com.gone.app." + TEAM: None}, "with no iPhone near, nothing is called free")
        self.assertEqual(self.tap("app_ids", here=True)[1], "out of reach", "asked for, so it says why not")
        w.patch(type(w.siboot), "device", real)
        self.assertEqual(self.tap("app_ids", here=True)[1], "")
        self.assertEqual(used(), {A: "A", "com.gone.app." + TEAM: ""})


class OldProfiles(unittest.TestCase):
    def test_only_whats_replaced_whole_leaves(self):
        """BariStore's (test_regressions.py)."""
        def profile(uuid, app_id, day, certs=(b"a",), local=True, **ents):
            at = lambda d: datetime.datetime(2026, 12, 1) + datetime.timedelta(days=d)
            return b"\x30\x80" + plistlib.dumps({
                "UUID": uuid, "DeveloperCertificates": list(certs), "LocalProvision": local, "CreationDate": at(day - 7),
                "ExpirationDate": at(day), "Entitlements": {"application-identifier": app_id, **ents}}) + b"\0\0"
        g = lambda *names: {GROUPS: list(names)}
        there = [
            profile("new", "TEAM.lc", 9, (b"a", b"b"), **g("x", "y")), profile("old1", "TEAM.lc", 8, **g("x")),
            profile("old2", "TEAM.lc", 3, **g("x")), profile("cert", "TEAM.lc", 8, (b"c",), **g("x")),
            profile("group", "TEAM.lc", 8, **g("z")), profile("memory", "TEAM.lc", 8, more=True),
            profile("only", "TEAM.other", 2), profile("t1", "TEAMX.lc", 2), profile("t2", "TEAMX.lc", 3),
            profile("p1", "TEAM.paid", 2, local=False), profile("p2", "TEAM.paid", 3, local=False), b"junk"]
        sent, status = [], 0

        class Conn:
            open = classmethod(lambda cls, session, names: cls())
            close = lambda self: None

            def request(self, r):
                sent.append(r)
                return {"Status": 0, "Payload": there} if r["MessageType"] == "CopyAll" else {"Status": status}
        with patch.object(services, "ServiceConn", Conn):
            install.tidy_profiles(object(), "TEAM")
            self.assertEqual(sent[1:], [{"MessageType": "Remove", "ProfileID": u, "ProfileType": "Provisioning"}
                                        for u in ("old2", "old1")])
            status = 1          # refused: the install it follows went well all the same
            install.tidy_profiles(object(), "TEAM")
            sent.clear()
            install.tidy_profiles(object(), "")
            self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
