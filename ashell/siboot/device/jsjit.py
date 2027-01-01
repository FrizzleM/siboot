"""JIT scripts of the user's own (.js, Tools › JIT), run as StikDebug runs them:
in JavaScriptCore, the system's (its C API through ctypes), with StikDebug's
functions (RunJSView.swift, JSDebugSupport.swift):

    get_pid()                        the app's process ID
    send_command(packet)             a packet to debugserver; its reply
    prepare_memory_region(at, size)  a region made usable for JIT; "OK"
    log(text)                        a line in siboot's log
    hasTXM()                         whether the iPhone has TXM
    resume_app()                     "OK": the app is in front already
    take_screenshot(name)            says siboot has none

A script attaches by itself (`vAttach;<pid>`) and lets go itself. One that runs
on after its app ended, or without debugserver, is stopped. After BariStore's
jsjit.py (MIT, THIRD_PARTY_NOTICES.md)."""

import ctypes
import os
import re
import threading
import time

from .. import state
from ..log import line as log
from . import jit

LIBRARY = "/System/Library/Frameworks/JavaScriptCore.framework/JavaScriptCore"
P = ctypes.c_void_p
CALLBACK = ctypes.CFUNCTYPE(P, P, P, P, ctypes.c_size_t, ctypes.POINTER(P), ctypes.POINTER(P))
TERMINATE = ctypes.CFUNCTYPE(ctypes.c_bool, P, P)
RESUMING = ("c", "C", "s", "S", "vCont")     # packets that wait for the app's next stop
LINES = 300             # of a script's log kept per run
MOST = 512 << 10        # bytes a script may have
AFTER = 10              # seconds a script may go on once its app ended
PREFIX = "js:"          # a pick of one, among siboot's own scripts (jit.SCRIPTS)

_lib = None
_usable = None
_lock = threading.Lock()


def _load():
    global _lib
    if _lib is not None:
        return _lib
    lib = ctypes.CDLL(LIBRARY)
    for name, answers, takes in (
            ("JSGlobalContextCreate", P, [P]), ("JSGlobalContextRelease", None, [P]),
            ("JSContextGetGlobalObject", P, [P]), ("JSContextGetGroup", P, [P]),
            ("JSStringCreateWithUTF8CString", P, [ctypes.c_char_p]), ("JSStringRelease", None, [P]),
            ("JSStringGetMaximumUTF8CStringSize", ctypes.c_size_t, [P]),
            ("JSStringGetUTF8CString", ctypes.c_size_t, [P, ctypes.c_char_p, ctypes.c_size_t]),
            ("JSObjectMakeFunctionWithCallback", P, [P, P, CALLBACK]),
            ("JSObjectSetProperty", None, [P, P, P, P, ctypes.c_uint, ctypes.POINTER(P)]),
            ("JSCheckScriptSyntax", ctypes.c_bool, [P, P, P, ctypes.c_int, ctypes.POINTER(P)]),
            ("JSEvaluateScript", P, [P, P, P, P, ctypes.c_int, ctypes.POINTER(P)]),
            ("JSValueToStringCopy", P, [P, P, ctypes.POINTER(P)]), ("JSValueMakeString", P, [P, P]),
            ("JSValueMakeNumber", P, [P, ctypes.c_double]), ("JSValueMakeBoolean", P, [P, ctypes.c_bool]),
            ("JSValueMakeUndefined", P, [P])):
        f = getattr(lib, name)
        f.restype, f.argtypes = answers, takes
    try:
        # JavaScriptCore's own (JSContextRefPrivate.h), exported on iOS: what stops a script.
        lib.JSContextGroupSetExecutionTimeLimit.argtypes = [P, ctypes.c_double, TERMINATE, P]
        lib.JSContextGroupSetExecutionTimeLimit.restype = None
    except AttributeError:
        pass
    _lib = lib
    return lib


