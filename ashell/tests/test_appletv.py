"""Tools › Apple TV with an Apple TV of its own (mock_tv.py) and Apple stood in
for (standins.py): paired by the code it shows, apps signed for it, installed,
refreshed and deleted; one that moved, another device in its place, one that's
off; a lost answer; App IDs shared with the iPhone's apps.

    python3 -I tests/test_appletv.py"""

import contextlib
import io
import os
import plistlib
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
import mock_tv  # noqa: E402
import standins  # noqa: E402
from siboot import app as app_mod, appletv, catalog, install, main, sidebyside, state, web  # noqa: E402
from siboot.apple import portal  # noqa: E402
from siboot.device import rppairing, services, session  # noqa: E402
from siboot.pairing import mdns, netinfo  # noqa: E402
from siboot.sign import bundle  # noqa: E402

TEAM = standins.TEAM
TVOS = {"CFBundleSupportedPlatforms": ["AppleTVOS"], "UIDeviceFamily": [3], "MinimumOSVersion": "17.0"}


def ipa(bid="com.example.a", name="A", version="1.0", extensions=(), **extra):
    return standins.ipa(bid, name, version, extensions, extra=dict(TVOS, **extra))


class Stack:
    """The tunnel's TCP stack, which nothing here goes through."""

    def __init__(self, *_):
        pass

    def connect(self, port):
        self.port = port
        return self

    def deliver(self, packet):
        pass

    def link_down(self, why):
        pass

    def close(self):
        pass


class Case(unittest.TestCase):
    def setUp(self):
        helpers.rmtree(state.home())
        self.names = mock_tv.Names()
        self.addCleanup(self.names.close)
        self.on, self.w = {}, standins.World(self)
        self.tv = self.turn_on()
        w, self.there = self.w, lambda s: self.on[s.udid][1] if s.udid in self.on else self.w.iphone
        udid_at = lambda port: next(tv for tv, _ in self.on.values() if tv.port == port)
        for owner, name, value in (
                (netinfo, "networks", lambda: [dict(mock_tv.NETWORK)]), (mdns, "PORT", self.names.port),
                (appletv, "LOOK", .3), (appletv, "SETTLES", (.01, .01)), (rppairing, "DIAL", .5), (session, "Stack", Stack),
                (session.tls_psk, "connect", lambda sock, psk: (mock_tv.Plain(sock), mock_tv.Plain(sock))),
                (session.xpc, "rsd_handshake", lambda s, uuid: ({}, dict(udid_at(s.port).properties))),
                (services, "device_values", lambda s: {"DeviceName": self.on[s.udid][0].name}),
                (services, "developer_mode", lambda s: True),
                (services, "installed_apps", lambda s: list(self.there(s).apps.values())),
                (services, "install", lambda s, path, status: self.there(s).install(s, path, status)),
                (services, "uninstall", lambda s, bundle_id: self.there(s).apps.pop(bundle_id)),
                (services, "profiles", lambda s: list(self.there(s).profiles)),
                (services, "remove_profile", lambda s, uuid: self.there(s).remove_profile(s, uuid)),
                (services, "install_profile", lambda s, p: self.there(s).profiles.append(p))):
            w.patch(owner, name, value)
        w.answers["Living Room"] = "123456"
        w.answers["Use an App ID?"] = True

    def turn_on(self, *args, **kw):
        tv = mock_tv.TV(self.names, *args, **kw)
        self.on[tv.udid] = tv, standins.IPhone()
        self.addCleanup(tv.stop)
        return tv

    def did(self, action, **args):
        """What the tap on the page comes to: the task's (error, result)."""
        app = self.w.siboot
        answer = web.action(app, dict(args, action="tv", do=action), None)
        self.assertTrue(answer["ok"], answer)
        if "message" in answer:
            return "", answer["message"]
        self.w.wait(lambda: app.snapshot()["task"]["running"])
        t = app.snapshot()["task"]
        return t["error"], t["result"]

    def paired(self):
        self.assertEqual(self.did("pair"), ("", "Paired with Living Room."))
        return self.shown()["id"]

    def shown(self, n=0):
        return self.w.siboot.snapshot()["tvs"][n]

    def pick(self, path):
        """The IPA picked on the page."""
        part = os.path.join(catalog.downloads_dir(), app_mod.CUSTOM_PART)
        os.makedirs(os.path.dirname(part), exist_ok=True)
        with open(path, "rb") as f, open(part, "wb") as to:
            to.write(f.read())
        self.w.siboot.set_custom(part)

    def put(self, ident, *args, **kw):
        self.pick(ipa(*args, **kw))
        return self.did("install", id=ident)

    @property
    def box(self):
        """What the Apple TV has."""
        return self.on[self.tv.udid][1]


