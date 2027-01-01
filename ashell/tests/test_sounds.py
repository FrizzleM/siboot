"""The sound effects, which are SideInstaller's, and what keeps a-Shell running
while siboot installs or a tool works.

    python3 -I tests/test_sounds.py"""

import hashlib
import os
import sys
import threading
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_tools  # noqa: E402
from siboot import app as app_mod, ashell, awake, sounds, web  # noqa: E402
from siboot.pairing import flow  # noqa: E402

# SHA-256 of each sound's file as SideInstaller 2.7.1 draws it (SoundEffects.swift).
SIDEINSTALLER = {
    "press": "aa58ed15add378189cfa1d1983ae6d66d5783da1036c22aeb73e90735fa091d6",
    "tap": "d83f2c9ad75c60eada7deeb9de9e3c63c8e912dc6647c4dec6f4ccb66eee90f5",
    "tick": "c3281f6c2954992e24b2d4f61fde3006d30ac291b834bdeb913c18ff1a27b76a",
    "rise": "a2beae248c836e96f2081db7858f119eb9bd86cfdb241e25dd09af31b1ed7f2c",
    "fall": "ff2013446db039e2ecc1f81a92404475603729e6da872171429b76c68d0f3a14",
    "dismiss": "48ea3df407d0880d5e3e0e8a568deb33d1028ebd5d1f1474806409163fd8cc6a",
    "success": "4abaebd7f49238817a37bfda2b8df805f0d32bb7246c0e08cc5b90ea1fcf0567",
    "error": "c4a455a999095b5c80d71d4da5a83f0ee70993b1f9ce5d23293f9e26e69a20aa",
    "attention": "281a4d2aebf352682a30b9d56a6f9b16a7ce79c445090e9f33549a3ac6b32643",
}


class ObjC:
    """The audio session, in `category`."""

    def __init__(self, category):
        self.category, self.pools = category, 0

    def pool(self):
        self.pools += 1

    def drain(self, pool):
        self.pools -= 1

    def cls(self, name):
        return name

    def call(self, restype, obj, selector, *args):
        return self.category if selector == "category" else obj

    def text(self, string):
        return string


class Libc:
    """notify(3) with the ringer's state (None: it can't be asked)."""

    def __init__(self, ringer):
        self.ringer, self.asked = ringer, []

    def notify_register_check(self, name, token):
        self.asked.append(name)
        return 1 if self.ringer is None else 0

    def notify_get_state(self, token, state):
        state._obj.value = self.ringer
        return 0


class Loud:
    """What plays as media."""

    def __init__(self):
        self.played = []

    def play(self, name):
        self.played.append(name)


class Media:
    """AVFoundation as a sound played as media uses it: a-Shell's session and
    the players, by what's asked of them."""

    def __init__(self, refuses=()):
        self.category, self.options, self.active = "AVAudioSessionCategoryPlayback", 0, False
        self.refuses, self.did, self.left = refuses, [], 0

    def pool(self):
        pass

    def drain(self, pool):
        pass

    def cls(self, name):
        return name

    def string(self, text):
        return text

    def call(self, restype, obj, selector, *args):
        values = [v for _, v in args]
        if selector in self.refuses:
            return None
        if selector == "category":
            return self.category
        if selector == "categoryOptions":
            return self.options
        if selector == "setCategory:withOptions:error:":
            self.category, self.options = values[:2]
        elif selector.startswith("setActive:"):
            self.active = values[0]
        elif selector == "fileURLWithPath:":
            return values[0]
        elif selector == "initWithContentsOfURL:error:":
            self.left += 1
            return "player of " + values[0]
        elif selector == "release" and str(obj).startswith("player"):
            self.left -= 1
        elif selector == "play":
            self.did.append((obj, self.category, self.options, self.active))
        return obj if selector in ("alloc", "retain", "sharedInstance") else True


