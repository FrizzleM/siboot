"""The 10 App IDs of a free Apple ID: taking the one of an app that's gone,
one for each extension when iOS wants it, the app's groups, LiveContainer's
copies, an answer iOS never gave, and an Apple Watch app. Whole installs, with
the iPhone and Apple stood in for (standins.py)."""

import os
import plistlib
import sys
import time
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from standins import GROUPS, TEAM, World, ipa  # noqa: E402
from siboot import app as app_mod, install  # noqa: E402
from siboot.apple import portal  # noqa: E402
from siboot.device import watch  # noqa: E402
from siboot.sign import codesign  # noqa: E402

ONE_MORE = {"Use an App ID?": True}
FULL = ["com.example.app%d.%s" % (n, TEAM) for n in range(10)]


def signed_groups(path, *groups):
    """The IPA at `path` with an app signed with these app groups."""
    ident, _, _ = helpers.identity()
    target = codesign.Target("x", {GROUPS: list(groups)}, b"i", b"r")
    with zipfile.ZipFile(path) as z:
        files = [(n, z.read(n)) for n in z.namelist()]
    main = next(n for n, _ in files if n.count("/") == 2 and not n.endswith(".plist"))
    helpers.make_ipa(path, [(n, codesign.sign_macho(d, target, ident) if n == main else d, 0o755) for n, d in files])
    return path