class Pairing(Case):
    def test_it_is_paired_by_its_code(self):
        self.assertEqual(self.w.siboot.snapshot()["tvs"], [])
        ident = self.paired()
        self.assertEqual(self.shown(), {"id": ident, "name": "Living Room", "model": "AppleTV14,1", "tvos": "26.1", "apps": []})
        q = self.w.questions[0]
        self.assertEqual((q["kind"], q["title"], q["message"]), ("pin", "Living Room", "Type the code the Apple TV shows."))
        self.assertEqual((self.tv.shown, len(self.tv.known)), (["123456"], 1))
        there = state.path(os.path.join("apple-tv", ident, "pairing.plist"))
        self.assertEqual(stat.S_IMODE(os.stat(there).st_mode), 0o600)
        self.assertEqual([t.json() for t in appletv.saved()], [self.shown()], "kept for the next time")
        self.assertTrue(appletv.saved()[0].proves)
        # Its address and UDID are nobody's business: not the page's, nor the log's.
        said = repr(self.w.siboot.snapshot())
        self.assertNotIn(self.tv.udid, said)
        self.assertNotIn("127.0.0.1", repr(self.w.siboot.snapshot()["tvs"]))

    def test_a_wrong_code_asks_for_the_new_one(self):
        codes = iter(["1", "", "12 34 56"])
        self.w.answers["Living Room"] = lambda q: next(codes)
        self.assertEqual(self.did("pair"), ("Pairing cancelled.", ""), "nothing typed is a Cancel")
        codes = iter(["1", "12 34 56"])
        self.assertEqual(self.did("pair"), ("", "Paired with Living Room."))
        self.assertEqual(self.w.questions[-1]["message"], "That wasn't the code. Type the new one the Apple TV shows.")
        self.assertEqual(len(self.tv.known), 1)

    def test_three_wrong_codes_are_the_end(self):
        self.w.answers["Living Room"] = "000000"
        self.assertEqual(self.did("pair"), (appletv.WRONG, ""))
        self.assertEqual((len(self.tv.shown), self.w.siboot.snapshot()["tvs"]), (3, []))

    def test_a_pause_it_wants_is_waited_for(self):
        """As Apple's own side does it after a wrong code (CoreUtils, macOS 27.3)."""
        waited = []
        self.w.patch(rppairing, "sleep", waited.append)
        self.tv.pauses = [1, 2]
        self.assertEqual(self.did("pair"), ("", "Paired with Living Room."))
        self.assertEqual((waited, len(self.tv.shown)), ([1, 2], 1))
        self.tv.pauses = [600]
        self.assertEqual(self.did("pair"), (appletv.UNFINISHED, ""))
        self.assertEqual(waited, [1, 2], "ten minutes are for the user to wait")

    def test_one_that_refuses(self):
        self.tv.refuses = b"\x07"
        self.assertEqual(self.did("pair"), (appletv.UNFINISHED, ""))

    def test_none_is_ready_or_no_network(self):
        self.tv.code = ""
        self.assertIn("siboot found no Apple TV that's ready to pair.", self.did("pair")[0])
        self.w.patch(netinfo, "networks", lambda: [])
        self.assertEqual(self.did("pair")[0], appletv.NO_WIFI)

    def test_one_of_two(self):
        other = self.turn_on("Bedroom", "00008110-BED", code="77")
        self.w.answers.update({"Which Apple TV?": lambda q: next(o for o in q["options"] if o.startswith("Bedroom")),
                               "Bedroom": "77"})
        self.assertEqual(self.did("pair"), ("", "Paired with Bedroom."))
        self.assertEqual((len(other.known), self.tv.known), (1, []))
        self.w.answers["Which Apple TV?"] = None
        self.assertEqual(self.did("pair")[0], "Pairing cancelled.")

    def test_paired_again_it_keeps_its_apps(self):
        ident = self.paired()
        self.assertEqual(self.put(ident), ("", "A is on Living Room."))
        self.tv.known.clear()
        self.assertEqual(self.did("refresh", id=ident)[0], "Living Room no longer accepts siboot's pairing. Pair it again.")
        self.assertEqual(self.paired(), ident)
        self.assertEqual(self.did("refresh", id=ident), ("", "Refreshed A."))

    def test_developer_mode_off(self):
        asked = []
        self.w.patch(services, "developer_mode", lambda s: False)
        self.w.patch(services, "developer_mode_request", lambda s, what: asked.append(what))
        self.assertIn("Turn on Developer Mode there too", self.did("pair")[1])
        self.assertEqual(asked, [services.SHOW_DEVELOPER_MODE])

    def test_it_does_not_answer_right_after(self):
        tries, real = [], appletv.AppleTV.connect

        def connect(tool, tv):
            tries.append(1)
            if len(tries) < 3:
                raise appletv.TVError("not yet")
            return real(tool, tv)
        self.w.patch(appletv.AppleTV, "connect", connect)
        self.assertEqual(self.did("pair"), ("", "Paired with Living Room."))
        self.w.patch(appletv.AppleTV, "connect", lambda tool, tv: tries.clear() or connect(tool, tv))
        self.assertIn("it doesn't answer yet", self.did("pair")[1])
        self.assertEqual(len(self.w.siboot.snapshot()["tvs"]), 1)


