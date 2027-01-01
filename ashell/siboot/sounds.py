"""The page's sound effects: SideInstaller's (SoundEffects.swift), drawn here
in code note by note as it draws them, kept as short WAV files, and played as
system sounds. So Silent Mode mutes them, like keyboard clicks, and they mix
with whatever else plays. The page asks for one at a tap (web.py's /api/sound);
Settings › Sounds turns them off.

iOS mutes system sounds in Silent Mode only while the app's audio session
follows Silent Mode. The one that keeps a-Shell running (awake.py) doesn't, nor
does a Picture in Picture's: meanwhile the ringer's state decides, as
SpringBoard posts it. One that can't be read comes back 0, so in doubt it stays
quiet. a-Shell sets its session up for media from the start, so in it that's
always. Settings says when it's why nothing is heard.

Settings can have them play in Silent Mode too. A system sound can't: iOS mutes
it unless the session is active, and a-Shell's isn't (heard on an iPhone with
iOS 27.3, 2027-01-01). So one is played as media then (`Loud`)."""

import array
import ctypes
import math
import os
import sys
import threading
import time

from . import ashell, awake, state
from .log import line as log
from .objc import ID, ObjC

RATE = 44100
FORM = 1                # of the files kept: another number has them drawn again
LINGER = 2.0            # s the audio session is kept after a sound played as media: the longest lasts 1.35
FOLLOWS_SILENT_MODE = ("AVAudioSessionCategoryAmbient", "AVAudioSessionCategorySoloAmbient")

# A note's overtones: [(its pitch as a multiple of the note's, level, its ring as a part of the note's)].
WOOD = [(2, .3, .6), (3, .08, .4)]
MALLET = [(2, .28, .55), (3, .1, .35), (4.2, .05, .25)]
GLASS = [(2, .22, .5), (3.01, .08, .3), (5.4, .035, .15)]
MUTED = [(2, .45, .45), (3, .12, .3)]
SOFT = [(2, .2, .5)]


def note(pitch, ring, at=0.0, to=None, glide=0.0, level=1.0, attack=.002, over=()):
    """One struck `at` s into the sound: its pitch may slide `to` another over
    `glide` s, and it falls to about a third in `ring` s."""
    return pitch, ring, at, to, glide, level, attack, over


# name: (notes, how loud its click of noise is, s, its loudest sample)
SOUNDS = {
    # A primary button: a round, soft knock.
    "press": ([note(640, .035, to=420, glide=.05, attack=.001, over=WOOD), note(1760, .018, level=.16, attack=.001)],
              .3, .18, .5),
    # Another button: a light tick.
    "tap": ([note(1900, .012, to=1450, glide=.012, attack=.0008, over=[(2, .25, .5)])], .22, .07, .32),
    # A tab, a row, a list that opens: the quietest one.
    "tick": ([note(2600, .006, to=2250, glide=.006, attack=.0005)], .12, .04, .2),
    # Turned on: two quick notes up. Turned off: the same two down.
    "rise": ([note(990, .04, over=SOFT), note(1480, .07, at=.05, over=SOFT)], 0, .26, .3),
    "fall": ([note(1480, .04, over=SOFT), note(990, .07, at=.05, over=SOFT)], 0, .26, .26),
    # A popup closed by hand: a short slide down.
    "dismiss": ([note(1150, .05, to=540, glide=.09, attack=.003, over=[(2, .15, .5)])], 0, .2, .24),
    # Something worked: four bright notes up.
    "success": ([note(p, .42 if i == 3 else .16, at=i * .075, level=.8 + i * .065, over=MALLET)
                 for i, p in enumerate((880.0, 1108.73, 1318.51, 1760.0))], 0, 1.35, .5),
    # Something went wrong: two soft notes down.
    "error": ([note(659.25, .11, to=650, glide=.1, attack=.004, over=MUTED),
               note(523.25, .2, at=.14, to=512, glide=.25, attack=.004, over=MUTED)], 0, .95, .52),
    # Something needs the user: a glassy ding.
    "attention": ([note(784, .05, level=.55, over=GLASS), note(1046.5, .34, at=.065, over=GLASS)], 0, 1.2, .45),
}