class Context:
    """One JavaScriptCore context, with Python functions in it."""

    def __init__(self):
        self.lib, self.kept = _load(), []
        self.ctx = self.lib.JSGlobalContextCreate(None)
        if not self.ctx:
            raise OSError("no JavaScriptCore context")

    def close(self):
        self.lib.JSGlobalContextRelease(self.ctx)

    def _string(self, text):
        return self.lib.JSStringCreateWithUTF8CString(text.encode("utf-8", "replace").replace(b"\0", b""))

    def text(self, value):
        """A JavaScript value as text (a BigInt as its digits)."""
        s = self.lib.JSValueToStringCopy(self.ctx, value, ctypes.byref(P()))
        if not s:
            return ""
        try:
            room = self.lib.JSStringGetMaximumUTF8CStringSize(s)
            out = ctypes.create_string_buffer(room)
            self.lib.JSStringGetUTF8CString(s, out, room)
            return out.value.decode("utf-8", "replace")
        finally:
            self.lib.JSStringRelease(s)

    def value(self, v):
        lib = self.lib
        if isinstance(v, bool):
            return lib.JSValueMakeBoolean(self.ctx, v)
        if isinstance(v, int):
            return lib.JSValueMakeNumber(self.ctx, float(v))
        if isinstance(v, str):
            s = self._string(v)
            try:
                return lib.JSValueMakeString(self.ctx, s)
            finally:
                lib.JSStringRelease(s)
        return lib.JSValueMakeUndefined(self.ctx)

    def define(self, name, fn):
        """`name` in the script calls `fn` with its arguments, as JavaScript
        values; what it raises is thrown in the script."""
        def call(ctx, function, this, count, args, error):
            try:
                return self.value(fn(*[args[i] for i in range(count)]))
            except Exception as e:
                error[0] = self.value(str(e) or type(e).__name__)
                return self.lib.JSValueMakeUndefined(ctx)
        made, s = CALLBACK(call), self._string(name)
        self.kept.append(made)
        try:
            self.lib.JSObjectSetProperty(self.ctx, self.lib.JSContextGetGlobalObject(self.ctx), s,
                                         self.lib.JSObjectMakeFunctionWithCallback(self.ctx, s, made), 0, None)
        finally:
            self.lib.JSStringRelease(s)

    def stop_when(self, check):
        """The script is stopped once `check()`, asked for every second it
        runs."""
        limit = getattr(self.lib, "JSContextGroupSetExecutionTimeLimit", None)
        if limit is None:
            return
        group = self.lib.JSContextGetGroup(self.ctx)

        def due(ctx, data):
            if check():
                return True
            limit(group, 1.0, made, None)       # a limit is asked about once: the next second's
            return False
        made = TERMINATE(due)
        self.kept.append(made)
        limit(group, 1.0, made, None)

    def _with(self, source, name, use):
        """use(source, name, error) with both as JavaScript's strings; the
        error it left, as text, or None."""
        error, s, url = P(), self._string(source), self._string(name)
        try:
            use(s, url, ctypes.byref(error))
        finally:
            self.lib.JSStringRelease(s)
            self.lib.JSStringRelease(url)
        return self.text(error) if error.value else None

    def check(self, source, name):
        """Why `source` isn't JavaScript, or None."""
        return self._with(source, name, lambda s, url, error: self.lib.JSCheckScriptSyntax(self.ctx, s, url, 1, error))

    def run(self, source, name):
        """Runs `source`; the exception it ended with, or None."""
        return self._with(source, name, lambda s, url, error: self.lib.JSEvaluateScript(self.ctx, s, None, url, 1, error))


def usable():
    """Whether scripts run here: JavaScriptCore is there and can call Python
    (tried once)."""
    global _usable
    with _lock:
        if _usable is None:
            try:
                c, got = Context(), []
                try:
                    c.define("answer", lambda: "ok")
                    c.define("keep", lambda v: got.append(c.text(v)))
                    error = c.run("keep(answer())", "probe.js")
                finally:
                    c.close()
                _usable = got == ["ok"] and error is None
                if not _usable:
                    log("jit: JavaScriptCore didn't call back (%s)" % (error or got))
            except Exception as e:
                log("jit: no JavaScriptCore here: %s" % e)
                _usable = False
        return _usable


def number(text):
    """A script's number: a Number, a BigInt or a "0x…" string."""
    t = text.strip().rstrip("n")
    try:
        return int(t, 0)
    except ValueError:
        return int(float(t))