class Reuse(unittest.TestCase):
    def setUp(self):
        self.w = World(self)

    def ok(self, run):
        self.assertEqual(run["error"], "")
        return install.installed()[-1]

    def test_with_all_used_one_of_an_app_thats_gone_is_picked(self):
        w = self.w
        w.apple.fill(*FULL)
        for i in FULL[:7]:
            w.iphone.put(i)
        # An extension's own App ID isn't free while its app is there; nor is a wildcard anybody's.
        w.apple.ids[8] = portal.AppId("W", FULL[0] + ".Widget", "Widget", {}, 1900000001)
        w.apple.ids[9] = portal.AppId("*", "com.example.*", "Any", {}, 1900000002)
        w.answers["Not enough App IDs"] = lambda q: q["options"][-1]
        entry = self.ok(w.install(ipa("com.new.app", "New", extensions=["W"])))
        self.assertEqual([q["title"] for q in w.questions], ["Not enough App IDs"], "nothing about an App ID it uses up")
        self.assertEqual(w.questions[0]["options"], ["App7 (%s)" % FULL[7]])
        self.assertIn("used all 10 App IDs for this week. Another frees up on 2030-03-17. New can take the App ID of an "
                      "app that's no longer on this iPhone.", w.questions[0]["message"])
        self.assertEqual((entry.bundle_id, entry.original_id, entry.reused), (FULL[7], "com.new.app", True))
        self.assertEqual(w.apple.asked, [], "no App ID was made")
        read = w.iphone.installs[0]
        self.assertEqual({d.rsplit("/", 1)[-1]: p["CFBundleIdentifier"] for d, (p, _) in read.items()},
                         {"New.app": FULL[7], "W.appex": FULL[7] + ".W"})

    def test_the_same_app_again_updates_it_there(self):
        w = self.w
        w.apple.fill(*FULL)
        w.answers["Not enough App IDs"] = lambda q: q["options"][0]
        self.ok(w.install(ipa("com.new.app", "New")))
        entry = self.ok(w.install(ipa("com.new.app", "New", "2.0")))
        self.assertEqual((entry.bundle_id, entry.version, entry.reused), (FULL[0], "2.0", True))
        self.assertEqual((len(w.questions), list(w.iphone.apps)), (1, [FULL[0]]), "asked once, and one app")
        # Under its own App ID as well: that one is updated then.
        w.apple.ids.pop()
        w.iphone.apps.clear()
        w.answers.update(ONE_MORE)
        entry = self.ok(w.install(ipa("com.new.app", "New", "3.0")))
        self.assertEqual((entry.bundle_id, entry.reused), ("com.new.app." + TEAM, False))
        # Another app under that identifier isn't taken for it.
        self.assertIsNone(install.under_another("com.example.app0", TEAM))

    def test_closing_the_question_stops_quietly(self):
        self.w.apple.fill(*FULL)
        self.w.answers["Not enough App IDs"] = None
        run = self.w.install(ipa())
        self.assertEqual((run["error"], self.w.iphone.installs), ("Install cancelled.", []))
        self.assertNotIn("failed", [s["state"] for s in run["steps"]])

    def test_none_is_offered_when_all_are_in_use_or_the_apps_werent_read(self):
        w = self.w
        w.apple.fill(*FULL)
        for i in FULL:
            w.iphone.put(i)
        run = w.install(ipa())
        self.assertIn("used all 10 App IDs", run["error"])
        self.assertIsNotNone(run["guide"])
        w.iphone.apps.clear()

        def unread(s):
            raise OSError("no answer")
        w.patch(app_mod.services, "installed_apps", unread)
        self.assertIn("used all 10 App IDs", w.install(ipa())["error"])
        self.assertEqual(w.questions, [])

    def test_a_store_never_takes_one(self):
        """SideStore registers its own at its next refresh, and would be there
        twice."""
        self.w.apple.fill(*FULL)
        for path in (ipa("com.SideStore.SideStore", "SideStore"), ipa("com.rileytestut.AltStore", "AltStore")):
            self.assertIn("used all 10 App IDs", self.w.install(path)["error"])
        self.assertEqual(self.w.questions, [])

    def test_a_paid_team_has_no_limit(self):
        self.w.apple.fill(*FULL)
        self.w.apple.free = False
        self.assertEqual(self.ok(self.w.install(ipa())).bundle_id, "com.example.a." + TEAM)
        self.assertEqual(self.w.questions, [])

    def test_one_picked_under_customize(self):
        w = self.w
        w.apple.fill(*FULL[:3])
        entry = self.ok(w.install(ipa("com.new.app", "New"), app_id=FULL[1]))
        self.assertEqual((entry.bundle_id, entry.reused, w.questions, w.apple.asked), (FULL[1], True, [], []))
        # It's New's now: another app can't have it, and New can again.
        self.assertIn("New has the App ID that was picked for B", w.install(ipa("com.b", "B"), app_id=FULL[1])["error"])
        self.assertEqual(self.ok(w.install(ipa("com.new.app", "New", "2.0"), app_id=FULL[1])).version, "2.0")
        w.iphone.put(FULL[2])
        self.assertIn("%s has the App ID that was picked" % FULL[2], w.install(ipa("com.b", "B"), app_id=FULL[2])["error"])

    def test_who_uses_each(self):
        w = self.w
        w.apple.fill(*FULL[:4])
        w.iphone.put(FULL[0], "First")
        w.iphone.put("com.example.app1.OTHERTEAM0", "Another team's", team="OTHERTEAM0")
        self.ok(w.install(ipa("com.new.app", "New", extensions=["W"]), app_id=FULL[2]))
        w.apple.fill(FULL[2] + ".W")
        ids = [a.identifier for a in w.apple.ids]
        # Out of reach, siboot knows of its own apps alone.
        w.siboot.i["device"]["reach"] = None
        self.assertEqual(w.siboot.users_of(TEAM, ids), {FULL[2]: "New", FULL[2] + ".W": "New"})
        # In reach, it connects by itself, and asks for nothing.
        w.siboot.i["device"]["reach"] = "direct"
        self.assertEqual(w.siboot.users_of(TEAM, ids),
                         {FULL[0]: "First", FULL[1]: "", FULL[2]: "New", FULL[3]: "", FULL[2] + ".W": "New"})
        # A connection that fails there is no error either.
        w.siboot.device = lambda: 1 / 0
        self.assertEqual(w.siboot.users_of(TEAM, ids), {FULL[2]: "New", FULL[2] + ".W": "New"})