class Box:
    def __init__(self):
        self.played = []

    def AudioServicesPlaySystemSound(self, number):
        self.played.append(number)


class Sounds(test_tools.Case):
    def player(self, category="AVAudioSessionCategorySoloAmbient", ringer=0):
        p = sounds.Player.__new__(sounds.Player)
        p.o, p.box, p.libc, p.ringer, p.ids = ObjC(category), Box(), Libc(ringer), None, {"tap": 7, "error": 9}
        p.silent, p.loud = False, Loud()
        self.patch(sounds, "_player", p)
        return p

    def test_they_are_sideinstallers(self):
        kept = sounds.files()
        self.assertEqual({n: hashlib.sha256(open(p, "rb").read()).hexdigest() for n, p in kept.items()}, SIDEINSTALLER)

    def test_they_are_drawn_once(self):
        sounds.files()
        self.patch(sounds, "drawn", None)
        self.assertEqual(sorted(sounds.files()), sorted(SIDEINSTALLER))

    def test_ios_mutes_them_where_it_can(self):
        p = self.player()
        sounds.play("tap")
        self.assertEqual((p.box.played, p.libc.asked, p.o.pools), ([7], [], 0))

    def test_the_ringer_decides_while_silent_audio_plays(self):
        for ringer, played in ((1, [9]), (0, []), (None, [])):
            p = self.player("AVAudioSessionCategoryPlayback", ringer)
            sounds.play("error")
            self.assertEqual(p.box.played, played, ringer)
            self.assertEqual(p.libc.asked, [b"com.apple.springboard.ringerstate"])

    def test_silent_mode_is_said_and_can_be_overruled(self):
        said = []
        self.patch(sounds, "log", said.append)
        p = self.player("AVAudioSessionCategoryPlayback", 0)
        self.assertIs(self.siboot.snapshot()["silent"], False)
        sounds.play("tap")
        sounds.play("tap")
        self.assertEqual((p.box.played, self.siboot.snapshot()["silent"]), ([], True))
        self.assertEqual(said, ["sounds: the ringer is off, or iOS doesn't say: none"], "once")
        self.assertIs(self.siboot.snapshot()["settings"]["sounds_silent"], False)
        self.assertTrue(self.act("settings", settings={"sounds_silent": True})["ok"])
        sounds.play("tap")
        self.assertEqual((p.box.played, p.loud.played), ([], ["tap"]), "iOS mutes a system sound all the same")
        # Turned off, they stay off.
        self.act("settings", settings={"sounds": False})
        sounds.play("tap")
        self.assertEqual((p.box.played, p.loud.played), ([], ["tap"]))
        # With the ringer on they're system sounds again, switch or not.
        p.libc.ringer = 1
        for switch in (True, False):
            self.act("settings", settings={"sounds": True, "sounds_silent": switch})
            sounds.play("error")
        self.assertEqual((p.box.played, p.loud.played, self.siboot.snapshot()["silent"]), ([9, 9], ["tap"], False))

    def test_in_silent_mode_where_ios_mutes_them_itself(self):
        p = self.player("AVAudioSessionCategoryAmbient", 0)
        self.act("settings", settings={"sounds_silent": True})
        sounds.play("tap")
        self.assertEqual((p.box.played, p.loud.played), ([], ["tap"]))

    def loud(self, *refuses):
        o = Media(refuses)
        self.patch(awake, "session", awake.Session())
        self.patch(sounds, "LINGER", .05)
        p = self.player("AVAudioSessionCategoryPlayback", 0)
        p.loud = sounds.Loud(o, {"tap": "tap", "error": "error"})
        self.act("settings", settings={"sounds_silent": True})
        return o, p.loud

    def test_as_media_over_what_plays_and_the_session_given_back(self):
        o, loud = self.loud()
        for name in ("tap", "tap", "error"):
            sounds.play(name)
        mixed = ("AVAudioSessionCategoryPlayback", awake.MIX_WITH_OTHERS, True)
        self.assertEqual(o.did, [("player of tap", *mixed)] * 2 + [("player of error", *mixed)])
        self.until(lambda: not loud.taken, "the session given back")
        self.assertEqual((o.options, o.active, o.left, awake.session.users), (0, False, 0, 0))
        sounds.play("tap")
        self.assertEqual((len(o.did), o.options, o.active), (4, awake.MIX_WITH_OTHERS, True), "and taken again")
        sounds.stop()
        self.assertEqual((o.options, o.active, o.left, awake.session.users), (0, False, 0, 0), "at once as siboot ends")
        sounds.stop()
        self.assertEqual(awake.session.users, 0)

    def test_the_session_stays_while_a_shell_is_kept_awake(self):
        o, loud = self.loud()
        awake.session.take(o)
        sounds.play("tap")
        self.until(lambda: not loud.taken, "the sound's end")
        self.assertEqual((o.options, o.active, awake.session.users), (awake.MIX_WITH_OTHERS, True, 1))
        awake.session.give_back(o)
        self.assertEqual((o.options, o.active, awake.session.before), (0, False, None))

    def test_one_that_cannot_play_as_media(self):
        for selector, why, players in (("setCategory:withOptions:error:", "refused its category", 0),
                                       ("initWithContentsOfURL:error:", "no player", 0), ("play", "didn't play it", 0)):
            said = []
            o, loud = self.loud(selector)
            self.patch(sounds, "log", said.append)
            sounds.play("tap")
            self.assertIn(why, said[-1])
            self.until(lambda: not loud.taken, "the session given back")
            self.assertEqual((o.options, o.left, awake.session.users), (0, players, 0), selector)

    def test_turned_off_in_settings(self):
        p = self.player()
        self.assertIs(self.siboot.snapshot()["settings"]["sounds"], True)
        self.assertTrue(self.act("settings", settings={"sounds": False})["ok"])
        sounds.play("tap")
        self.assertEqual(p.box.played, [])
        self.act("settings", settings={"sounds": True})
        sounds.play("tap")
        self.assertEqual(p.box.played, [7])

    def test_nothing_plays_outside_a_shell(self):
        self.patch(sounds, "Player", self.fail)
        sounds.prepare()
        self.assertIsNone(sounds._player)
        sounds.play("tap")

    def test_a_sound_that_fails_is_only_logged(self):
        p, said = self.player(), []
        self.patch(sounds, "log", said.append)
        p.o = None
        sounds.play("tap")
        self.assertIn("tap not played", said[0])

    def test_the_page_asks_for_them(self):
        p = self.player()
        w = web.Web(self.siboot, 0, "k" * 32, threading.Event())
        w.port = 0
        w.start()
        self.addCleanup(w.stop)
        w.port = w.server.server_address[1]
        origin = {"Origin": w.url().split("/", 3)[0] + "//" + w.url().split("/", 3)[2]}
        ask = lambda name: urllib.request.urlopen(urllib.request.Request(
            w.url() + "api/sound?" + name, b"", origin, method="POST")).status
        self.assertEqual([ask("tap"), ask("nothing"), ask("")], [204] * 3)
        self.until(lambda: p.box.played == [7], "the sound")

    def test_the_page_asks_in_a_way_siboot_takes(self):
        """A beacon from a page that sends no referrer has the origin "null" in
        WebKit, and siboot refuses it: no sound played on any iPhone until 2.7.0."""
        page = web.page().decode()
        self.assertIn('<meta name="referrer" content="no-referrer">', page)
        self.assertNotIn("sendBeacon", page)
        self.assertIn("fetch(what, {method: 'POST', keepalive: true})", page)
        for what in ("tell('api/sound?' + name)", "tell('api/hidden')"):
            self.assertIn(what, page)

    def test_a_file_ios_refuses_is_logged(self):
        said, box = [], Box()
        box.AudioServicesCreateSystemSoundID = lambda url, number: -1500 if url == "tap" else 0
        class Made(ObjC):
            def __init__(self, *frameworks):
                super().__init__("")
            def call(self, restype, obj, selector, *args):
                return args[0][1] if args else obj
            def string(self, text):
                return text
        class Function:
            def __init__(self, answer):
                self.answer = answer
            def __call__(self, *args):
                return self.answer(*args)
        box.AudioServicesCreateSystemSoundID = Function(box.AudioServicesCreateSystemSoundID)
        box.AudioServicesPlaySystemSound = Function(lambda number: None)
        self.patch(sounds, "ObjC", Made)
        self.patch(sounds.ctypes, "CDLL", lambda name: box)
        self.patch(sounds, "files", lambda: {"tap": "tap", "error": "error"})
        self.patch(sounds, "log", said.append)
        self.assertEqual(list(sounds.Player().ids), ["error"])
        self.assertEqual(said, ["sounds: iOS doesn't take tap (-1500)"])