class Where(Case):
    def test_it_moved(self):
        ident = self.paired()
        self.tv.stop()
        self.tv.start()
        self.assertEqual(self.put(ident), ("", "A is on Living Room."))
        asked = self.names.asked
        self.assertEqual(self.did("refresh", id=ident), ("", "Refreshed A."))
        self.assertEqual(self.names.asked, asked, "found where it was last, with nobody else asked")
        # Its address is some other device's now, or nobody's.
        self.w.siboot.tv.tvs[0].save(host="127.0.0.77", port=self.tv.port)
        self.assertEqual(self.did("refresh", id=ident), ("", "Refreshed A."))

    def test_off(self):
        ident = self.paired()
        self.tv.stop()
        self.assertEqual(self.put(ident)[0],
                         "Living Room doesn't answer. Turn it on, on the same Wi-Fi as this iPhone, then try again.")

    def test_another_device_in_its_place(self):
        ident = self.paired()
        self.tv.identified, told = False, self.tv.told      # it has the key's owner's address, not the key
        self.assertIn("doesn't answer", self.put(ident)[0])
        self.assertEqual((self.tv.told, self.box.installs), (told, []), "it's told nothing")

    def test_one_that_never_proves_itself(self):
        self.tv.identified = False
        ident = self.paired()
        self.assertFalse(appletv.saved()[0].proves)
        self.assertEqual(self.put(ident), ("", "A is on Living Room."))