class Quiet(unittest.TestCase):
    """What the page reads by itself, with nobody asking for it."""

    def test_the_iphone_is_reached_without_a_question(self):
        w = World(self)
        app, seen = w.siboot, []

        def device(a):
            seen.append(a.mobile.can_ask())
            if fails:
                raise OSError("not there")
            return "a session"
        w.patch(app_mod.App, "device", device)
        for reach, fails, got in ((app_mod.DIRECT, False, "a session"), (app_mod.DIRECT, True, None), ("none", False, None)):
            app.i["device"]["reach"] = reach
            began = app.mobile.begin("Refreshing")
            self.assertTrue(app.mobile.can_ask())
            self.assertEqual(app.near(), got, (reach, fails))
            self.assertIs(app.mobile.action(), began, "the user's own goes on as it was")
        self.assertEqual(seen, [False, False], "and not tried where there's no way to it")
        app.session = "the open one"
        self.assertEqual(app.near(), "the open one")

    def test_only_a_download_may_be_stopped(self):
        app = World(self).siboot
        app.i["task"] = {"running": True}
        app.downloading("Player")(5, 10)
        self.assertEqual((app.i["task"]["stops"], app.i["task"]["progress"]), (True, 50))
        app.progress("Installing")
        self.assertEqual((app.i["task"]["stops"], app.i["task"]["progress"], app.i["task"]["status"]), (False, None, "Installing"))