def drawn(notes, click, length, peak):
    """The samples of a sound, 16 bits each."""
    count = int(length * RATE)
    mix = [0.0] * count
    sin, exp = math.sin, math.exp
    for pitch, ring, at, to, glide, level, attack, over in notes:
        first = int(at * RATE)
        last = min(count, first + int(ring * 9 * RATE))         # past that it's below -78 dB
        slide = math.log(to / pitch) if to and glide > 0 else 0.0
        partials = [(1, 1.0, ring)] + [(ratio, part, ring * short) for ratio, part, short in over]
        phase = 0.0
        for i in range(first, last):
            t = (i - first) / RATE
            phase += 2 * math.pi * (pitch * exp(slide * min(t / glide, 1)) if slide else pitch) / RATE
            sample = 0.0
            for ratio, part, rings in partials:
                sample += part * sin(phase * ratio) * exp(-t / rings)
            mix[i] += level * (sin(math.pi / 2 * t / attack) ** 2 if t < attack else 1) * sample
    if click:
        # White noise, high-passed, gone within a few milliseconds.
        seed, before = 0x9E3779B9, 0.0
        for i in range(min(count, RATE // 100)):
            seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
            noise = seed / 0xFFFFFFFF * 2 - 1
            mix[i] += click * (noise - before) * exp(-i / RATE / .0012)
            before = noise
    fade = min(count, int(.008 * RATE))
    for i in range(fade):
        mix[count - 1 - i] *= i / fade
    scale = peak / max(map(abs, mix))
    return [int(max(-1, min(1, m * scale)) * 32767) for m in mix]


def wav(samples):
    """A 16-bit mono WAV file."""
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    data = data.tobytes()
    number = lambda n, size: n.to_bytes(size, "little")
    return (b"RIFF" + number(36 + len(data), 4) + b"WAVEfmt " + number(16, 4) + number(1, 2) + number(1, 2)
            + number(RATE, 4) + number(RATE * 2, 4) + number(2, 2) + number(16, 2) + b"data" + number(len(data), 4) + data)


def files():
    """{name: its file}, drawn the first time and kept."""
    folder = state.path("sounds-%d" % FORM)
    os.makedirs(folder, exist_ok=True)
    kept = {}
    for name, sound in SOUNDS.items():
        kept[name] = os.path.join(folder, name + ".wav")
        if not os.path.exists(kept[name]):
            state.write_private(kept[name], wav(drawn(*sound)))
    return kept


class Loud:
    """The sounds as media, which Silent Mode doesn't mute, at the volume of
    media. What else plays goes on: the session is mixed, and a-Shell's again
    once it's been quiet for a moment."""

    def __init__(self, o, files):
        self.o, self.files, self.players = o, files, {}
        self.taken, self.over = False, 0.0

    def play(self, name):
        """Under `_lock`, as `let_go`."""
        o = self.o
        pool = o.pool()
        try:
            if not self.taken:
                awake.session.take(o)
                self.taken = True
                threading.Thread(target=self._linger, daemon=True, name="loud").start()
            self.over = time.monotonic() + LINGER
            if name not in self.players:
                url = o.call(ID, o.cls("NSURL"), "fileURLWithPath:", (ID, o.string(self.files[name])))
                player = o.call(ID, o.call(ID, o.cls("AVAudioPlayer"), "alloc"), "initWithContentsOfURL:error:",
                                (ID, url), (ID, None))
                if not player:
                    raise OSError("no player")
                self.players[name] = player
            o.call(None, self.players[name], "setCurrentTime:", (ctypes.c_double, 0.0))
            if not o.call(ctypes.c_bool, self.players[name], "play"):
                raise OSError("iOS didn't play it")
        finally:
            o.drain(pool)

    def _linger(self):
        while True:
            with _lock:
                left = self.over - time.monotonic()
                if left <= 0 or not self.taken:
                    return self.let_go()
            time.sleep(left)

    def let_go(self):
        if not self.taken:
            return
        self.taken = False
        pool = self.o.pool()
        try:
            for player in self.players.values():
                self.o.call(None, player, "stop")
                self.o.call(None, player, "release")
            self.players = {}
            awake.session.give_back(self.o)
        finally:
            self.o.drain(pool)


class Player:
    """The sounds, registered with iOS."""

    def __init__(self):
        self.o = ObjC("AVFoundation", "AudioToolbox")
        self.box = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
        self.box.AudioServicesCreateSystemSoundID.argtypes = [ID, ctypes.POINTER(ctypes.c_uint32)]
        self.box.AudioServicesPlaySystemSound.argtypes = [ctypes.c_uint32]
        self.box.AudioServicesPlaySystemSound.restype = None
        self.libc, self.ringer = ctypes.CDLL(None), None
        self.ids, self.silent = {}, False
        pool = self.o.pool()
        try:
            kept = files()
            self.loud = Loud(self.o, kept)
            for name, path in kept.items():
                url = self.o.call(ID, self.o.cls("NSURL"), "fileURLWithPath:", (ID, self.o.string(path)))
                number = ctypes.c_uint32()
                status = self.box.AudioServicesCreateSystemSoundID(url, ctypes.byref(number))
                if status == 0:
                    self.ids[name] = number.value
                else:
                    log("sounds: iOS doesn't take %s (%d)" % (name, status))
        finally:
            self.o.drain(pool)

    def allowed(self):
        """Whether Silent Mode lets a sound play."""
        pool = self.o.pool()
        try:
            session = self.o.call(ID, self.o.cls("AVAudioSession"), "sharedInstance")
            if self.o.text(self.o.call(ID, session, "category")) in FOLLOWS_SILENT_MODE:
                return True             # iOS sees to it
        finally:
            self.o.drain(pool)
        return self.rings()

    def rings(self):
        """Whether iOS says the ringer is on."""
        if self.ringer is None:
            token = ctypes.c_int()
            if self.libc.notify_register_check(b"com.apple.springboard.ringerstate", ctypes.byref(token)) != 0:
                return False
            self.ringer = token
        rings = ctypes.c_uint64()
        return self.libc.notify_get_state(self.ringer, ctypes.byref(rings)) == 0 and rings.value != 0

    def play(self, name, always=False):
        """`always`: also in Silent Mode."""
        if name not in self.ids:
            return
        silent = not self.allowed()
        if silent and not self.silent:
            log("sounds: the ringer is off, or iOS doesn't say: %s" % ("played all the same" if always else "none"))
        self.silent = silent
        if always and not self.rings():
            self.loud.play(name)
        elif not silent:
            self.box.AudioServicesPlaySystemSound(self.ids[name])


_player = None
_lock = threading.Lock()


def prepare():
    """Has them ready for the first tap: drawing them takes a second or two,
    once. Only in a-Shell."""
    if ashell.is_ashell():
        threading.Thread(target=_prepare, daemon=True, name="sounds").start()


def _prepare():
    global _player
    try:
        _player = Player()
    except Exception as e:
        log("sounds: none (%s)" % e)


def silent():
    """Whether Silent Mode kept the last sound from playing, as far as iOS
    says (Settings › Sounds)."""
    return _player is not None and _player.silent


def stop():
    """siboot ends: a-Shell's audio session is its own again at once."""
    if _player is not None:
        with _lock:
            _player.loud.let_go()


def play(name):
    settings = state.settings()
    if _player is None or not settings["sounds"]:
        return
    try:
        with _lock:
            _player.play(name, settings["sounds_silent"])
    except Exception as e:
        log("sounds: %s not played (%s)" % (name, e))