class Apps(Case):
    def test_from_install_to_goodbye(self):
        ident = self.paired()
        self.assertEqual(self.put(ident), ("", "A is on Living Room."))
        plist, profile = self.box.installs[0]["Payload/A.app"]
        self.assertEqual(plist["CFBundleIdentifier"], "com.example.a." + TEAM)
        self.assertEqual(bundle.profile_plist(profile)["Platform"], [portal.TV])
        self.assertEqual(self.w.apple.devices, [(self.tv.udid, portal.TV)])
        self.assertEqual((install.installed(), self.w.iphone.installs), ([], []), "nothing on this iPhone")
        a, = self.shown()["apps"]
        self.assertEqual((a["bundle_id"], a["original_id"], a["name"], a["version"]),
                         ("com.example.a." + TEAM, "com.example.a", "A", "1.0"))
        # The next one takes its place.
        self.assertEqual(self.put(ident, version="2.0"), ("", "A is on Living Room."))
        self.assertEqual([x["version"] for x in self.shown()["apps"]], ["2.0"])
        self.assertEqual(len(self.w.apple.ids), 1)
        # A refresh sends a new profile, and no app.
        before = self.shown()["apps"][0]["expires"]
        self.w.later(3)
        self.assertEqual(self.did("refresh"), ("", "Refreshed A."))
        self.assertEqual((self.shown()["apps"][0]["expires"] - before, len(self.box.installs)), (3 * 86400, 2))
        self.assertEqual(len(self.box.profiles), 1, "the old ones are gone")
        # Signed again: from the IPA siboot kept, whatever was picked since.
        self.pick(ipa("com.example.b", "B"))
        self.assertEqual(self.did("refresh", id=ident, bundle_id=a["bundle_id"], again=True), ("", "Refreshed A."))
        self.assertEqual(self.box.installs[-1]["Payload/A.app"][0]["CFBundleShortVersionString"], "2.0")
        self.assertEqual(self.did("delete", id=ident, bundle_id=a["bundle_id"]), ("", "Deleted."))
        self.assertEqual((self.box.apps, self.shown()["apps"]), ({}, []))
        self.assertIn("there's nothing to refresh", self.did("refresh")[0])
        self.assertEqual(self.did("forget", id=ident)[1], "Living Room is forgotten. Its apps stay on it until they run out.")
        self.assertEqual((self.w.siboot.snapshot()["tvs"], appletv.saved()), ([], []))
        self.assertEqual(self.did("refresh", id=ident)[0], appletv.GONE)

    def test_the_app_of_the_iphone_stays_apart(self):
        """The same app on both: one App ID, two IPAs, two sets of choices."""
        w, ident = self.w, self.paired()
        self.assertEqual(w.install(standins.ipa(), name="Phone")["error"], "")
        self.pick(ipa())
        w.siboot.customizer.kept(catalog.CUSTOM).change({"name": "Telly"})
        self.assertEqual(self.did("install", id=ident), ("", "Telly is on Living Room."))
        self.assertEqual(len(w.apple.ids), 1)
        here, there = install.installed()[0], w.siboot.tv.apps()[0]
        self.assertEqual((os.path.basename(here.ipa), os.path.basename(there.ipa)),
                         ("Custom (com.example.a).ipa", "Apple TV (com.example.a).ipa"))
        w.siboot.customizer.kept(catalog.CUSTOM).forget()
        self.assertEqual(self.did("refresh", again=True), ("", "Refreshed Telly."))
        self.assertEqual(self.box.installs[-1]["Payload/A.app"][0]["CFBundleDisplayName"], "Telly")
        self.assertEqual(w.task(lambda a: a.refresh(None, True)), ("", "Refreshed Phone."))
        self.assertEqual(w.iphone.installs[-1]["Payload/A.app"][0]["CFBundleDisplayName"], "Phone")

    def test_what_does_not_go_there(self):
        ident = self.paired()
        self.pick(standins.ipa())
        self.assertEqual(self.did("install", id=ident)[0], "A isn't an Apple TV app.")
        self.assertEqual(self.put(ident, MinimumOSVersion="27.0")[0],
                         "A needs tvOS 27.0 or later, and this Apple TV runs tvOS 26.1.")
        self.w.siboot.customizer.kept(catalog.CUSTOM).change({"minimum_os": "17.0"})
        self.assertEqual(self.did("install", id=ident), ("", "A is on Living Room."))

    def test_a_tvos_app_stays_off_iphones(self):
        self.pick(ipa())
        said = "A is an Apple TV app. Install it from Tools › Apple TV."
        with self.assertRaisesRegex(app_mod.Failure, said):
            self.w.siboot.start_install()
        with self.assertRaisesRegex(sidebyside.SideError, said):
            self.w.siboot.side.start({"app": catalog.CUSTOM, "by_ip": False})
        self.assertEqual(self.w.task(lambda a: a.custom_into_livecontainer())[0], said)

    def test_a_lost_answer(self):
        ident = self.paired()
        self.box.lost = 1
        self.assertEqual(self.put(ident), ("", "A is on Living Room."))
        self.box.lost, real = 1, self.box.install

        def lost(s, path, status):
            raise services.InstallUnconfirmed()
        self.box.install = lost
        self.assertIn("The connection to the Apple TV was lost while it installed A", self.put(ident, version="2.0")[0])
        self.box.install = real
        self.assertEqual(self.shown()["apps"][0]["version"], "1.0")

    def test_tvos_refuses_its_extensions(self):
        ident = self.paired()
        self.box.refuse = lambda signed: "ApplicationVerificationFailed" if len(self.w.apple.ids) < 2 else ""
        self.w.answers["Its extensions were refused"] = app_mod.OWN_IDS
        self.assertEqual(self.put(ident, extensions=["TopShelf"]), ("", "A is on Living Room."))
        self.assertEqual([i.identifier for i in self.w.apple.ids], ["com.example.a." + TEAM, "com.example.a.%s.TopShelf" % TEAM])
        self.assertEqual(self.did("refresh"), ("", "Refreshed A."))
        self.assertEqual(len(self.box.installs), 1)

    def test_tvos_refuses_its_certificate(self):
        ident, revoked, apple = self.paired(), [], self.w.apple

        def revoke(team, serial):
            revoked.append(serial)
            apple.cert = portal.DevCert(apple.cert.der, apple.cert.key, "SECOND", "MACHINE")
        apple.certificate_list = lambda team, key=None: portal.CertList([portal.CertSummary("SERIAL", "siboot", 0, False)])
        apple.revoke = revoke
        self.box.refuse = lambda signed: "ApplicationVerificationFailed: 0xe8008018" if apple.cert.serial == "SERIAL" else ""
        self.w.answers["Its certificate was refused"] = None
        self.assertIn("tvOS says the certificate that signed it is no longer valid", self.put(ident)[0])
        self.assertEqual(revoked, [])
        self.w.answers["Its certificate was refused"] = app_mod.NEW_CERTIFICATE
        self.assertEqual(self.put(ident), ("", "A is on Living Room."))
        self.assertEqual(revoked, ["SERIAL"])

    def test_tvos_says_its_profile_is_banned(self):
        ident = self.paired()
        self.box.refuse = lambda signed: "ApplicationVerificationFailed: 0xe8008024 (The provisioning profile is banned.)"
        self.assertEqual(self.put(ident, extensions=["TopShelf"])[0], str(install.ProfileBanned(True)))

    def test_deleted_on_the_apple_tv(self):
        ident = self.paired()
        self.put(ident)
        self.put(ident, "com.example.b", "B")
        self.box.apps.pop("com.example.a." + TEAM)
        self.assertEqual(self.did("refresh", id=ident), ("", "Refreshed B."))
        self.assertEqual([a["name"] for a in self.shown()["apps"]], ["B"])

    def test_every_apple_tv(self):
        first = self.paired()
        self.put(first)
        self.tv.code = ""
        other = self.turn_on("Bedroom", "00008110-BED", code="77")
        self.w.answers["Bedroom"] = "77"
        self.assertEqual(self.did("pair"), ("", "Paired with Bedroom."))
        second = self.shown(1)["id"]
        self.assertEqual(self.put(second, "com.example.b", "B"), ("", "B is on Bedroom."))
        self.assertEqual(self.did("refresh"), ("", "Refreshed A, B."))
        self.tv.stop()
        error, _ = self.did("refresh")
        self.assertEqual(error, "Refreshed 1 of 2. Living Room: Living Room doesn't answer. Turn it on, on the same Wi-Fi "
                                "as this iPhone, then try again.")
        self.assertEqual(self.did("refresh", id=second), ("", "Refreshed B."))
        self.assertEqual(len(other.known), 1)

    def test_signed_by_another_team(self):
        ident = self.paired()
        self.put(ident)
        entry = self.w.siboot.tv.apps()[0]
        entry.team = "OTHERTEAM1"
        self.assertIn("it's signed for team OTHERTEAM1", self.did("refresh")[0])


