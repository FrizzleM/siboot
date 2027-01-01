"""JIT scripts of the user's own (device/jsjit.py), run in this Mac's own
JavaScriptCore with StikDebug's functions; kept, picked and removed.

    python3 -I tests/test_scripts.py"""

import base64
import contextlib
import io
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from siboot import app as app_mod, awake, lcapps, main, state, web  # noqa: E402
from siboot.device import jit, jsjit, services  # noqa: E402
from test_device import FakeGdb, stop  # noqa: E402
from test_siboot import Afc, lc_app, lc_container  # noqa: E402

TXM = {"ProductType": "iPhone16,2", "OSVersion": "27.0"}
OLD = {"ProductType": "iPhone12,1", "OSVersion": "18.5"}
# As universal.js does: attach, wait for the request, read its registers, make the region, let go.
WHOLE = """
const le = h => BigInt("0x" + h.match(/../g).reverse().join(""));
log(`attach = ${send_command(`vAttach;${get_pid().toString(16)}`)}`);
let r = send_command("c");
let x0 = le(/00:([0-9a-f]{16});/.exec(r)[1]), x1 = le(/01:([0-9a-f]{16});/.exec(r)[1]);
if (prepare_memory_region(x0, x1) !== "OK") throw "not OK";
if (hasTXM() !== true || resume_app() !== "OK") throw "wrong answers";
send_command(`P20=${"0".repeat(16)};thread:1a;`);
send_command("D");
"""


@unittest.skipUnless(sys.platform == "darwin" and jsjit.usable(), "needs JavaScriptCore")
class Running(unittest.TestCase):
    def run_it(self, text, stops=(), pid=1, name="mine.js"):
        self.failures, self.sizes = [], []
        self.gdb = FakeGdb(list(stops), {})
        return jsjit.Script(name, text, True, self.failures.append).run(self.gdb, pid, self.sizes.append)

    def test_stikdebugs_functions(self):
        self.assertEqual(self.run_it(WHOLE, ["T05thread:1a;", stop(0x100, 0x7000000000, 0x8000, 1)], 0x1234), "detached")
        sent = self.gdb.sent
        self.assertEqual(sent[0], "vAttach;1234")
        self.assertIn("M7000000000,1:69", sent)
        self.assertIn("M7000004000,1:69", sent)
        self.assertEqual((sent[-1], sent.count("D"), self.sizes, self.failures), ("D", 1, [0x8000], []))

    def test_what_the_app_prints_isnt_an_answer(self):
        self.run_it('log(send_command("vAttach;1")); if (send_command("c") !== "W00") throw "O"',
                    ["T05thread:1a;", "O48656c6c6f0a", "W00"])
        self.assertEqual(self.failures, [])

    def test_the_app_ends_and_the_script_runs_on(self):
        asks_again = 'while (true) { try { send_command("c"); } catch (e) {} }'
        self.assertEqual(self.run_it(asks_again, ["W00"]), "ended")
        self.assertEqual((self.gdb.sent, self.failures), (["c"], []), "nobody's told: its app quit")
        with mock.patch.object(jsjit, "AFTER", .1):
            self.assertEqual(self.run_it('send_command("c"); while (true) send_command("m0,4");', ["X09"]), "ended")

    def test_without_debugserver(self):
        def gone(packet, timeout=20):
            raise OSError("closed")
        with mock.patch.object(FakeGdb, "command", lambda self, packet, timeout=20: gone(packet)):
            self.assertEqual(self.run_it("while (true) { try { send_command('c') } catch (e) {} }"), "detached")

    def test_an_error_lets_the_app_run(self):
        self.assertEqual(self.run_it('send_command("vAttach;1"); nothing_here()', ["T05thread:1a;"]), "detached")
        self.assertEqual(self.gdb.sent, ["vAttach;1", "D"])
        self.assertIn("nothing_here", self.failures[0])
        # Before it attached: the app waits as it was started, so it's attached and let go.
        self.run_it("throw 'no ' + get_pid()", ["T05thread:1a;"], 0x99)
        self.assertEqual((self.gdb.sent, self.failures), (["vAttach;99", "D"], ["no 153"]))

    def test_one_that_cant_run_is_said_before_the_app_starts(self):
        with self.assertRaisesRegex(jit.JitError, "^mine.js isn't a script that can run: SyntaxError"):
            jsjit.Script("mine.js", "send_command(", True).checked()
        with mock.patch.object(jsjit, "_usable", False), self.assertRaisesRegex(jit.JitError, "can't run on this iOS"):
            jsjit.Script("mine.js", "log(1)", True).checked()

    def test_numbers(self):
        self.assertEqual([jsjit.number(t) for t in ("16", "16n", "0x10", "1.6e1", " 16 ")], [16] * 5)

    def test_served_on_a_thread_of_its_own(self):
        closed = []
        own = type("Own", (), {"on_lockdown": True, "close": lambda s: closed.append("own")})()
        gdb = FakeGdb(["T05thread:1a;", stop(0x100, 0x7000000000, 0x4000, 1)], {}, closed)
        with mock.patch.object(jit, "launch", lambda s, bundle_id, stopped, arguments: 9 if stopped else None), \
                mock.patch.object(jit, "open_gdb", lambda s: gdb):
            said = jit.enable("session", lambda: own, "a.b", "Emu", lambda *a: None, "js:mine.js",
                              js=jsjit.Script("mine.js", WHOLE, True))
        self.assertTrue(said.startswith("Emu started with JIT. Keep"), said)
        for t in jit.serving():
            t.join(5)
        self.assertEqual((jit.sessions(), closed, awake._holders), ([], ["conn", "own"], 0))
        self.assertEqual(gdb.sent[0], "vAttach;9", "the script attaches, not siboot")