class Script:
    """A script to serve an app with: its name, its text, whether the iPhone
    has TXM, and who's told (`failed`, in words) when it ends with an error."""

    def __init__(self, name, text, txm, failed=lambda error: None):
        self.name, self.text, self.txm, self.failed = name, text, txm, failed

    def checked(self):
        """Itself, or a JitError that says why it can't run: said before the
        app is started, which would wait for a script that never comes."""
        if not usable():
            raise jit.JitError("Your own scripts can't run on this iOS. Pick another JIT script for the app.")
        c = Context()
        try:
            error = c.check(self.text, self.name)
        finally:
            c.close()
        if error:
            raise jit.JitError("%s isn't a script that can run: %s" % (self.name, error[:300]))
        return self

    def run(self, gdb, pid, prepared=lambda size: None):
        """Runs it on debugserver's connection for the app `pid`, until it
        ends: "detached" or "ended"."""
        c, seen = Context(), {"lines": 0, "attached": False, "detached": False, "ended": None, "gone": None}

        def send_command(*args):
            if not args:
                raise ValueError("Command should not be nil.")
            if seen["gone"]:
                raise ValueError(seen["gone"])
            packet = c.text(args[0])
            resuming = packet.startswith(RESUMING)
            if seen["ended"] is not None and resuming:
                seen["gone"] = "the app has ended"
                raise ValueError(seen["gone"])
            try:
                reply = jit.resume(gdb, packet) if resuming else gdb.command(packet, timeout=30)
            except (OSError, TimeoutError) as e:
                seen["gone"] = "debugserver is gone: %s" % (e or type(e).__name__)
                raise ValueError(seen["gone"]) from e
            if packet.startswith("vAttach"):
                seen["attached"] = reply[:1] in ("T", "S")
            if packet == "D" and reply == "OK":
                seen["detached"] = True
            if resuming and reply[:1] in ("W", "X"):
                seen["ended"] = time.monotonic()
            return reply

        def say(*args):
            seen["lines"] += 1
            if seen["lines"] <= LINES:
                log("jit: %s: %s" % (self.name, c.text(args[0])[:400] if args else ""))
            elif seen["lines"] == LINES + 1:
                log("jit: %s says more, which isn't kept" % self.name)

        def prepare(*args):
            if len(args) < 2:
                raise ValueError("prepare_memory_region needs an address and a size")
            prepared(jit.prepare_region(gdb, number(c.text(args[0])), number(c.text(args[1]))))
            return "OK"

        over = lambda: seen["gone"] is not None or (seen["ended"] is not None and time.monotonic() - seen["ended"] > AFTER)
        try:
            for name, fn in (("get_pid", lambda *a: pid), ("send_command", send_command), ("log", say),
                             ("prepare_memory_region", prepare), ("hasTXM", lambda *a: bool(self.txm)),
                             ("resume_app", lambda *a: "OK"),
                             ("take_screenshot", lambda *a: "take_screenshot isn't in siboot")):
                c.define(name, fn)
            c.stop_when(over)
            error = c.run(self.text, self.name)
        finally:
            c.close()
        if seen["ended"] is not None:
            return "ended"
        if error:
            log("jit: %s ended with: %s" % (self.name, error[:400]))
        if not seen["detached"] and not seen["gone"]:
            try:
                if not seen["attached"]:        # the app still waits as it was started: attached and let go, it runs
                    jit.attach(gdb, pid)
                gdb.command("D")
            except (OSError, TimeoutError, jit.JitError) as e:
                log("jit: the app wasn't let go: %s" % e)
        if error:
            self.failed(error[:300])
        return "detached"


# --- the user's scripts ------------------------------------------------------------------

def _folder():
    return state.path("jit-scripts")


def _path(name):
    """The file of a script by its name, "My Emu.js"; None for what isn't
    one."""
    return os.path.join(_folder(), name) if re.fullmatch(r"[\w-][\w .-]{0,60}\.js", name) else None


def listed():
    """The names of the user's scripts, "My Emu.js"."""
    try:
        return sorted((n for n in os.listdir(_folder()) if _path(n)), key=str.casefold)
    except OSError:
        return []


def source(pick):
    """The text of the script a pick ("js:My Emu.js") names, or None."""
    path = _path(pick[len(PREFIX):]) if pick.startswith(PREFIX) else None
    try:
        with open(path or "", "rb") as f:
            return f.read().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def picked(typed):
    """The pick for what was typed after `siboot openjit APP`: one of siboot's
    scripts, or one of the user's by its name (".js" or not, in any case);
    None for neither."""
    if typed in jit.SCRIPTS:
        return typed
    want = typed.casefold().removesuffix(".js")
    return next((PREFIX + n for n in listed() if n.casefold().removesuffix(".js") == want), None)


def add(name, data):
    """Keeps a script; one of the same name is replaced. Its name."""
    base = re.sub(r"\.js$", "", re.split(r"[/\\]", name)[-1], flags=re.I)
    name = (re.sub(r"[^\w .-]", "", base).strip(" .-")[:60].strip() or "Script") + ".js"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = ""
    if not text.strip() or len(data) > MOST:
        raise jit.JitError("%s isn't a script siboot can keep: a .js file up to 512 KB." % name)
    Script(name, text, True).checked()
    os.makedirs(_folder(), exist_ok=True)
    state.write_private(_path(name), text)
    log("jit: %s added (%d bytes)" % (name, len(data)))
    return name


def remove(name):
    path = _path(name)
    if path is not None:
        try:
            os.remove(path)
        except OSError:
            pass