class AppIds(Case):
    """Ten for every device together."""

    def test_an_apple_tvs_app_is_not_gone(self):
        w, ident = self.w, self.paired()
        self.assertEqual(self.put(ident, "com.example.tv", "Telly"), ("", "Telly is on Living Room."))
        w.apple.fill(*["com.gone%d.app.%s" % (n, TEAM) for n in range(9)])
        offered = []

        def pick(q):
            offered.extend(q["options"])
            return q["options"][0]
        w.answers["Not enough App IDs"] = pick
        run = w.install(standins.ipa("com.example.new", "New"))
        self.assertEqual(run["error"], "")
        self.assertEqual(len(offered), 9)
        self.assertFalse([o for o in offered if "example.tv" in o])
        users = w.siboot.users_of(TEAM, [i.identifier for i in w.apple.ids])
        self.assertEqual(users["com.example.tv." + TEAM], "Telly (Living Room)")

    def test_one_that_was_picked(self):
        w, ident = self.w, self.paired()
        self.put(ident, "com.example.tv", "Telly")
        self.pick(ipa("com.example.b", "B"))
        choices = w.siboot.customizer.kept(catalog.CUSTOM)
        choices.change({"app_id": "com.example.tv." + TEAM})
        self.assertEqual(self.did("install", id=ident)[0],
                         "Telly (Living Room) has the App ID that was picked for B. Pick another one under Customize.")
        self.assertIn("Telly (Living Room) has the App ID that was picked for New.",
                      w.install(standins.ipa("com.example.new", "New"), app_id="com.example.tv." + TEAM)["error"])
        # One that's free is taken, and the app is refreshed and updated under it.
        w.apple.fill("com.gone.app." + TEAM)
        self.pick(ipa("com.example.b", "B"))
        choices.change({"app_id": "com.gone.app." + TEAM})
        self.assertEqual(self.did("install", id=ident), ("", "B is on Living Room."))
        choices.forget()
        self.assertEqual(self.put(ident, "com.example.b", "B", "2.0"), ("", "B is on Living Room."))
        self.assertEqual({a["name"]: (a["bundle_id"], a["version"]) for a in self.shown()["apps"]},
                         {"Telly": ("com.example.tv." + TEAM, "1.0"), "B": ("com.gone.app." + TEAM, "2.0")})