class Extensions(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.answers.update(ONE_MORE)

    def test_an_app_id_each_when_ios_refuses_them(self):
        w = self.w
        shared = lambda signed: len(signed) > 1 and len(w.apple.ids) < 3
        w.iphone.refuse = lambda signed: "ApplicationVerificationFailed: 0xe8008015" if shared(signed) else ""
        w.answers["Its extensions were refused"] = app_mod.OWN_IDS
        run = w.install(ipa(extensions=["One", "Two"]))
        self.assertEqual(run["error"], "")
        q = w.questions[-1]
        self.assertIn("A has 2 extensions signed with the app's own profile, and it was refused that way.", q["message"])
        base = "com.example.a." + TEAM
        self.assertEqual(w.apple.asked, [base, base + ".One", base + ".Two"])
        profiles = {p["CFBundleIdentifier"]: install.bundle.profile_plist(d)["Entitlements"]["application-identifier"]
                    for p, d in w.iphone.installs[0].values()}
        self.assertEqual(profiles, {i: "%s.%s" % (TEAM, i) for i in w.apple.asked}, "each on a profile of its own")
        entry = install.installed()[0]
        self.assertEqual(sorted(entry.ids.values()), [base + ".One", base + ".Two"])
        # Its extensions share the app's groups.
        self.assertEqual({tuple(g) for g in w.apple.groups.values()}, {("group." + base,)})
        # A refresh gets a new profile for each.
        w.later(3)
        before = len(w.iphone.profiles)
        self.assertEqual(w.task(lambda a: a.refresh()), ("", "Refreshed A."))
        self.assertEqual((len(w.iphone.installs), before), (1, 3))
        self.assertEqual(sorted(install.bundle.profile_plist(p)["Entitlements"]["application-identifier"][11:]
                                for p in w.iphone.profiles), [base, base + ".One", base + ".Two"], "the old ones went")

    def test_said_no_or_for_another_reason(self):
        w = self.w
        w.iphone.refuse = lambda signed: "ApplicationVerificationFailed"
        w.answers["Its extensions were refused"] = None
        self.assertIn("iOS refused the app's signature", w.install(ipa(extensions=["One"]))["error"])
        self.assertEqual(len(w.questions), 2)
        # With no extension, or for the disk's sake, nothing is asked.
        self.assertIn("iOS refused the app's signature", w.install(ipa())["error"])
        w.iphone.refuse = lambda signed: "no space left on device"
        self.assertIn("wouldn't install the app", w.install(ipa(extensions=["One"]))["error"])
        self.assertEqual(len(w.questions), 2)
        w.iphone.refuse = lambda signed: "This device has reached the maximum number of installed apps using a free developer profile"
        self.assertIn("three apps", w.install(ipa(extensions=["One"]))["error"])

    def test_never_the_same_identifier_twice(self):
        of = lambda at, bid, kind: install.bundle.Bundle("Payload/A.app" + at, kind, bid, "X", "1", "X", {})
        main = of("", "com.a", install.bundle.APP)
        exts = [of("/PlugIns/%d.appex" % n, i, install.bundle.EXTENSION) for n, i in enumerate((
            "com.other.Widget", "org.other.Widget", "com.a.Share"))]
        got = install.identifiers([main] + exts, main, "com.a.T")
        self.assertEqual(sorted(got.values()), ["com.a.T", "com.a.T.Share", "com.a.T.Widget", "com.a.T.Widget2"])
        # Installed before: they stay what they were, as what they saved goes by it.
        before = {exts[0].dir: "com.a.T.Widget2", exts[1].dir: "com.a.T.Widget", exts[2].dir: "com.old.Share"}
        got = install.identifiers([main] + exts, main, "com.a.T", before)
        self.assertEqual([got[e.dir] for e in exts], ["com.a.T.Widget2", "com.a.T.Widget", "com.a.T.Share"])


class RefusedCertificate(unittest.TestCase):
    """iOS takes nothing signed with the certificate any more."""
    WHY = ("ApplicationVerificationFailed: Failed to verify code signature: 0xe8008018 (The identity used to sign the "
           "executable is no longer valid.)")
    ASKED = "Its certificate was refused"

    def setUp(self):
        self.w = w = World(self)
        w.answers.update(ONE_MORE)
        self.revoked, self.listed, self.good = [], ["SERIAL"], set()
        w.apple.certificate_list = lambda team, key=None: portal.CertList(
            [portal.CertSummary(s, "siboot", 0, False) for s in self.listed])
        w.apple.revoke = self.revoke
        w.iphone.refuse = lambda signed: "" if w.apple.cert.serial in self.good else self.WHY

    def revoke(self, team, serial):
        """Apple's next certificate is another one, which iOS takes."""
        self.revoked.append(serial)
        self.listed.remove(serial)
        self.renew()

    def renew(self):
        old = self.w.apple.cert
        self.w.apple.cert = portal.DevCert(old.der, old.key, "SECOND", "MACHINE")
        self.good.add("SECOND")

    def test_a_new_one_is_made_on_a_yes(self):
        w = self.w
        w.answers[self.ASKED] = app_mod.NEW_CERTIFICATE
        # The extension has nothing to do with it: nothing is asked about it.
        self.assertEqual(w.install(ipa(extensions=["One"]))["error"], "")
        self.assertEqual([q["title"] for q in w.questions if q["title"] == self.ASKED], [self.ASKED])
        self.assertIn("Apps signed with it stop opening", w.questions[-1]["message"])
        self.assertEqual((self.revoked, len(w.iphone.installs)), (["SERIAL"], 1))

    def test_nothing_is_revoked_without_a_yes(self):
        w = self.w
        w.answers[self.ASKED] = None
        self.assertIn("iOS says the certificate that signed it is no longer valid", w.install(ipa())["error"])
        self.assertEqual((self.revoked, w.iphone.installs), ([], []))

    def test_one_apple_no_longer_lists_is_only_replaced(self):
        w = self.w
        self.listed.clear()
        w.answers[self.ASKED] = lambda q: self.renew() or app_mod.NEW_CERTIFICATE
        self.assertEqual(w.install(ipa())["error"], "")
        self.assertEqual((self.revoked, len(w.iphone.installs)), ([], 1))

    def test_asked_once(self):
        w = self.w
        w.answers[self.ASKED] = app_mod.NEW_CERTIFICATE
        w.iphone.refuse = lambda signed: self.WHY
        self.assertIn("no longer valid", w.install(ipa())["error"])
        self.assertEqual((self.revoked, [q["title"] for q in w.questions].count(self.ASKED)), (["SERIAL"], 1))

    def test_ones_own_certificate_is_theirs_to_replace(self):
        with self.assertRaises(app_mod.Failure) as e:
            self.w.siboot._certificate_refused(object(), install.CertificateRefused())
        self.assertEqual(str(e.exception), app_mod.OWN_REFUSED)
        self.assertEqual(self.w.questions, [])


class BannedProfile(unittest.TestCase):
    """Apple has banned the profile that signed it (#30)."""
    WHY = ("ApplicationVerificationFailed: Failed to verify code signature: 0xe8008024 (The provisioning profile is "
           "banned.)")

    def setUp(self):
        self.w = World(self)
        self.w.answers.update(ONE_MORE)

    def test_its_extensions_arent_blamed(self):
        """More App IDs would be spent on an install that can't work."""
        w = self.w
        w.iphone.refuse = lambda signed: self.WHY
        error = w.install(ipa(extensions=["One", "Two"]))["error"]
        self.assertEqual(error, str(install.ProfileBanned()))
        self.assertIn("another Apple ID", error)
        self.assertEqual(w.apple.asked, ["com.example.a." + TEAM])
        self.assertNotIn("Its extensions were refused", [q["title"] for q in w.questions])
        self.assertFalse(os.path.exists(install.signed_path()))

    def test_a_refresh_says_it_too(self):
        w = self.w
        self.assertEqual(w.install(ipa())["error"], "")
        w.iphone.refuse = lambda signed: self.WHY
        error, _ = w.task(lambda a: a.refresh(None, True))
        self.assertIn(str(install.ProfileBanned()), error)


class Groups(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.answers.update(ONE_MORE)

    def rights(self, n=-1):
        p, profile = self.w.iphone.installs[n][min(self.w.iphone.installs[n], key=len)]
        return p, install.bundle.profile_plist(profile)["Entitlements"]

    def test_all_of_an_apps_groups_are_kept(self):
        path = signed_groups(ipa(), "group.com.example.a", "group.com.example.shared")
        self.assertEqual(self.w.install(path)["error"], "")
        plist, rights = self.rights()
        own, its = "group.com.example.a." + TEAM, "group.com.example.shared." + TEAM
        self.assertEqual(sorted(rights[GROUPS]), sorted(["group.com.example.a.%s" % TEAM, its]))
        self.assertEqual(plist["ALTAppGroups"], [its, own])
        self.assertEqual(install.installed()[0].groups, [own, its])

    def test_one_the_team_refuses_leaves_the_others(self):
        self.w.apple.refuses_groups = ("group.com.example.shared." + TEAM,)
        path = signed_groups(ipa("com.b", "B"), "group.x", "group.com.example.shared")
        self.assertEqual(self.w.install(path)["error"], "")
        self.assertEqual(install.installed()[0].groups, ["group.com.b." + TEAM, "group.x." + TEAM])

    def test_madeira_has_none_and_a_store_its_own_alone(self):
        for bid, name, groups in (("com.willfaust.madeora", "Madeira", []),
                                  ("com.SideStore.SideStore", "SideStore", ["group.com.SideStore.SideStore." + TEAM])):
            self.w.install(signed_groups(ipa(bid, name), "group.more"))
            self.assertEqual(install.installed()[-1].groups, groups, name)


class Copies(unittest.TestCase):
    """LiveContainer 2 and 3, made of LiveContainer's own IPA."""

    def setUp(self):
        self.w = World(self)
        self.w.answers.update(ONE_MORE)

    def lc(self, version="3.7"):
        return ipa("com.kdt.livecontainer", "LiveContainer", version, extensions=["LiveProcess"], extra={
            "CFBundleURLTypes": [{"CFBundleURLSchemes": ["livecontainer"]}]})

    def test_a_copy_shares_livecontainers_apps(self):
        w = self.w
        self.assertIn("Install LiveContainer with this Apple ID first", w.install(self.lc(), copy="LiveContainer2")["error"])
        self.assertEqual(w.install(self.lc())["error"], "")
        self.assertEqual(w.install(self.lc(), copy="LiveContainer2")["error"], "")
        first, second = install.installed()
        self.assertEqual((second.copy, second.original_id, second.name), (
            "LiveContainer2", "com.kdt.LiveContainer2", "LiveContainer2"))
        self.assertEqual(second.bundle_id, "com.kdt.LiveContainer2." + TEAM)
        self.assertEqual(second.groups, first.groups, "it finds LiveContainer's apps through its group")
        plist = w.iphone.installs[1]["Payload/LiveContainer.app"][0]
        self.assertEqual(plist["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["livecontainer2"])
        self.assertEqual(len(w.iphone.apps), 2)

    def test_livecontainer_keeps_to_its_own_group(self):
        # It comes signed with these two, and with one of them it would look for what it shares there.
        stores = ("group.com.SideStore.SideStore", "group.com.rileytestut.AltStore")
        w = self.w
        self.assertEqual(w.install(signed_groups(self.lc(), *stores))["error"], "")
        own = "group.com.kdt.livecontainer." + TEAM
        self.assertEqual(install.installed()[0].groups, [own])
        plist = w.iphone.installs[0]["Payload/LiveContainer.app"][0]
        self.assertNotIn("ALTAppGroups", plist)
        # A copy gets every group the installed one has, in its order.
        has = ["%s.%s" % (g, TEAM) for g in stores[::-1]] + [own]
        w.iphone.apps["com.kdt.livecontainer." + TEAM]["Entitlements"]["com.apple.security.application-groups"] = has
        self.assertEqual(w.install(self.lc(), copy="LiveContainer2")["error"], "")
        self.assertEqual(install.installed()[1].groups, has)
        # One LiveContainer made itself comes signed with the groups the two share.
        made = signed_groups(ipa("com.kdt.LiveContainer3", "LiveContainer3", extra={
            "CFBundleURLTypes": [{"CFBundleURLSchemes": ["livecontainer3"]}]}), stores[0])
        self.assertEqual(w.install(made)["error"], "")
        self.assertEqual(install.installed()[2].groups, ["%s.%s" % (stores[0], TEAM)])

    def test_what_was_changed_in_livecontainer_doesnt_reach_a_copy(self):
        w = self.w
        w.install(self.lc())
        run = w.install(self.lc(), copy="LiveContainer2", bundle_id="com.mine.lc", name="Mine", no_url_schemes=True,
                        files_access=True)
        self.assertEqual(run["error"], "")
        second = install.installed()[1]
        self.assertEqual((second.bundle_id, second.name), ("com.kdt.LiveContainer2." + TEAM, "LiveContainer2"))
        plist = w.iphone.installs[1]["Payload/LiveContainer.app"][0]
        self.assertEqual(plist["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["livecontainer2"])
        self.assertIs(plist["UIFileSharingEnabled"], True, "the rest does")

    def test_which_livecontainer_it_is(self):
        class App:
            def __init__(self, id, *schemes):
                self.id, self.info = id, {"CFBundleURLTypes": [{"CFBundleURLSchemes": list(schemes)}]}
        for app, number in ((App("com.kdt.livecontainer"), 1), (App("com.kdt.LiveContainer2"), 2),
                            (App("com.mine.lc", "livecontainer3"), 3), (App("com.mine.lc", "sidestore", "livecontainer"), 1),
                            (App("com.example.a", "a"), 0)):
            self.assertEqual(install.livecontainer(app), number, app.id)

    def test_both_are_updated_from_one_source(self):
        w = self.w
        w.install(self.lc())
        w.install(self.lc(), copy="LiveContainer3")
        new = self.lc("3.8")
        w.source(("com.kdt.livecontainer", "LiveContainer", [("3.8", "https://example.com/lc.ipa")]))
        w.serve({"https://example.com/lc.ipa": new})
        updates = w.siboot.snapshot()["updates"]
        self.assertEqual(sorted((u["bundle_id"], u["have"], u["mine"]) for u in updates), [
            ("com.kdt.LiveContainer3.%s" % TEAM, "3.7", True), ("com.kdt.livecontainer.%s" % TEAM, "3.7", True)])
        self.assertEqual(w.task(lambda a: a.update_apps()), ("", "Updated LiveContainer, LiveContainer3."))
        self.assertEqual([(e.copy, e.version) for e in install.installed()], [("", "3.8"), ("LiveContainer3", "3.8")])
        self.assertEqual(w.siboot.snapshot()["updates"], [])


class LostAnswer(unittest.TestCase):
    """iOS installed the app, and the connection went before it said so."""

    def setUp(self):
        self.w = World(self)
        self.w.answers.update(ONE_MORE)

    def test_it_is_looked_for_not_installed_again(self):
        w = self.w
        w.iphone.lost = 1
        self.assertEqual(w.install(ipa())["error"], "")
        self.assertEqual(len(w.iphone.installs), 1)
        # The same version again: told by its new folder.
        w.iphone.lost = 1
        self.assertEqual(w.install(ipa())["error"], "")
        self.assertEqual(len(w.iphone.installs), 2)

    def test_when_it_isnt_there(self):
        w = self.w

        def nothing(session, path, status):
            raise app_mod.services.InstallUnconfirmed()
        w.patch(app_mod.services, "install", nothing)
        self.assertIn("The connection to the iPhone was lost while iOS installed A, and it isn't there yet",
                      w.install(ipa())["error"])
        self.assertEqual(install.installed(), [])

    def test_cancel_ends_the_look(self):
        w = self.w
        w.patch(app_mod, "CONFIRM_FOR", 30)

        def nothing(session, path, status):
            raise app_mod.services.InstallUnconfirmed()

        def asked(session):
            if w.siboot.snapshot()["run"]["status"] == "Checking whether it was installed":
                w.siboot.cancel_install()
            return []
        w.patch(app_mod.services, "install", nothing)
        w.patch(app_mod.services, "installed_apps", asked)
        began = time.monotonic()
        self.assertEqual(w.install(ipa())["error"], "Install cancelled.")
        while w.siboot.busy_lock.locked() and time.monotonic() < began + 10:
            time.sleep(0.01)
        self.assertFalse(w.siboot.busy_lock.locked())

    def test_how_long_it_is_looked_for(self):
        # An iPhone 11 Pro was done with Duolingo, 199.7 MB, 83 s after it was sent (#30).
        self.w.end()
        self.assertGreater(app_mod.confirm_for(199.7e6), 150)
        self.assertEqual((app_mod.confirm_for(0), app_mod.confirm_for(4e9)), (app_mod.CONFIRM_FOR, app_mod.CONFIRM_MOST))

    def test_what_counts_as_there(self):
        p = install.Prepared(bundle_id="a", shown_version="2.0", number="5")
        app = {"CFBundleIdentifier": "a", "CFBundleShortVersionString": "2.0", "CFBundleVersion": "5",
               "ProfileValidated": True, "Path": "/x/2/A.app"}
        old = dict(app, Path="/x/1/A.app")
        for before, now, came in (([], app, True), ([old], app, True), ([app], app, False), ([old], old, False),
                                  ([], dict(app, CFBundleVersion="4"), False), ([], dict(app, ProfileValidated=False), False),
                                  ([dict(old, Path=None)], app, False), ([], dict(app, CFBundleIdentifier="b"), False)):
            self.assertIs(install.landed(p, before, [now]), came, (before, now))


class Watch(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.answers.update(ONE_MORE)
        self.sent = []

        def send(session, path, ask_trust, installing):
            ask_trust()
            installing()
            self.sent.append(self.w.iphone.read(path))
        self.w.patch(watch, "install", send)

    def test_only_when_its_wanted(self):
        w = self.w
        w.iphone.watches = ["WATCH-1"]
        run = w.install(ipa(watch=True))
        self.assertEqual((run["error"], self.sent), ("", []))
        self.assertIn("turn on Install on Apple Watch under Customize", run["done"]["notes"][0])
        self.assertEqual(len(w.iphone.installs[0]), 1, "left out of the app")
        w.iphone.watches = []
        run = w.install(ipa(watch=True), watch=True)
        self.assertEqual(run["done"]["notes"], ["Its Apple Watch app was left out: no paired Apple Watch was found."])

    def test_on_the_watch_with_an_app_id_of_its_own(self):
        w = self.w
        w.iphone.watches = ["WATCH-1"]
        run = w.install(ipa(watch=True), watch=True)
        self.assertEqual((run["error"], run["done"]["notes"]), ("", []))
        self.assertEqual(w.apple.asked, ["com.example.a." + TEAM, "com.example.a.%s.watchkitapp" % TEAM])
        self.assertIn(("WATCH-1", portal.WATCH), w.apple.devices)
        plist, profile = self.sent[0]["Payload/A.app/Watch/W.app"]
        self.assertEqual((plist["CFBundleIdentifier"], plist["WKCompanionAppBundleIdentifier"]),
                         ("com.example.a.%s.watchkitapp" % TEAM, "com.example.a." + TEAM))
        self.assertEqual(install.bundle.profile_plist(profile)["Platform"], [portal.WATCH])
        entry = install.installed()[0]
        self.assertEqual(entry.watch_until, entry.expires)
        self.assertFalse(os.path.exists(install.signed_path()))

        # Refreshed: the iPhone's app gets a profile alone; the Watch's is sent again once its own runs out.
        w.patch(install, "now", lambda: entry.watch_until - 6 * 86400)
        w.later(1)
        self.assertEqual(w.task(lambda a: a.refresh())[0], "")
        self.assertEqual((len(w.iphone.installs), len(self.sent)), (1, 1))
        w.patch(install, "now", lambda: entry.watch_until - 86400)
        self.assertEqual(w.task(lambda a: a.refresh())[0], "")
        self.assertEqual((len(w.iphone.installs), len(self.sent)), (1, 2))
        self.assertGreater(install.installed()[0].watch_until, entry.watch_until)

    def test_its_app_ids_are_counted_before_it_signs(self):
        w = self.w
        w.iphone.watches = ["WATCH-1"]
        w.install(ipa(watch=True, extensions=["Widget"]), watch=True, own_ids=True)
        self.assertIn("A uses 3 of your 10 App IDs left this week.", w.questions[0]["message"])

    def test_a_watch_out_of_reach_leaves_the_app(self):
        w = self.w
        w.iphone.watches = ["WATCH-1"]

        def gone(*a):
            raise OSError("no route")
        w.patch(watch, "install", gone)
        run = w.install(ipa(watch=True), watch=True)
        self.assertEqual(run["error"], "")
        self.assertIn("Unlock the Watch, keep it close", run["done"]["notes"][0])
        self.assertEqual(install.installed()[0].watch_until, 0)
        # A refresh tries again, without installing the app on the iPhone again.
        w.patch(watch, "install", lambda *a: self.sent.append(a))
        w.later(1)
        self.assertEqual(w.task(lambda a: a.refresh())[0], "")
        self.assertEqual((len(w.iphone.installs), len(self.sent)), (1, 1))
        self.assertGreater(install.installed()[0].watch_until, 0)

    def test_a_watch_too_old_isnt_asked_again(self):
        w = self.w
        w.iphone.watches, tries = ["WATCH-1"], []

        def old(*a):
            tries.append(a)
            raise watch.TooOld("Watch4 doesn't run this app")
        w.patch(watch, "install", old)
        run = w.install(ipa(watch=True), watch=True)
        self.assertEqual(run["done"]["notes"], ["Its Apple Watch app doesn't run on this Watch."])
        w.later(1)
        self.assertEqual(w.task(lambda a: a.refresh())[0], "")
        self.assertEqual(len(tries), 1)

    def test_a_paid_teams_is_sent_alone_too(self):
        w = self.w
        w.iphone.watches, w.apple.free = ["WATCH-1"], False
        run = w.install(ipa(watch=True), watch=True)
        self.assertEqual((run["error"], run["done"]["notes"], self.sent), ("", [], []))
        entry = install.installed()[0]
        w.patch(install, "now", lambda: entry.watch_until - 86400)
        w.later(1)
        self.assertEqual(w.task(lambda a: a.refresh())[0], "")
        self.assertEqual((len(w.iphone.installs), len(self.sent)), (1, 1))


if __name__ == "__main__":
    unittest.main()
