"""Silent audio that keeps a-Shell running behind an app whose JIT requests
siboot answers (device/jit.py): a request that comes while a-Shell is
stopped is never answered, and on a device with TXM the app cannot go on
without it (BariStore's owner, 1.3.3-alpha.1: "yalnızca gerekliyse", only then).
And behind the app a simulated location is for (location.py): iOS takes it
back once siboot stops sending it. As
StikDebug's BackgroundAudioManager does: the playback category mixed with
other apps' sound (the app's own plays on; a mixed sound has no Now Playing
entry), an AVAudioEngine looping a second of silence, checked every 2 s (the
app's sound can take the session away). a-Shell has the audio background
mode and Python runs in its process: AVFoundation is called through ctypes
(objc.py). Elsewhere (Linux, tests) there is no audio session and nothing is
kept running."""

import ctypes
import threading

from .log import line as log
from .objc import ID, ObjC

MIX_WITH_OTHERS = 1             # AVAudioSessionCategoryOptionMixWithOthers
NOTIFY_OTHERS = 1               # AVAudioSessionSetActiveOptionNotifyOthersOnDeactivation
LOOPS = 1                       # AVAudioPlayerNodeBufferLoops

_lock = threading.Lock()
_holders = 0
_done = None
_on = threading.Event()         # the audio plays


class Session:
    """a-Shell's audio session, set to play whatever Silent Mode says and mixed
    with other apps' sound while something here plays: the silence below, or a
    sound in Silent Mode (sounds.py). The first to take it sets it, and the
    last to give it back sets it as it was."""

    def __init__(self):
        self.lock, self.users, self.before = threading.Lock(), 0, None

    def take(self, o):
        """Raises OSError, and it isn't taken, when iOS refuses."""
        with self.lock:
            shared = o.call(ID, o.cls("AVAudioSession"), "sharedInstance")
            if self.users == 0:
                category = o.call(ID, o.call(ID, shared, "category"), "retain")
                options = o.call(ctypes.c_ulong, shared, "categoryOptions")
                if not o.call(ctypes.c_bool, shared, "setCategory:withOptions:error:",
                              (ID, o.string("AVAudioSessionCategoryPlayback")), (ctypes.c_ulong, MIX_WITH_OTHERS),
                              (ID, None)):
                    o.call(None, category, "release")
                    raise OSError("the audio session refused its category")
                self.before = category, options
            self.users += 1
            self.activate(o)

    def activate(self, o):
        o.call(ctypes.c_bool, o.call(ID, o.cls("AVAudioSession"), "sharedInstance"), "setActive:error:",
               (ctypes.c_bool, True), (ID, None))

    def give_back(self, o):
        with self.lock:
            self.users -= 1
            if self.users:
                return
            (category, options), self.before = self.before, None
            shared = o.call(ID, o.cls("AVAudioSession"), "sharedInstance")
            o.call(ctypes.c_bool, shared, "setActive:withOptions:error:", (ctypes.c_bool, False),
                   (ctypes.c_ulong, NOTIFY_OTHERS), (ID, None))
            o.call(ctypes.c_bool, shared, "setCategory:withOptions:error:", (ID, category), (ctypes.c_ulong, options),
                   (ID, None))
            o.call(None, category, "release")


session = Session()


class Silence:
    """One AVAudioEngine playing silence."""

    def __init__(self):
        o = self.o = ObjC("AVFoundation")
        self.taken, self.engine, self.player = False, None, None
        pool = o.pool()
        try:
            session.take(o)
            self.taken = True
            self.engine, self.player = o.new("AVAudioEngine"), o.new("AVAudioPlayerNode")
            o.call(None, self.engine, "attachNode:", (ID, self.player))
            mixer = o.call(ID, self.engine, "mainMixerNode")
            form = o.call(ID, mixer, "outputFormatForBus:", (ctypes.c_ulong, 0))
            frames = int(o.call(ctypes.c_double, form, "sampleRate")) if form else 0
            if not (self.engine and self.player and frames and o.call(ctypes.c_uint32, form, "channelCount")):
                # AVAudioEngine raises an Objective-C exception on what follows without them: a-Shell would end.
                raise OSError("no audio output")
            o.call(None, self.engine, "connect:to:format:", (ID, self.player), (ID, mixer), (ID, form))
            # A new buffer is zeros: silence.
            buffer = o.call(ID, o.call(ID, o.cls("AVAudioPCMBuffer"), "alloc"), "initWithPCMFormat:frameCapacity:",
                            (ID, form), (ctypes.c_uint32, frames))
            if not buffer:
                raise OSError("no audio buffer")
            o.call(None, buffer, "setFrameLength:", (ctypes.c_uint32, frames))
            o.call(None, self.player, "scheduleBuffer:atTime:options:completionHandler:", (ID, buffer), (ID, None),
                   (ctypes.c_ulong, LOOPS), (ID, None))
            o.call(None, buffer, "release")
            self.check()
        except Exception:
            self.close()
            raise
        finally:
            o.drain(pool)

    def check(self):
        """Plays again if it stopped (another app's sound took the session)."""
        o = self.o
        pool = o.pool()
        try:
            if o.call(ctypes.c_bool, self.engine, "isRunning") and o.call(ctypes.c_bool, self.player, "isPlaying"):
                return
            session.activate(o)
            if not o.call(ctypes.c_bool, self.engine, "isRunning") and \
                    not o.call(ctypes.c_bool, self.engine, "startAndReturnError:", (ID, None)):
                # A player node told to play while its engine stops raises an exception: not asked.
                raise OSError("the audio engine did not start")
            o.call(None, self.player, "play")
        finally:
            o.drain(pool)

    def close(self):
        """Stops, and gives the session back (a message to nil does nothing:
        this also undoes an engine made halfway)."""
        o = self.o
        pool = o.pool()
        try:
            o.call(None, self.player, "stop")
            o.call(None, self.engine, "stop")
            if self.taken:
                self.taken = False
                session.give_back(o)
            for x in (self.player, self.engine):
                o.call(None, x, "release")
        finally:
            o.drain(pool)


def _keep(done):
    try:
        silence = Silence()
    except Exception as e:
        log("awake: no silent audio: %s" % e)
        return
    log("awake: silent audio on")
    _on.set()
    try:
        while not done.wait(2):
            try:
                silence.check()
            except Exception as e:
                log("awake: %s" % e)
    finally:
        _on.clear()
        silence.close()
        log("awake: silent audio off")


def on():
    """Whether a-Shell goes on running behind other apps for now."""
    return _on.is_set()


def hold():
    """Keeps a-Shell running until the function returned is called (once);
    holds overlap."""
    global _holders, _done
    with _lock:
        _holders += 1
        if _holders == 1:
            _done = threading.Event()
            threading.Thread(target=_keep, args=(_done,), daemon=True, name="awake").start()
    released = []

    def release():
        global _holders
        with _lock:
            if released:
                return
            released.append(True)
            _holders -= 1
            if _holders == 0:
                _done.set()
    return release
