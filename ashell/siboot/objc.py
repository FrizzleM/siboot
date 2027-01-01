"""Objective-C from Python. a-Shell runs Python inside its own process, so
ctypes reaches its Objective-C runtime and the frameworks it uses: awake.py
plays silence through AVFoundation, and bridge.py shows the page in a view of
siboot's own through UIKit and WebKit. Elsewhere (Linux, a Mac) a framework or
a class is missing: OSError, and neither does anything.

UIKit and WebKit may only be used on the app's main thread, and siboot never
runs there: `ObjC.main` has it do something, as BariStore's bridge.py does."""

import ctypes
import itertools
import threading

ID = ctypes.c_void_p
MAIN_WAIT = 3.0         # s the main thread has to get to something

_work = ctypes.CFUNCTYPE(None, ctypes.c_void_p)         # dispatch_async_f's function
# What the main thread calls back into, never let go: it may still get to a turn after the update that let siboot's
# modules go (launcher.py), so it's kept on ctypes, which stays.
_kept = vars(ctypes).setdefault("_siboot_callbacks", [])


class Late(OSError):
    """The main thread didn't get to it in time."""


class ObjC:
    """objc_msgSend with the types of each call. `frameworks`: the names of
    those it's used with."""

    def __init__(self, *frameworks):
        self.lib = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        for name in frameworks:
            ctypes.CDLL("/System/Library/Frameworks/%s.framework/%s" % (name, name))
        self.lib.objc_getClass.restype = ID
        self.lib.objc_getClass.argtypes = [ctypes.c_char_p]
        self.lib.sel_registerName.restype = ID
        self.lib.sel_registerName.argtypes = [ctypes.c_char_p]
        self.lib.object_getClass.restype = self.lib.class_getInstanceVariable.restype = ID
        self.lib.object_getClass.argtypes = [ID]
        self.lib.class_getInstanceVariable.argtypes = [ID, ctypes.c_char_p]
        self.lib.object_getIvar.restype = ID
        self.lib.object_getIvar.argtypes = [ID, ID]
        self.lib.class_getInstanceMethod.restype = self.lib.method_getImplementation.restype = ID
        self.lib.class_getInstanceMethod.argtypes = self.lib.method_setImplementation.argtypes = [ID, ID]
        self.lib.method_getImplementation.argtypes = [ID]
        self.lib.method_setImplementation.restype = ID
        self.lib.objc_autoreleasePoolPush.restype = ID
        self.lib.objc_autoreleasePoolPop.argtypes = [ID]
        self.send = ctypes.cast(self.lib.objc_msgSend, ID).value
        self.turns, self.numbers = {}, itertools.count(1)
        self.ask_main = None

    def cls(self, name):
        c = self.lib.objc_getClass(name.encode())
        if not c:
            raise OSError("no class %s" % name)
        return c

    def sel(self, name):
        return self.lib.sel_registerName(name.encode())

    def call(self, restype, obj, selector, *args):
        """[obj selector…] with `args` as (ctype, value) pairs."""
        f = ctypes.CFUNCTYPE(restype, ID, ID, *(t for t, _ in args))(self.send)
        return f(obj, self.sel(selector), *(v for _, v in args))

    def new(self, name):
        return self.call(ID, self.call(ID, self.cls(name), "alloc"), "init")

    def responds(self, obj, selector):
        return bool(obj) and self.call(ctypes.c_bool, obj, "respondsToSelector:", (ID, self.sel(selector)))

    def string(self, text):
        return self.call(ID, self.cls("NSString"), "stringWithUTF8String:", (ctypes.c_char_p, text.encode()))

    def text(self, string):
        """An NSString's text; "" for nil."""
        raw = self.call(ctypes.c_char_p, string, "UTF8String") if string else None
        return raw.decode("utf-8", "replace") if raw else ""

    def items(self, collection):
        """The objects of an NSSet or NSArray."""
        if self.responds(collection, "allObjects"):
            collection = self.call(ID, collection, "allObjects")
        count = self.call(ctypes.c_ulong, collection, "count") if collection else 0
        return [self.call(ID, collection, "objectAtIndex:", (ctypes.c_ulong, i)) for i in range(count)]

    def ivar(self, obj, name):
        """The object a stored property holds, a Swift class's too; None when
        there is none."""
        v = self.lib.class_getInstanceVariable(self.lib.object_getClass(obj), name.encode())
        return self.lib.object_getIvar(obj, v) if v else None

    def replace(self, obj, selector, types, made):
        """Has `selector` of `obj`'s class run `made(own)`: a function of
        (self, _cmd, arguments of these `types`) that answers nothing, given
        the method's own, to call the same way. What puts that one back.
        OSError when the class has no such method."""
        method = self.lib.class_getInstanceMethod(self.lib.object_getClass(obj), self.sel(selector))
        if not method:
            raise OSError("no method %s" % selector)
        kind, own = ctypes.CFUNCTYPE(None, ID, ID, *types), self.lib.method_getImplementation(method)
        ours = kind(made(kind(own)))
        _kept.append(ours)      # one may be running as it's put back
        self.lib.method_setImplementation(method, ctypes.cast(ours, ID))
        return lambda: self.lib.method_setImplementation(method, own)

    def pool(self):
        return self.lib.objc_autoreleasePoolPush()

    def drain(self, pool):
        self.lib.objc_autoreleasePoolPop(pool)

    # ------------------------------------------------------------ the main thread

    def main(self, work, undo=None, must=False):
        """What `work()` answers on the main thread, or raises there: run in
        one go, so nothing else happens in between, and in an autorelease
        pool of its own.

        The main thread has 3 s to get to it: siboot goes on without what it
        asked for (`Late`) rather than wait on one that's stuck. A turn that
        comes later isn't run, and one that was running by then has its
        answer handed to `undo`. `must`: it's run all the same (a view that's
        to be closed)."""
        if self.ask_main is None:
            self._find_main()
        turn = Turn(work, undo, must)
        number = next(self.numbers)
        self.turns[number] = turn
        self.ask_main(number)
        return turn.wait(MAIN_WAIT)

    def _find_main(self):
        libc = ctypes.CDLL(None)
        try:
            queue = ctypes.addressof(ctypes.c_char.in_dll(libc, "_dispatch_main_q"))
            ask = libc.dispatch_async_f
        except (AttributeError, ValueError) as e:
            raise OSError("no main queue: %s" % e)
        ask.restype, ask.argtypes = None, [ctypes.c_void_p, ctypes.c_void_p, _work]
        callback = _work(self._turn)
        _kept.append(callback)
        self.ask_main = lambda number: ask(queue, number, callback)

    def _turn(self, number):
        """On the main thread. Nothing is raised into it."""
        turn = self.turns.pop(number, None)
        if turn is None:
            return
        pool = self.pool()
        try:
            turn.run()
        finally:
            self.drain(pool)


class Turn:
    """Something the main thread is asked to do (`ObjC.main`)."""

    def __init__(self, work, undo=None, must=False):
        self.work, self.undo, self.must = work, undo, must
        self.answer = self.error = None
        self.ran = self.given_up = False
        self.lock = threading.Lock()        # it's either answered or undone, whichever comes first
        self.done = threading.Event()

    def run(self):
        with self.lock:
            if self.given_up and not self.must:
                return
        try:
            self.answer = self.work()
        except BaseException as e:
            self.error = e
        with self.lock:
            self.ran = True
            undo = self.undo if self.given_up and self.error is None else None
        self.done.set()
        if undo is not None:
            try:
                undo(self.answer)
            except Exception:
                pass

    def wait(self, seconds):
        self.done.wait(seconds)
        with self.lock:
            if not self.ran:
                self.given_up = True
                raise Late("a-Shell's main thread didn't answer")
        if self.error is not None:
            raise self.error
        return self.answer