class Kept(unittest.TestCase):
    def setUp(self):
        helpers.rmtree(state.home())
        self.siboot = app_mod.App()

    def act(self, **r):
        return web.action(self.siboot, r, None)

    def add(self, name, text="log(1)"):
        data = text if isinstance(text, bytes) else text.encode()
        return self.act(action="add_scripts", files=[{"name": name, "data": base64.b64encode(data).decode()}])

    def test_added_picked_and_removed(self):
        self.assertEqual(self.siboot.snapshot()["scripts"], [])
        self.assertTrue(self.add("My Emu.js")["ok"])
        self.assertTrue(self.add("../../Ünï (2)!.JS", "\ufefflog(2)")["ok"])
        self.assertEqual(self.siboot.snapshot()["scripts"], ["My Emu.js", "Ünï 2.js"])
        self.assertEqual((jsjit.source("js:My Emu.js"), jsjit.source("js:Ünï 2.js")), ("log(1)", "log(2)"))
        self.assertTrue(self.add("My Emu.js", "log(3)")["ok"])
        self.assertEqual((jsjit.source("js:My Emu.js"), len(jsjit.listed())), ("log(3)", 2), "replaced")
        self.assertEqual(app_mod.App().snapshot()["scripts"], ["My Emu.js", "Ünï 2.js"], "there again")
        state.save_settings({"jit_scripts": {"a.b": "js:My Emu.js", "c.d": "legacy", "lc:e.f": "js:My Emu.js"}})
        self.act(action="remove_script", name="My Emu.js")
        self.assertEqual((jsjit.listed(), state.settings()["jit_scripts"]), (["Ünï 2.js"], {"c.d": "legacy"}))

    def test_what_isnt_one(self):
        for name, text in (("a.js", "  "), ("a.js", b"\xff\xfe\0"), ("a.js", "x" * (jsjit.MOST + 1))):
            self.assertIn("a.js isn't a script siboot can keep", self.add(name, text)["message"])
        self.assertIn("isn't a script that can run", self.add("a.js", "if (")["message"])
        self.assertIn("Choose a .js", self.act(action="add_scripts", files=[])["message"])
        state.write_private(state.path("secret.js"), "x")
        for pick in ("js:../secret.js", "js:/etc/hosts", "js:", "js:a", "legacy", "js:.js", "js:a\n.js"):
            self.assertIsNone(jsjit.source(pick), pick)
        self.act(action="remove_script", name="../secret.js")
        self.assertTrue(os.path.exists(state.path("secret.js")))
        self.assertEqual(jsjit.listed(), [])

    def test_a_pick_needs_txm_and_its_file(self):
        self.add("mine.js")
        self.assertEqual(jit.choose("Delta", "x", [], TXM, "js:mine.js"), "js:mine.js")
        self.assertEqual(jit.choose("Delta", "x", [], OLD, "js:mine.js"), jit.DETACH, "attaching is all it takes there")
        self.assertEqual(jit.choose("UTM", "x", [], TXM, "js:gone.js"), jit.LEGACY_JS)

    def test_typed(self):
        self.add("My Emu.js")
        self.assertEqual([jsjit.picked(t) for t in ("legacy", "my emu", "MY EMU.JS", "other")],
                         ["legacy", "js:My Emu.js", "js:My Emu.js", None])
        asked = []
        with mock.patch.object(main, "run_there", lambda there, what, failing: asked.append(what["script"]) or 0), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual([main.open_jit("a.b", "my emu", "there"), main.open_jit_lc("a.b", "my emu", "there"),
                              main.open_jit("a.b", None, "there"), main.open_jit("a.b", "nothing", "there")], [0, 0, 0, 2])
        self.assertEqual(asked, ["js:My Emu.js", "js:My Emu.js", ""])

    def started(self, job):
        """What jit.enable is given by `job`."""
        got = {}

        def enable(s, own, bundle_id, name, progress, script, arguments=(), js=None):
            got.update(bundle_id=bundle_id, script=script, arguments=list(arguments), js=js)
            return "started"
        self.siboot.facts = TXM
        with mock.patch.object(jit, "enable", enable), mock.patch.object(app_mod.App, "jit_device", lambda a: "s"), \
                mock.patch.object(app_mod.App, "lc_id", lambda a, s: "com.kdt.livecontainer"), \
                mock.patch.object(app_mod.flow, "load_record", lambda: None):
            self.assertEqual(job(self.siboot), "started")
        return got

    def test_an_app_gets_the_one_picked_for_it(self):
        self.add("mine.js", "log('its')")
        state.save_settings({"jit_scripts": {"a.b": "js:mine.js"}})
        got = self.started(lambda x: x.enable_jit("a.b", "Emu"))
        self.assertEqual((got["js"].name, got["js"].text, got["js"].txm), ("mine.js", "log('its')", True))
        self.assertIsNone(self.started(lambda x: x.enable_jit("a.b", "Emu", "legacy"))["js"], "the command's choice first")
        # What goes wrong later is said in Tools › JIT.
        got["js"].failed("TypeError: x")
        task = self.siboot.snapshot()["task"]
        self.assertEqual((task["tool"], task["title"], task["error"]), ("jit", "JIT for Emu", "mine.js stopped: TypeError: x"))

    def test_livecontainers_own(self):
        text = "log('from LiveContainer')"
        files = lc_container({
            "Emu.app": lc_app({"CFBundleIdentifier": "e.f", "CFBundleName": "Emu"},
                              {"jitLaunchScriptJs": base64.b64encode(text.encode()).decode()}),
            "Bad.app": lc_app({"CFBundleIdentifier": "bad", "CFBundleName": "Bad"}, {"jitLaunchScriptJs": "%%%"}),
            "None.app": lc_app({"CFBundleIdentifier": "none", "CFBundleName": "None"}, {})})
        self.assertEqual([(a["name"], a["script"]) for a in lcapps.read(Afc(files))],
                         [("Bad", True), ("Emu", True), ("None", False)])
        with mock.patch.object(services, "app_container", lambda s, bundle_id, documents: Afc(files)):
            got = self.started(lambda x: x.enable_jit_lc("e.f"))
            self.assertEqual((got["js"].name, got["js"].text, got["arguments"]),
                             ("LiveContainer's script for Emu", text, ["-selected", "Emu.app"]))
            self.assertIsNone(self.started(lambda x: x.enable_jit_lc("e.f", "geode"))["js"])
            for bundle_id in ("bad", "none"):
                got = self.started(lambda x: x.enable_jit_lc(bundle_id))
                self.assertEqual((got["js"], got["script"]), (None, jit.UNIVERSAL_JS), bundle_id)


if __name__ == "__main__":
    unittest.main()
