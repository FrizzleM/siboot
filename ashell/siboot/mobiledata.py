"""Mobile Data Mode (beta): SideInstaller 2.3.0's (its MobileDataMode.swift),
in siboot. Only for a tunnel through the loopback: with a pairing file that
needs no VPN, siboot connects by itself with Wi-Fi or Personal Hotspot on
(App._dial), which the offer says is simpler.

While this iPhone is on mobile data and not on Wi-Fi, iOS keeps its remote
pairing listener closed, so every new tunnel the loopback would carry to it
is refused, on every port (`netinfo.Links.mobile_only`). In Airplane Mode the
listener is open, and a tunnel opened then keeps working once mobile data is
back (SideInstaller's notes: iPhone 16, iOS 27.2.1, 2026-11-26), as
StikDebug's Airplane Mode hint relies on.

So, once the user agrees, what they started has them turn Airplane Mode on
before each new tunnel, opens it, and has them turn Airplane Mode off again
before a step that needs the internet. siboot keeps its tunnel while it
answers anyway (`App.device`), and every service it uses goes through that
one tunnel on siboot's own TCP stack, so the tunnel opened in Airplane Mode
carries the rest. While the mode is on, JIT asks RSD again through it once
the disk image is on, instead of opening another.

Only what the user starts asks: an install, or a task the page asked for
with a tap. A tool's list read as its page opens (`quiet`) never does, nor
does `siboot refresh` with no page to answer on (`App.headless`), nor a
Shortcut's while the page isn't in front (`alone`). Pairing
still needs Wi-Fi: siboot announces itself to Settings at the Wi-Fi address.
Every step is logged under "Mobile Data Mode:", to tell which features it
works for. The loopback has to keep running in Airplane Mode: LocalDevVPN
does, WireGuard doesn't (it pauses without a network), so through WireGuard
it isn't offered."""

import threading
import time

from . import http
from .ashell import app_name
from .device import session as session_mod
from .log import line as log
from .pairing import netinfo

# Why Airplane Mode has to go off before the next step: the popup's sentence,
# and the log's words.
NEEDS = {
    "install": ("Next, siboot signs in to Apple, downloads the app and has Apple sign it, which needs the internet.",
                "sign-in, download and signing"),
    "refresh": ("Next, siboot signs in to Apple and has Apple sign the apps again, which needs the internet.",
                "sign-in and signing"),
    "apple": ("Next, siboot signs in to Apple, which needs the internet.", "sign-in"),
    "download": ("Next, siboot downloads the app, which needs the internet.", "the download"),
    "disk image": ("Next, siboot downloads the developer disk image and has Apple sign it for this iPhone, which "
                   "needs the internet.", "the disk image"),
    "route": ("Next, siboot asks a server on the internet for the route.", "the route"),
}

# What a popup waits for, shown under its steps.
WAIT_AIRPLANE = "Waiting for Airplane Mode…"
WAIT_MOBILE = "Waiting for mobile data…"


def wait_vpn(via):
    """What the Airplane Mode popup waits for when the loopback stopped
    (`via`: the app it went through, session.loopback_kind)."""
    if via == session_mod.LOCALDEVVPN:
        return "Airplane Mode is on, but LocalDevVPN isn't connected. Open it and connect it again."
    return "Airplane Mode is on, but Loopback isn't. Turn it on again."


def keep_on(via):
    return "LocalDevVPN connected" if via == session_mod.LOCALDEVVPN else "Loopback on"

# Where a request is tried once mobile data is back: the host the sign-in
# goes to first.
INTERNET = ("gsa.apple.com", 443)


def internet(timeout=2):
    """Whether a request gets through now: mobile data has an address a
    moment before it does."""
    try:
        http.dial(*INTERNET, timeout, http.proxy_for("https", INTERNET[0])).close()
        return True
    except (OSError, http.HttpError):
        return False


class Action:
    """One thing the user started, from its first step to its last. It asks
    at most once whether to use Mobile Data Mode."""

    def __init__(self, name, quiet=False, cancelled="Cancelled.", alone=False):
        self.name = name
        self.quiet = quiet            # a page's own load, which never asks
        self.alone = alone            # a Shortcut's, with no one at the page to ask
        self.cancelled = cancelled    # what a Cancel ends it with
        self.started = time.monotonic()
        self.accepted = None          # the answer to the offer; None until it's been asked
        self.skipped = False          # quiet, on mobile data alone: ends without a word
        self.ended = False
        self.tunnels = 0              # tunnels opened in Airplane Mode for it
        self.airplane = 0             # times Airplane Mode was asked for, on and off