class Awake(test_tools.Case):
    """What keeps a-Shell running for work started on the page."""

    def setUp(self):
        super().setUp()
        self.audio = []
        self.patch(ashell, "is_ashell", lambda: True)
        self.patch(awake, "hold", self.hold)

    def hold(self):
        self.audio.append("on")
        return lambda: self.audio.append("off")

    def test_a_tool_works_on_behind_another_app(self):
        during = []
        self.siboot.spawn_task("jit", "Open with JIT", lambda a: during.extend(self.audio))
        self.ended()
        self.assertEqual((during, self.audio), (["on"], ["on", "off"]))

    def test_an_install_too(self):
        during = []
        self.patch(self.siboot, "install_run", lambda c, custom: during.extend(self.audio) or {"title": "Installed"})
        self.siboot.start_install()
        self.until(lambda: not self.siboot.busy(), "the install")
        self.assertEqual((during, self.audio), (["on"], ["on", "off"]))

    def test_one_that_fails_lets_go(self):
        def job(a):
            raise app_mod.Failure("No.")
        self.siboot.spawn_task("jit", "Open with JIT", job)
        self.assertEqual(self.ended()["error"], "No.")
        self.assertEqual(self.audio, ["on", "off"])

    def test_not_what_nobody_asked_for(self):
        self.siboot.spawn_task("certs", "Reading the certificates", lambda a: None, quiet=True)
        self.ended()
        self.siboot.spawn_task("certs", "Checking SideStore's certificate", lambda a: None)
        self.ended()
        self.siboot.headless = True
        self.siboot.spawn_task("apps", "Refresh", lambda a: None)
        self.ended()
        self.assertEqual(self.audio, [])

    def test_pairing_has_the_picture_in_picture_instead(self):
        """Its audio is the Picture in Picture's from the pairing on until the
        page is back in front."""
        seen, paired = [], threading.Event()
        self.patch(flow, "can_self_pair", lambda: True)
        self.patch(self.siboot, "pairing_network", lambda: None)
        self.patch(self.siboot, "ask", lambda *a, **k: True)

        def run(on_event, cancel):
            self.siboot.seen()                  # a poll before Settings is in front
            seen.append(list(self.audio))
            raise flow.Failed("Settings closed.")
        self.patch(flow, "run", run)

        def job(a):
            try:
                a.pair_now()
            except app_mod.Failure:
                pass
            seen.append(list(self.audio))
            paired.set()
            self.until(lambda: len(self.audio) == 3, "the page back in front")
        self.siboot.spawn_task("pairing", "Pair", job)
        paired.wait(5)
        self.siboot.seen()
        self.ended()
        self.siboot.seen()                      # nothing runs any more
        self.assertEqual((seen, self.audio), ([["on", "off"]] * 2, ["on", "off", "on", "off"]))


if __name__ == "__main__":
    unittest.main()