class Said(unittest.TestCase):
    def test_which_apps_are_for_it(self):
        for extra, tv in (({"CFBundleSupportedPlatforms": ["AppleTVOS"]}, True), ({"UIDeviceFamily": [3]}, True),
                          ({"UIDeviceFamily": "3"}, True), ({"UIDeviceFamily": [1, 2, 3]}, False), ({}, False),
                          ({"CFBundleSupportedPlatforms": ["iPhoneOS"], "UIDeviceFamily": [3]}, False),
                          ({"CFBundleSupportedPlatforms": [], "UIDeviceFamily": [3]}, True)):
            self.assertIs(bundle.peek(standins.ipa(extra=extra)).tv, tv, extra)

    def test_the_command(self):
        """`siboot refresh tv`, where siboot runs already and where it doesn't."""
        asked, jobs = [], []

        class There:
            front = True

            def ask(self, path, body=None, timeout=4):
                asked.append((path, body))
                return {"ok": True, "message": "Done."}

        class App:
            class tv:
                refresh = staticmethod(lambda: jobs.append("tv"))
            refresh = staticmethod(lambda only: jobs.append(only))
        run_here = main.run_here
        self.addCleanup(setattr, main, "run_here", run_here)
        main.run_here = lambda tool, title, job, failing: job(App) or tool
        with contextlib.redirect_stdout(io.StringIO()):
            for only, request in ((main.TV, {"action": "tv", "do": "refresh"}),
                                  ("com.a", {"action": "refresh", "bundle_id": "com.a"}), (None, {"action": "refresh"})):
                self.assertEqual((main.refresh_there(There(), only), asked.pop()), (0, ("api/action", request)))
            self.assertEqual([main.refresh_here(only) for only in (main.TV, "com.a", None)], ["appletv", "apps", "apps"])
        self.assertEqual((jobs, asked), (["tv", "com.a", None], []))

    def test_the_networks(self):
        """Wi-Fi, a Personal Hotspot, not a VPN or mobile data."""
        text = ("lo0: flags=8049<UP> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\n"
                "pdp_ip0: flags=8011<UP> mtu 1450\n\tinet 10.33.1.2 --> 10.33.1.2 netmask 0xffffffff\n"
                "en0: flags=8863<UP> mtu 1500\n\tinet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255\n"
                "bridge100: flags=8863<UP> mtu 1500\n\tinet 172.20.10.1 netmask 0xfffffff0 broadcast 172.20.10.15\n"
                "utun4: flags=8051<UP> mtu 1420\n\tinet 10.7.0.0 --> 10.7.0.1 netmask 0xffffffff\n")
        real, netinfo.run_ifconfig = netinfo.run_ifconfig, lambda: (text, "test")
        try:
            nets = netinfo.networks()
        finally:
            netinfo.run_ifconfig = real
        self.assertEqual([(n["addr"], n["broadcast"]) for n in nets], [("192.168.1.20", "192.168.1.255"),
                                                                      ("172.20.10.1", "172.20.10.15")])
        self.assertTrue(netinfo.beside(nets[1], "172.20.10.2"))
        self.assertFalse(any(netinfo.beside(n, a) for n in nets for a in ("172.20.10.1", "10.7.0.1", "192.168.2.1")))


if __name__ == "__main__":
    unittest.main()