class Mode:
    """Mobile Data Mode for one App. Its popups are the App's questions
    (kind "mobile"); `on`, the "connecting" popup and the "you can turn off
    Airplane Mode" note are in the App's state (`i["mobile"]`)."""

    def __init__(self, app, cancelled):
        self.app = app
        self.cancelled = cancelled    # the App's Cancelled
        self.on = False               # from the first yes until Wi-Fi is back
        self.dialing = False          # a dial in Airplane Mode, until it ends
        self.watching = False

    def _set(self, **values):
        with self.app.lock:
            self.app.i["mobile"].update(values)

    def _log(self, text):
        log("Mobile Data Mode: %s" % text)

    # ------------------------------------------------------------ actions

    def begin(self, name, quiet=False, cancelled="Cancelled.", alone=False):
        """What the user started, on its own thread (an install or a task)."""
        action = Action(name, quiet, cancelled, alone)
        self.app.local.mobile = action
        return action

    def action(self):
        a = getattr(self.app.local, "mobile", None)
        return a if a is not None and not a.ended else None

    def can_ask(self):
        a = self.action()
        return a is not None and not a.quiet and not a.alone and not self.app.headless

    def finish(self, action):
        """At the end of what `begin` started, whichever way it went."""
        action.ended = True
        if self.dialing:
            self.dialing = False
            self._set(connecting=False)
        if action.accepted is not True and not action.airplane:
            return
        self._log("%s ended after %.0f s: %d tunnel(s) opened in Airplane Mode, Airplane Mode asked for %d "
                  "time(s)." % (action.name, time.monotonic() - action.started, action.tunnels, action.airplane))
        if self.on and netinfo.links().offline:
            self._note()

    # ------------------------------------------------------------ tunnels

    def prepare(self, again=False):
        """Before a new tunnel is opened. On mobile data alone, in something
        the user started, it asks whether to use Mobile Data Mode (once per
        action), then has Airplane Mode turned on and waits for it. Raises
        the App's Cancelled when the user would rather use Wi-Fi, or
        cancels. Otherwise nothing is asked, and the route check after it
        says why the tunnel can't open, if it can't. `again`: the tunnel
        kept from Airplane Mode has closed."""
        if session_mod.override_endpoint():
            return
        links = netinfo.links()
        if links.wifi:
            self.leave("Wi-Fi is on")
            return
        a = self.action()
        if not links.mobile_only:
            # Airplane Mode is on already (or ifconfig can't tell): the tunnel opens as it is.
            if self.on and links.known and a is not None:
                self.dialing = True
                self._set(connecting=True, note=False)
            return
        if not self.can_ask():
            if a is not None and a.quiet:
                a.skipped = True
                self._log("%s not started on mobile data (%s): it wasn't a tap." % (a.name, links.summary()))
            return
        if not session_mod.vpn_up():
            return                    # the route check says to turn on Loopback
        via = session_mod.loopback_kind()
        if via == session_mod.WIREGUARD:
            self._log("not offered for %s: WireGuard stops in Airplane Mode." % a.name)
            return                    # the route check says to join Wi-Fi
        self._accept(a, links)
        a.airplane += 1
        started = time.monotonic()
        self._log("the tunnel kept for %s has closed; asking for Airplane Mode again." % a.name if again else
                  "asking for Airplane Mode, for a new tunnel (%s)." % a.name)

        def poll():
            now = netinfo.links()
            if now.wifi:
                self._log("Wi-Fi came on instead, so the tunnel opens the usual way.")
                return True
            if now.mobile:
                return WAIT_AIRPLANE
            if session_mod.vpn_up(tries=1, quiet=True):
                self._log("Airplane Mode is on after %.1f s (%s)." % (time.monotonic() - started, now.summary()))
                return True
            return wait_vpn(via)

        self.app.hold(dict(stage="airplane_on", title="Turn on Airplane Mode",
                           message="The connection siboot kept has closed, so it needs a new one." if again else "",
                           steps=["Open Control Center: swipe down from the top-right corner of the screen.",
                                  "Tap Airplane Mode to turn it on. Leave Wi-Fi off and %s." % keep_on(via),
                                  "Come back to %s. siboot carries on by itself." % app_name()]),
                      poll, a.cancelled)
        self.dialing = not netinfo.links().wifi
        if self.dialing:
            self._set(connecting=True)

    def dial_ended(self, opened):
        """After the dial `prepare` was for, whichever way it went."""
        if self.dialing and opened:
            a = self.action()
            if a is not None:
                a.tunnels += 1
            self._log("tunnel opened in Airplane Mode (%s)." % netinfo.links().summary())
        self.dialing = False
        self._set(connecting=False)

    def require_internet(self, need):
        """Before a step that needs the internet, while Mobile Data Mode is on,
        in something the user started: if Airplane Mode is still on, has it
        turned off and waits until the iPhone is online again. The tunnel
        stays open meanwhile. Nothing otherwise."""
        if not self.on or not self.can_ask():
            return
        if not netinfo.links().offline:
            return
        a = self.action()
        a.airplane += 1
        sentence, words = NEEDS[need]
        started = time.monotonic()
        self._log("asking for Airplane Mode off, for %s." % words)

        def poll():
            now = netinfo.links()
            if now.mobile or now.wifi:
                self._log("online again after %.1f s (%s)." % (time.monotonic() - started, now.summary()))
                return True
            return WAIT_MOBILE

        self.app.hold(dict(stage="airplane_off", title="Turn off Airplane Mode",
                           message="siboot is connected, and keeps its connection once mobile data is back.",
                           notes=[sentence],
                           steps=["Open Control Center again.", "Tap Airplane Mode to turn it off.",
                                  "Come back to %s. siboot carries on once mobile data is back." % app_name()]),
                      poll, a.cancelled)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.app.check_cancel()
            if internet():
                return
            time.sleep(0.5)
        self._log("still no answer from %s; going on anyway." % INTERNET[0])

    def leave(self, why):
        """Back to the usual way: Wi-Fi is on, or a tunnel opened with no VPN."""
        if not self.on:
            return
        self.on = False
        self._set(on=False)
        self._log("%s, so tunnels open the usual way again." % why)

    # ------------------------------------------------------------ asking

    def _accept(self, a, links):
        if a.accepted is True:
            return
        if a.accepted is False:
            raise self.cancelled(a.cancelled)
        self._log("offered for %s (%s)." % (a.name, links.summary()))
        self._set(note=False)
        # Not the hotspot where it's on and didn't do, or where the pairing file can't connect over it.
        hotspot = self.app.snapshot_device()["direct"] and not links.hotspot
        answer = self.app.ask(
            "mobile", "Try Mobile Data Mode?",
            "This iPhone is on mobile data, not Wi-Fi, and iOS doesn't accept new connections through the loopback "
            "then.",
            notes=["Mobile Data Mode works around that with Airplane Mode: you turn it on while siboot connects, and "
                   "off again when siboot needs the internet. siboot tells you when."],
            button="Try Mobile Data Mode", stage="offer",
            tip="Wi-Fi or Personal Hotspot is simpler: with either on, siboot connects by itself. Turn one on and "
                "try again." if hotspot else
                "Wi-Fi is the stable way, and the safer one. To use it, turn on Wi-Fi and try again.",
            other="Use Wi-Fi or Hotspot Instead" if hotspot else "Use Wi-Fi Instead")
        a.accepted = answer is True
        if answer is not True:
            # "Use Wi-Fi (or Hotspot) Instead" ends it like Cancel: the offer already said how.
            self._log("declined for %s." % a.name if answer is False else "stopped from its popup.")
            raise self.cancelled(a.cancelled)
        self._log("accepted for %s." % a.name)
        self.on = True
        self._set(on=True)

    def _note(self):
        """"You can turn off Airplane Mode", until the iPhone is online."""
        self._set(note=True)
        if self.watching:
            return
        self.watching = True

        def watch():
            try:
                while True:
                    time.sleep(1)
                    with self.app.lock:
                        if not self.app.i["mobile"]["note"]:
                            return
                    now = netinfo.links()
                    if now.mobile or now.wifi:
                        self._set(note=False)
                        return
            finally:
                self.watching = False

        threading.Thread(target=watch, daemon=True, name="mobile-note").start()

    def close_note(self):
        self._set(note=False)
