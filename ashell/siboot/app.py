"""siboot while it runs: SideInstaller's app, served as a page. The state the
page shows, the install run with SideInstaller's eight steps, the one tool
task at a time, the popups it asks through, and the device and Apple
sessions it keeps between them (BariStore's app is the model).

Each install or tool task runs on a thread of its own. Python can't stop a
thread from outside, so Cancel ends the run on the page at once and the
thread stops at its next step, question or download piece."""

import base64
import os
import threading
import time
import traceback

from . import VERSION, ashell, catalog, devportal, handoff, held, http, install, lcapps, loopback, mobiledata, sources, state
from .apple import anisette, gsa, portal as portal_mod
from .device import jit, services, session as session_mod, tcp, tls_psk, xpc
from .log import line as log
from .pairing import flow, imported, netinfo
from .sign import bundle, p12

# SideInstaller's eight steps, as its Install tab names them.
STEPS = ("network", "pair", "connect", "signin", "download", "sign", "install", "finish")
PENDING, ACTIVE, WAITING, DONE, FAILED = "pending", "active", "waiting", "done", "failed"

DEVMODE_OFF = "Developer Mode is off."
NO_DEVICE = "This iPhone isn't paired yet. Pair it in Tools › Pairing."
# Below iOS 27 Settings has no Pair with siboot: a pairing file made on a
# computer is imported instead (pairing/imported.py), as SideInstaller asks.
NEEDS_PAIRING_FILE = ("iOS %s can't pair with itself: that needs iOS 27. Import a pairing file made on a computer "
                      "in Tools › Pairing.")
IMPORTED_REFUSED = ("This iPhone doesn't take the pairing file you imported (%s): it's for another iPhone, or this "
                    "one was erased or its computers' trust reset since. Make a new one on a computer and import it.")
# A file with a lockdown record needs no VPN; iLoader's has both records, so
# Loopback works with it as the backup on every iOS.
IMPORT_GUIDE = {"title": "Import a pairing file", "action": ["Open Tools › Pairing", "#tools/pairing"], "steps": [
    "On a computer, open iLoader with this iPhone plugged in and unlocked.",
    "Choose Manage Pairing File, then Export. (No iLoader? idevice_pair's “Lockdown” file and jitterbugpair's work "
    "too.)",
    "Put the file in Files on this iPhone (AirDrop, iCloud Drive).",
    "In siboot, open Tools › Pairing and tap Import pairing file."]}
# From iOS 27 on a refused file isn't replaced behind the user's back: one
# with a lockdown record needs no VPN, and pairing this iPhone with itself does.
NEW_FILE_GUIDE = {"title": "Import a new pairing file", "action": ["Open Tools › Pairing", "#tools/pairing"], "steps": [
    "Make a new pairing file on the computer, and import it in Tools › Pairing.",
    "No computer around? Tap Pair again there: this iPhone pairs with itself, and siboot connects through Loopback."]}
# iOS refused a fourth app (install.TooManyApps).
TOO_MANY_APPS = {"title": "Three sideloaded apps already", "action": ["Show sideloaded apps", "#tools/apps"], "steps": [
    "Expired apps count too. Delete one you no longer need from the Home Screen.",
    "Not on the Home Screen? Tools › Sideloaded apps lists them all: delete it there, or in Settings › General › "
    "iPhone Storage.",
    "Then tap Install again."]}
# An IPA picked in Files or got from a link, until it's known to be an app (App.set_custom).
CUSTOM_PART = "Custom.part"
BUSY = "siboot is busy. Try again when it’s done."
PAIRING_NEEDS_WIFI = ("Pairing needs Wi-Fi: siboot shows itself to Settings over Wi-Fi. Join Wi-Fi and pair once; "
                      "after that, Mobile Data Mode (beta) works on mobile data.")
# Under the Turn on Loopback popup while nothing answers.
WAITING_LOOPBACK = "Waiting for Loopback…"
# Under the popup of a pairing file that needs no VPN (App.wait_for_way).
WAITING_NETWORK = "Waiting for Wi-Fi or Personal Hotspot…"
WAITING_OTHER = "Waiting for another network…"
WAITING_BACKUP = "Waiting for another network, or for Loopback…"
# A popup's Try again (App.hold).
AGAIN = "again"
# At most this long for a tunnel with no VPN at one address: its own limit
# (lockdown.DIRECT_LIMIT) ends it well before.
DIRECT_BOUND = 20
# How this iPhone is reached (reach_of).
DIRECT, BACKUP, NETWORK, LOOPBACK, FAILED_HERE = "direct", "backup", "network", "loopback", "failed"
# How long a Shortcut's task waits for Loopback, which its Set VPN turned on
# just before: the WireGuard app tries a server that didn't answer (siboot,
# not running yet) again after 5 s.
SHORTCUT_LOOPBACK_WAIT = 8


def route_guide(why):
    """An install's guide for a route check that failed (session.route)."""
    if why == session_mod.MOBILE_DATA_WIREGUARD:
        return {"title": "Join Wi-Fi", "action": None, "steps": [
            "Join Wi-Fi: WireGuard stops in Airplane Mode, so Mobile Data Mode can't use it.", "Tap Install again."]}
    if why == session_mod.WIREGUARD_TAKEN:
        return {"title": "Close the other app", "action": None, "steps": [
            "Swipe SideStore and SideInstaller away in the App Switcher.", "Tap Install again."]}
    return {"title": "Turn on Loopback", "action": ["Set up Loopback", "loopback"], "steps": [
        "Join Wi-Fi.", "Turn on Loopback in WireGuard.", "Tap Install again."]}


class Failure(Exception):
    """A task's end, in words for the page, with SideInstaller's guide for it
    when there's one ({title, steps, action: [label, what] or None})."""

    def __init__(self, message, guide=None):
        super().__init__(message)
        self.guide = guide


class Cancelled(Failure):
    pass


def unpaired_device():
    """What the page knows of the iPhone before a pairing. `imported`: the
    pairing file's name when siboot connects with one imported. `reach`: how
    it's reached now (reach_of), None before the first look."""
    return dict({"paired": False, "name": "", "udid": "", "model": "", "ios": "", "devmode": None, "vpn": None,
                 "via": None, "mobile": None, "imported": "", "reach": None}, **ways_of(None))


def ways_of(record):
    """How a pairing file (or none yet) connects, for the page: `direct`, with
    no VPN (flow.opens_directly); `backup`, through the loopback on this iOS
    (flow.backup_opens)."""
    return {"direct": flow.opens_directly(record), "backup": record is None or flow.backup_opens(record)}


def reach_of(direct, failed, backup, wifi, opens_directly):
    """How things stand between siboot and this iPhone (SideInstaller's
    Engine.reach). `direct`: it has an address of its own to dial with no
    VPN, and `failed` when no tunnel opened there the last time; `backup`:
    the loopback is on and opens a tunnel with this pairing file. DIRECT or
    BACKUP: it connects that way. NETWORK: there's no Wi-Fi (nor, where the
    file needs no VPN, a hotspot). LOOPBACK: the file connects only through
    it, and it's off. FAILED_HERE: it didn't open on this network and the
    backup isn't on; a Wi-Fi that gives no IPv4 address leaves only the
    backup too."""
    if direct and not failed:
        return DIRECT
    if backup:
        return BACKUP
    if not opens_directly:
        return LOOPBACK if wifi else NETWORK
    return FAILED_HERE if direct or wifi else NETWORK


def not_paired():
    """Why there's no device yet: not paired, or (below iOS 27, which can't
    pair with itself) no pairing file imported."""
    return NO_DEVICE if flow.can_self_pair() else NEEDS_PAIRING_FILE % ashell.ios_text()


class NotPairedYet(Exception):
    pass


def _bounded(f, secs, why):
    """f() on a thread of its own, at most `secs` seconds: after a-Shell was
    in the background, a tunnel iOS took away may never answer."""
    out = {}

    def run():
        try:
            out["value"] = f()
        except BaseException as e:
            out["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(secs)
    if t.is_alive():
        raise session_mod.NoRoute(why)
    if "error" in out:
        raise out["error"]
    return out.get("value")


def certificate_only(team, cert):
    """The certificate alone, as a sign-in to hand over: what SideInstaller
    reads (siboot X's)."""
    try:
        data = p12.pkcs12(cert.der, cert.key, cert.machine_id, "siboot")
    except Exception as e:
        log("handoff: no .p12 for SideInstaller: %s" % e)
        return None
    return handoff.SignIn("", "", team, "", 0, data, cert.machine_id, bytes(16), b"", [])


def jit_requests_of(bundle_id):
    """The kinds of JIT request found in the code of an app siboot installed
    (bundle.jit_requests, read at its first JIT), else none known."""
    e = next((x for x in install.installed() if x.bundle_id == bundle_id), None)
    return e.jit_requests if e is not None else []


def jit_target(name):
    """`siboot openjit APP`: the app named by its bundle id as installed (with
    the team) or as published, in any case, among the apps siboot
    installed; else the id as typed (an app another tool installed).
    (bundle id, name to show)."""
    entries = install.installed()
    want = name.strip().lower()
    e = next((x for x in entries if x.bundle_id.lower() == want), None) or next(
        (x for x in entries if x.original_id.lower() == want), None)
    return (e.bundle_id, e.name) if e else (name.strip(), name.strip())


def words(e):
    """An exception in words for the page; one siboot didn't expect is
    logged with where it happened."""
    known = (Failure, NotPairedYet, gsa.LoginError, portal_mod.PortalError, install.InstallError,
             catalog.CatalogError, session_mod.OpenError, bundle.BundleError, p12.P12Error, jit.JitError,
             services.ServiceError, tcp.TcpError, xpc.XpcError, tls_psk.TlsError, RuntimeError, ValueError, OSError,
             TimeoutError)
    if isinstance(e, known):
        return str(e) or type(e).__name__
    log("crashed:\n%s" % "".join(traceback.format_exception(type(e), e, e.__traceback__)))
    return "siboot failed: %s: %s" % (type(e).__name__, e)


BOOT = os.urandom(6).hex()


def boot_id():
    """This run's id: the page reloads when it changes (a new siboot)."""
    return BOOT


def _text(d, k):
    v = d.get(k) if isinstance(d, dict) else None
    return v if isinstance(v, str) else ""


def display_name(d):
    """An installed app's name as its Home Screen shows it."""
    return _text(d, "CFBundleDisplayName") or _text(d, "CFBundleName") or _text(d, "CFBundleIdentifier")


def steps_for(build):
    name = catalog.SHORT[build]
    titles = {"network": "Check the connection", "pair": "Get pairing file", "connect": "Open the device link",
              "signin": "Sign in to Apple ID", "download": "Use your imported IPA" if build == catalog.CUSTOM
              else "Download %s" % name, "sign": "Sign the app",
              "install": "Install it" if build == catalog.CUSTOM else "Install %s" % name, "finish": "Finish setup"}
    return [{"key": k, "title": titles[k], "state": PENDING} for k in STEPS]


def sign_failure(e):
    """A signing failure, with SideInstaller's guide for it when there's one."""
    if isinstance(e, portal_mod.Lost):
        return Failure(e.words(" while signing the app"))
    m = str(e).lower()
    if "app id" in m and ("all 10" in m or "no app id left" in m):
        guide = {"title": "Out of App IDs", "action": None, "steps": [
            "A free Apple ID gets 10 App IDs a week, one per app.", "Wait for one to expire, or use another Apple ID."]}
    elif "1102" in m:
        guide = {"title": "Apple won't sign for this Apple ID", "action": None, "steps": [
            "Apple's developer services aren't available to this Apple ID.", "Use another Apple ID."]}
    elif "2160" in m:
        guide = {"title": "Verify the Apple ID's email", "action": None, "steps": [
            "Verify your email at account.apple.com.", "Then install again."]}
    elif "register this iphone" in m or "8220" in m:
        guide = {"title": "Apple wouldn't register this iPhone", "action": None, "steps": [
            "A team can register 100 devices a year.", "Try again later, or use another Apple ID."]}
    else:
        guide = None
    return Failure(str(e), guide)


def day(unix):
    return time.strftime("%Y-%m-%d", time.gmtime(unix))


def saved_team():
    """The team saved for the signed-in Apple ID: (id, name, free or None)."""
    lines = [l.strip() for l in state.read_text("team").splitlines()]
    if not lines or not lines[0]:
        return None
    kind = lines[2] if len(lines) > 2 else ""
    return lines[0], lines[1] if len(lines) > 1 else "", True if kind == "free" else False if kind == "paid" else None


def sources_updates(listed, entries):
    """Updates the sources offer for apps siboot installed, on this iPhone's
    iOS. `listed`: sources.shown's."""
    out = []
    for e in entries:
        app = next((a for a in listed if a["bundle_id"] == e.original_id), None)
        newest = next((v for v in app["versions"] if not v["channel"] and not v["why"]), None) if app else None
        if newest is None:
            continue
        have, offered = catalog.version_numbers(e.version), catalog.version_numbers(newest["version"])
        if offered and offered > have:
            out.append({"bundle_id": e.bundle_id, "key": app["key"], "name": app["name"],
                        "version": newest["version"], "url": newest["url"]})
    return out


def percent_encode(text):
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    return "".join(chr(b) if chr(b) in safe else "%%%02X" % b for b in text.encode())


def livecontainer_certificate_url(data, password):
    """LiveContainer's certificate import (its `livecontainer://certificate`
    link, SideStore's export callback): the .p12 and its password, which it
    keeps for its JIT-less mode."""
    return "livecontainer://certificate?cert=%s&password=%s" % (percent_encode(base64.b64encode(data).decode()),
                                                                percent_encode(password))


class App:
    def __init__(self):
        self.lock = threading.RLock()
        self.busy_lock = threading.Lock()
        self.session_lock = threading.Lock()
        self.apple_lock = threading.Lock()
        self.session = None
        self.apple_pair = None      # (GrandSlam, Account)
        self.answers = {}           # question id -> [Event, answer]
        self.job = 0                # which install or task runs: a cancelled one ends without a word
        self.current = None         # its Cancel (an Event), which its thread also has in `local`
        self.worker = None          # its thread's id: a Cancel ends the download it reads (http.hang_up)
        self.local = threading.local()
        self.hidden_at = 0.0        # when the page last went hidden (wall time): another app came in front
        self.on_updated = None      # set by main: siboot starts again into a new build
        self.headless = False       # `siboot refresh` / `openjit` with no page to answer on (main)
        self.facts = None           # the iPhone's model and iOS (RSD's ProductType, OSVersion), once connected
        self.listed = None          # `listing`'s last answer, and what it was made from
        self.mobile = mobiledata.Mode(self, Cancelled)
        self.developer = devportal.Developer(self)
        self.i = {
            "device": unpaired_device(),
            "mobile": {"on": False, "connecting": False, "note": False},
            "account": {"email": "", "team": "", "team_name": "", "free": None},
            "choice": None, "custom": None, "run": self._run(catalog.SIDEINSTALLER), "task": None,
            "question": None, "next_id": 0, "pairing": None, "versions": None, "madeira_stable": None,
            "apps": None, "certs": None, "targets": None, "app_ids": None, "jit_apps": None, "jit_txm": False,
            "lc_apps": None, "portal": None,
            "catalog": sources.cached_catalog(), "sources": sources.sources(), "refreshing": False,
        }
        record = flow.load_record()
        if record is not None:
            self.i["device"].update(paired=True, udid=record.peer.udid, name=record.peer.name,
                                    model=record.peer.model, imported=record.imported or "", **ways_of(record))
        account = gsa.Account.load()
        if account is not None:
            self.i["account"]["email"] = account.email
        team = saved_team()
        if team:
            self.i["account"].update(team=team[0], team_name=team[1], free=team[2])
        try:
            os.remove(install.signed_path())
        except OSError:
            pass

    @staticmethod
    def _run(build):
        return {"build": "", "name": "", "running": False, "steps": steps_for(build), "status": "",
                "progress": None, "error": "", "guide": None, "done": None}

    # ------------------------------------------------------------ the page

    def this_ios(self):
        """(this iPhone's iOS, whether only its first number is sure): whole
        once siboot has connected to it, else as the kernel tells it."""
        with self.lock:
            ios = self.i["device"]["ios"]
        return (ios, False) if ios else (ashell.ios_text(), True)

    def listing(self):
        """(the sources' apps as the page lists them, a number for them): made
        again once they were fetched again or this iPhone's iOS is known."""
        with self.lock:
            apps, ios = self.i["catalog"], self.this_ios()
            if self.listed is None or self.listed[0] is not apps or self.listed[1] != ios:
                self.listed = apps, ios, sources.shown(apps, *ios), self.listed[3] + 1 if self.listed else 1
            return self.listed[2], self.listed[3]

    def snapshot(self):
        entries = install.installed()
        downloads = [{"file": os.path.basename(p), "name": k.get("name") or catalog.NAMES[k["build"]],
                      "channel": k.get("channel"),
                      "version": k.get("version"), "size": k.get("size")} for p, k in catalog.all_kept()]
        with self.lock:
            i = self.i
            choice = i["choice"] or {"build": catalog.SIDEINSTALLER, "channel": catalog.STABLE, "version": None}
            builds = [{"key": b, "name": catalog.NAMES[b], "short": catalog.SHORT[b],
                       "channels": catalog.channels(b, i["madeira_stable"] is True)} for b in catalog.ALL]
            versions = None
            if i["versions"] is not None:
                key, listed = i["versions"]
                versions = {"key": key, "list": [r.json() for r in listed]} if isinstance(listed, list) else \
                    {"key": key, "error": listed}
            apps, apps_at = self.listing()
            return {
                "version": VERSION, "app_name": ashell.app_name(), "boot": boot_id(), "device": dict(i["device"]),
                "account": dict(i["account"]),
                "choice": dict(choice, version=choice["version"].json() if choice["version"] else None),
                "builds": builds, "custom": i["custom"], "run": i["run"], "task": i["task"],
                "question": i["question"], "pairing": i["pairing"], "versions": versions, "apps": i["apps"],
                "certs": i["certs"], "targets": i["targets"], "app_ids": i["app_ids"], "portal": i["portal"],
                "jit_apps": i["jit_apps"],
                "jit_txm": i["jit_txm"], "lc_apps": i["lc_apps"], "settings": state.settings(),
                "sources": i["sources"], "suggested": sources.suggested(i["sources"]), "catalog": apps,
                "catalog_at": apps_at, "refreshing": i["refreshing"], "updates": sources_updates(apps, entries),
                "installed": [e.json() for e in entries], "downloads": downloads,
                "anisette": anisette.chosen() or "", "anisette_servers": anisette.SERVERS,
                "anisette_fields": {k: [h, anisette.OWN.get(k, "")] for k, h in anisette.CLIENT_FIELDS.items()},
                "mobile": dict(i["mobile"]), "loopback": loopback.info(),
                "self_pair": flow.can_self_pair(), "this_ios": ashell.ios_text(),
            }

    # ------------------------------------------------------------ popups

    def ask(self, kind, title, message="", options=(), steps=(), notes=(), button="", email="", **extra):
        """Shows a popup and waits for its answer (None: closed or cancelled,
        and in a page's own load, which asks for nothing). `extra`: more for
        the page to draw it with."""
        if getattr(self.local, "quiet", False):
            log("page: not asked in its own load: %s" % title)
            return None
        event = threading.Event()
        with self.lock:
            if self.stopped():
                return None
            self.i["next_id"] += 1
            qid = self.i["next_id"]
            self.answers[qid] = [event, None]
            self.i["question"] = dict({"id": qid, "kind": kind, "title": title, "message": message,
                                       "options": list(options), "steps": list(steps), "notes": list(notes),
                                       "button": button, "email": email}, **extra)
        event.wait()
        with self.lock:
            answer = self.answers.pop(qid, [None, None])[1]
            if self.i["question"] and self.i["question"]["id"] == qid:
                self.i["question"] = None
        return answer

    def hold(self, fields, poll, cancelled, every=0.4):
        """Shows a popup `fields` (a question of kind "mobile" unless they
        say) until `poll()` says True: it closes by itself, as the user does
        what it says. A string `poll()` says is what it still waits for,
        shown under it; a dict, fields that change. AGAIN when its Try again
        was tapped. Its Cancel (or the run's or the task's) raises
        Cancelled(`cancelled`). Meanwhile an install's step under way shows
        as waiting for the user."""
        event = threading.Event()
        with self.lock:
            if self.stopped():
                raise Cancelled(cancelled)
            self.i["next_id"] += 1
            qid = self.i["next_id"]
            self.answers[qid] = [event, None]
            self.i["question"] = dict({"id": qid, "kind": "mobile", "title": "", "message": "", "options": [],
                                       "steps": [], "notes": [], "button": "", "email": "", "waiting": None},
                                      **fields)
        self._step_waits(True)
        try:
            while True:
                now = poll()
                if now is True:
                    return True
                with self.lock:
                    q = self.i["question"]
                    if q and q["id"] == qid:
                        q.update(now if isinstance(now, dict) else {"waiting": now})
                if event.wait(every) or self.stopped():
                    with self.lock:
                        said = self.answers.get(qid, [None, None])[1]
                    if said == AGAIN and not self.stopped():
                        return AGAIN
                    raise Cancelled(cancelled)
        finally:
            with self.lock:
                self.answers.pop(qid, None)
                if self.i["question"] and self.i["question"]["id"] == qid:
                    self.i["question"] = None
            self._step_waits(False)

    def _step_waits(self, waits):
        """The install's step under way, shown as waiting for the user while a
        popup asks for something, and under way again after it."""
        was, now = (ACTIVE, WAITING) if waits else (WAITING, ACTIVE)
        with self.lock:
            if self.i["run"]["running"]:
                for s in self.i["run"]["steps"]:
                    if s["state"] == was:
                        s["state"] = now

    def answer(self, qid, value):
        with self.lock:
            slot = self.answers.get(qid)
            if slot is None:
                return False
            slot[1] = value
            slot[0].set()
            return True

    def _close_questions(self):
        """Every waiting popup answered with None (a cancel)."""
        with self.lock:
            for slot in self.answers.values():
                slot[1] = None
                slot[0].set()
            self.i["question"] = None

    def choose(self, title, message, options):
        v = self.ask("choice", title, message, options)
        return v if isinstance(v, str) else None

    def confirm(self, title, message, button):
        return self.ask("confirm", title, message, button=button) is True

    def guide(self, title, steps, notes, button):
        return self.ask("guide", title, steps=steps, notes=notes, button=button) is True

    # ------------------------------------------------------------ tasks

    def busy(self):
        if self.busy_lock.acquire(blocking=False):
            self.busy_lock.release()
            return False
        return True

    def working(self):
        """Whether an install or a task is under way. A cancelled one isn't,
        though its thread may still wait for an answer; what that brings is
        dropped (`_keep`)."""
        with self.lock:
            t = self.i["task"]
            return self.i["run"]["running"] or bool(t and t["running"])

    def note_failure(self, tool, title, error):
        """A tool's failure that came without a task to show it in (SideStore's
        answer while siboot was busy): shown unless a task is running."""
        log("%s: %s" % (tool, error))
        with self.lock:
            if not (self.i["task"] and self.i["task"]["running"]):
                self.i["task"] = {"tool": tool, "title": title, "status": "", "progress": None, "running": False,
                                  "error": error, "result": ""}

    def stopped(self):
        """Whether the install or task of this thread was cancelled."""
        cancel = getattr(self.local, "cancel", None)
        return cancel is not None and cancel.is_set()

    def check_cancel(self):
        if self.stopped():
            raise Cancelled("Cancelled.")

    def _keep(self, **read):
        """Shows what a task read, unless it was cancelled: its Apple ID may
        be signed out by now, or the pairing forgotten."""
        with self.lock:
            self.check_cancel()
            self.i.update(read)

    def show(self, text):
        """The run's or task's status line, whatever happened to it."""
        with self.lock:
            if self.i["run"]["running"]:
                self.i["run"].update(status=text, progress=None)
            elif self.i["task"] is not None:
                self.i["task"].update(status=text, progress=None)

    def status(self, text):
        """The status line; a cancelled run's or task's thread stops here."""
        self.check_cancel()
        self.show(text)

    def progress(self, text, pct=None):
        """The status line, with how far it is in percent (None: not known)."""
        self.check_cancel()
        pct = None if pct is None else min(int(pct), 100)
        with self.lock:
            if self.i["run"]["running"]:
                self.i["run"].update(status=text, progress=pct)
            elif self.i["task"] is not None:
                self.i["task"].update(status=text, progress=pct)

    def downloading(self, what=""):
        """How far a download is (catalog.fetch), on the status line."""
        return lambda done, total: self.progress("Downloading %s%s" % (what, catalog.amount(done, total)),
                                                 done * 100 // total if total > 0 else None)

    def _start(self):
        """Takes the busy lock for a new install or task: (its number, its
        Cancel), or None while another runs."""
        if not self.busy_lock.acquire(blocking=False):
            return None
        with self.lock:
            self.job += 1
            self.current, self.worker = threading.Event(), None
            return self.job, self.current

    def _stop(self):
        """Tells the install or task under way to stop, and ends the download
        it's reading."""
        if self.current is not None:
            self.current.set()
            http.hang_up(self.worker)

    def spawn_task(self, tool, title, job, quiet=False, alone=False):
        """Runs `job(app)` as the one tool task; its message or error ends it.
        False when siboot is busy. `quiet`: the page's own load as a tool's
        page opens. Nobody asked for it, so it asks for nothing (a password,
        Mobile Data Mode), and when it fails only the log says so: the page
        keeps its button to load the list (SideInstaller 2.7.0). `alone`: a
        Shortcut's, with no one at the page: it asks for no connection."""
        started_job = self._start()
        if started_job is None:
            return False
        number, cancel = started_job
        with self.lock:
            self.i["task"] = {"tool": tool, "title": title, "status": "", "progress": None, "running": True,
                              "error": "", "result": ""}

        def run():
            started = time.time()
            self.local.cancel, self.worker = cancel, threading.get_ident()
            self.local.quiet = quiet
            mobile = self.mobile.begin(title, quiet, alone=alone)
            try:
                log("task: %s" % title)
                result, error = self._call(job)
                self.mobile.finish(mobile)
                hold = held.last()
                if error and hold and hold.at > started:
                    error = "%s iOS stopped %s for %d s meanwhile. %s" % (error, ashell.app_name(), hold.secs, held.WHY)
                with self.lock:
                    if self.job != number or cancel.is_set():
                        log("task: ended after its cancel: %s" % title)
                        return
                    if error and quiet:
                        log("task: not run on mobile data: %s" % title if mobile.skipped else
                            "task: failed, and nobody asked for it: %s" % error)
                        self.i["task"] = None
                        return
                    t = self.i["task"] or {}
                    t.update(running=False, progress=None)
                    if error is None:
                        log("task: done: %s" % (result or ""))
                        t["result"] = result or ""
                    else:
                        log("task: failed: %s" % error)
                        t["error"] = error
                    self.i["task"] = t
            finally:
                self.busy_lock.release()

        threading.Thread(target=run, daemon=True, name="task").start()
        return True

    def _call(self, job):
        """(result, None) or (None, error in words)."""
        try:
            return job(self), None
        except Exception as e:
            return None, words(e)

    def cancel_task(self):
        """Stops the tool task that runs (a pairing waiting for Settings, JIT
        serving an app, a download), as Cancel stops an install."""
        with self.lock:
            t = self.i["task"]
            if t and t["running"]:
                log("task: cancelled: %s" % t["title"])
                t.update(running=False, progress=None, error="Cancelled.")
                self._stop()
            if not self.i["run"]["running"]:
                self.i["pairing"] = None
        if not self.i["run"]["running"]:
            self._close_questions()

    def dismiss(self):
        with self.lock:
            if self.i["task"] and not self.i["task"]["running"]:
                self.i["task"] = None

    # ------------------------------------------------------------ the device

    def check_network(self, backup=False):
        """The header's dot: how this iPhone is reached (`reach_of`), looked at
        in the background, unless an install or a task is using it. While
        it's reached with no VPN the loopback isn't asked about, unless
        `backup` (its own steps are open): each miss takes a second or more
        and is logged."""
        if self.busy():
            return

        def look():
            if backup or not self.direct_ready():
                self.note_route(session_mod.route())

        threading.Thread(target=look, daemon=True, name="route").start()

    def direct_ready(self):
        """Whether this iPhone is reached with no VPN as things are, kept for
        the page when it is."""
        with self.lock:
            opens = self.i["device"]["direct"]
        ways = session_mod.direct_endpoints() if opens else []
        if not ways or session_mod.direct_failed(ways):
            return False
        with self.lock:
            self.i["device"].update(reach=DIRECT, mobile=False)
        return True

    def note_route(self, why):
        """What a route check found, for the header and Tools: whether the
        loopback answers, and through which app (`via`). It answers on
        mobile data too, where only Mobile Data Mode opens a tunnel (not
        through WireGuard, which stops in Airplane Mode)."""
        up = why in (None, session_mod.MOBILE_DATA, session_mod.MOBILE_DATA_WIREGUARD)
        via = session_mod.loopback_kind() if up and not session_mod.override_endpoint() else None
        with self.lock:
            self.i["device"].update(vpn=up, via=via, mobile=why == session_mod.MOBILE_DATA)
        self.note_reach(why in (None, session_mod.MOBILE_DATA))
        return why

    def note_reach(self, carries):
        """Keeps how this iPhone is reached now, for the page (`reach_of`).
        `carries`: whether the loopback is on and carries a tunnel here."""
        with self.lock:
            opens, backup = self.i["device"]["direct"], self.i["device"]["backup"]
        ways = session_mod.direct_endpoints() if opens else []
        links = netinfo.links()
        reach = reach_of(bool(ways), session_mod.direct_failed(ways), carries and backup,
                         links.wifi or not links.known, opens)
        with self.lock:
            self.i["device"]["reach"] = reach
        return reach

    def backup_on(self, tries=1):
        """Whether the loopback is on and carries a tunnel here: not through
        WireGuard on mobile data alone, where iOS refuses the dial and
        Mobile Data Mode can't help (SideInstaller's backupWorksHere)."""
        if session_mod.override_endpoint():
            return True
        if not session_mod.vpn_up(tries=tries, quiet=True):
            return False
        return not (netinfo.links().mobile_only and session_mod.loopback_kind() == session_mod.WIREGUARD)

    def check_route(self):
        why = self.note_route(session_mod.route())
        if why:
            raise session_mod.NoRoute(why)

    def check_loopback(self):
        """Turn on Loopback's Check again: one quick try, then the whole
        route check when it answers. Why not, or None."""
        if not session_mod.override_endpoint() and not session_mod.vpn_up(tries=1, quiet=True):
            return self.note_route(session_mod.not_up_why())
        return self.note_route(session_mod.route())

    def snapshot_device(self):
        with self.lock:
            return dict(self.i["device"])

    def wait_for_loopback(self, cancelled):
        """The Turn on Loopback popup (WireGuard) until the
        loopback answers: it closes by itself once the user turned it on and
        came back. Under it, what it still waits for. Its Cancel raises
        Cancelled(`cancelled`)."""
        log("device: Loopback isn't on; showing how to turn it on")
        started = time.monotonic()

        def poll():
            if session_mod.vpn_up(tries=1, quiet=True):
                log("device: Loopback answers, after %.0f s (%s)" % (time.monotonic() - started,
                                                                     session_mod.loopback_kind() or "an app siboot can't tell"))
                return True
            why = session_mod.not_up_why()
            return WAITING_LOOPBACK if why == session_mod.NO_VPN else why

        self.hold(dict(kind="loopback", title="Turn on Loopback"), poll, cancelled)

    def wait_for_way(self, record, tried):
        """With a pairing file that needs no VPN, once no tunnel opened from
        `tried` (or there was nowhere to dial) and the backup connection isn't
        on: a popup says what to turn on, another network first, and closes
        by itself as soon as there's something new to try: an address siboot
        didn't just dial, or the backup. Its Try again dials the same ones.
        The addresses to dial then, [] when it's the backup that came on.
        Where nothing can be asked (a page's own load, `siboot refresh`
        without the page), NoRoute says it."""
        backup = flow.backup_opens(record)
        reach = self.note_reach(False)
        if not self.mobile.can_ask():
            raise session_mod.NoRoute(session_mod.NO_NETWORK if reach == NETWORK else
                                      session_mod.NOT_REACHED_BACKUP if backup else session_mod.NOT_REACHED)
        log("device: %s; waiting for %s%s" % (
            "nothing to connect over (%s)" % netinfo.links().summary() if reach == NETWORK
            else "no connection opened with no VPN here",
            "Wi-Fi or Personal Hotspot" if reach == NETWORK else "another network",
            ", or for the backup connection" if backup else ""))
        started, found, bare = time.monotonic(), [], [None]

        def poll():
            now, waited = session_mod.direct_endpoints(), time.monotonic() - started
            new = [w for w in now if w not in tried]
            if new:
                log("device: on %s after %.0f s" % (netinfo.network_name(new[0].iface), waited))
                found.extend(new + [w for w in now if w in tried])
                return True
            if backup and self.backup_on():
                log("device: the backup connection is on after %.0f s" % waited)
                return True
            stage = FAILED_HERE if tried else NETWORK
            if not tried and not now and netinfo.links().wifi:
                # Joined, with no IPv4 address yet: a moment for one, then only the backup is left.
                bare[0] = bare[0] or time.monotonic()
                stage = FAILED_HERE if time.monotonic() - bare[0] > 8 or reach == FAILED_HERE else NETWORK
            said = WAITING_NETWORK if not now else WAITING_BACKUP if backup else WAITING_OTHER
            if backup and session_mod.not_up_why() == session_mod.WIREGUARD_TAKEN:
                said = session_mod.WIREGUARD_TAKEN
            return {"stage": stage, "waiting": said}

        again = self.hold(dict(kind="connection", stage=NETWORK if reach == NETWORK else FAILED_HERE, backup=backup),
                          poll, self.mobile.action().cancelled)
        return session_mod.direct_endpoints() if again == AGAIN else found

    def ensure_loopback(self):
        """Before a new tunnel, in what the user started: the Turn on
        Loopback popup while the loopback doesn't answer. A Shortcut's task
        gives it a few seconds instead (`_alone_waits`). Elsewhere (a page's
        own load, `siboot refresh` typed without the page) the route check
        says so at once."""
        if session_mod.override_endpoint() or self._alone_waits() is not None:
            return
        if not self.mobile.can_ask() or session_mod.vpn_up():
            return
        self.wait_for_loopback(self.mobile.action().cancelled)

    def _alone_waits(self):
        """A few seconds for the loopback in a Shortcut's task: its Set VPN
        turned it on just before. Whether it's on; None in any other task."""
        action = self.mobile.action()
        if action is None or not action.alone:
            return None
        until = time.monotonic() + SHORTCUT_LOOPBACK_WAIT
        while not session_mod.vpn_up(tries=1, quiet=True):
            if time.monotonic() >= until:
                return False
            self.status("Waiting for Loopback")
            time.sleep(0.5)
        return True

    def device(self):
        """A live session (reused while it answers), or why there's none. On
        mobile data alone, a new one asks for Mobile Data Mode first."""
        with self.session_lock:
            s = self.session
            kept = False
            if s is not None:
                try:
                    dm = _bounded(lambda: services.developer_mode(s), 10, session_mod.NO_ROUTE)
                    with self.lock:
                        self.i["device"]["devmode"] = dm
                    return s
                except Exception:
                    log("device: the kept tunnel doesn't answer; opening a new one")
                    s.close()
                    self.session = None
                    kept = True
            record = flow.load_record()
            if record is None:
                raise NotPairedYet(not_paired())
            s = self._dial(record, kept)
            try:
                values = services.device_values(s)
            except Exception:
                values = {}
            try:
                dm = services.developer_mode(s)
            except Exception:
                dm = None

            def field(k, rsd):
                for v in (values.get(k), s.properties.get(rsd)):
                    if isinstance(v, str) and v:
                        return v
                return ""

            with self.lock:
                d = self.i["device"]
                d.update(devmode=dm, paired=True, udid=field("UniqueDeviceID", "UniqueDeviceID") or s.udid,
                         name=field("DeviceName", "DeviceName") or record.peer.name,
                         model=field("ProductType", "ProductType") or record.peer.model,
                         ios=field("ProductVersion", "OSVersion"), imported=record.imported or "",
                         **ways_of(record))
            # What JIT's choice needs (TXM or not): the model and iOS, as RSD says them.
            self.facts = {k: s.properties.get(k) for k in ("ProductType", "OSVersion")}
            self.session = s
            return s

    def _dial(self, record, kept=False):
        """A new tunnel. With a pairing file that holds a lockdown record it
        opens with no VPN, on Wi-Fi or Personal Hotspot (`_open_direct`), and
        the loopback is only the backup, where it takes the file: used when
        that doesn't open, and first where it didn't the last time. While
        neither is there, a popup asks for one (`wait_for_way`). Any other
        file opens it through the loopback alone (`_dial_loopback`). The
        order SideInstaller goes by (DeviceConnection.connect). A JIT
        session's own tunnel is dialled the same way (jit.enable). `kept`:
        the tunnel siboot kept has closed."""
        if not flow.opens_directly(record) or session_mod.override_endpoint():
            return self._dial_loopback(record, kept)
        backup, ways, said = flow.backup_opens(record), session_mod.direct_endpoints(), None
        if backup and session_mod.direct_failed(ways) and self.backup_on():
            log("device: no connection opened with no VPN on this network before, and the backup connection is on: "
                "using that first")
            try:
                return self._dial_loopback(record, kept)
            except session_mod.OpenError as e:
                log("device: the backup connection didn't open (%s); trying with no VPN" % e)
                said = e
        while True:
            try:
                s = self._open_direct(record, ways)
            except session_mod.NotPaired:
                if record.host is None:
                    raise
                log("device: lockdownd doesn't know this file's lockdown record; trying its RemotePairing one, "
                    "through Loopback")
                return self._dial_loopback(record, kept)
            if s is not None:
                return s
            if said is not None:
                raise said
            if backup and (self.backup_on(tries=2) or (self._alone_waits() and self.backup_on())):
                log("device: using the backup connection")
                return self._dial_loopback(record, kept)
            ways = self.wait_for_way(record, ways)

    def _open_direct(self, record, ways):
        """A tunnel with no VPN: this iPhone's own lockdownd at each of its
        addresses `ways` in turn. None when it opens at none of them (kept,
        for what's dialled first the next time and what the page says).
        Raises NotPaired when lockdownd doesn't know the file's record:
        another network wouldn't change that."""
        for way in ways:
            self.check_cancel()
            network = netinfo.network_name(way.iface)
            try:
                s = _bounded(lambda way=way: session_mod.Session(record, way), DIRECT_BOUND, "no answer")
            except session_mod.NotPaired:
                raise
            except session_mod.OpenError as e:
                log("device: no connection over %s (%s) with no VPN: %s" % (network, way.iface, e))
                continue
            session_mod.direct_ended(True)
            self.mobile.leave("Connected over %s with no VPN" % network)
            with self.lock:
                self.i["device"].update(reach=DIRECT, mobile=False)
            return s
        if ways:
            session_mod.direct_ended(False, ways)
        return None

    def _dial_loopback(self, record, kept=False):
        """A new tunnel through the loopback, turned on first
        (`ensure_loopback`), and through Mobile Data Mode on mobile data
        alone: it asks for Airplane Mode first (`mobile.prepare`), and once
        more when mobile data came back between the route check and the dial.
        `kept`: the tunnel kept from Airplane Mode has closed."""
        for attempt in (1, 2):
            self.ensure_loopback()
            self.mobile.prepare(again=kept and attempt == 1 and self.mobile.on)
            try:
                self.check_route()
                s = self._open_session(record)
            except session_mod.RefusedOnMobileData:
                # Mobile data came back between the check and the dial.
                self.mobile.dial_ended(False)
                if attempt == 2 or not self.mobile.on or not self.mobile.can_ask():
                    raise
                log("Mobile Data Mode: the dial was refused on mobile data; asking for Airplane Mode again")
                continue
            except BaseException:
                self.mobile.dial_ended(False)
                raise
            self.mobile.dial_ended(True)
            break
        return s

    def _open_session(self, record):
        """A new tunnel through the loopback. Looking for the pairing service can take
        a minute or more (session.endpoint: the saved port, 49152, mDNS, then
        every dynamic port): the install or task shows how far, and can be
        cancelled, so that isn't bounded; the tunnel then has 45 s. A bound
        on both said to join Wi-Fi when the search ran long (siboot X)."""
        def searching(pct):
            self.progress(session_mod.SEARCHING % pct, pct)

        # An imported file may open two ways (flow.routes): the likeliest
        # first, then the other; what the first said is what's reported,
        # unless the loopback itself doesn't carry it (NoRoute), which the
        # other wouldn't change.
        ways = flow.routes(record)
        first = None
        for at, way in enumerate(ways):
            where = session_mod.lockdown_endpoint() if way == flow.LOCKDOWN else session_mod.endpoint(searching)
            try:
                return _bounded(lambda: session_mod.Session(record, where), 45, session_mod.NO_ANSWER)
            except session_mod.NoRoute:
                raise
            except session_mod.OpenError as e:
                first = first or e
                if at + 1 < len(ways):
                    log("device: the %s route didn't open (%s); trying %s" % (way, e, ways[at + 1]))
        raise first or session_mod.OpenError("this pairing file holds no record siboot can use")

    def drop_session(self):
        with self.session_lock:
            if self.session is not None:
                self.session.close()
            self.session = None

    def device_for_tool(self):
        """The device for a tool: a pairing is needed already."""
        try:
            return self.device()
        except session_mod.NotPaired:
            record = flow.load_record()
            raise Failure(IMPORTED_REFUSED % record.imported if record is not None and record.imported else
                          not_paired())

    def pairing_network(self):
        """Pairing needs Wi-Fi, mobile data or not: siboot announces itself to
        Settings at the Wi-Fi address. A stand-in iPhone (SIBOOT_DEVICE)
        passes, as it passes the route check."""
        if session_mod.override_endpoint():
            return
        links = netinfo.links()
        if links.known and not links.wifi:
            log("pairing: not on Wi-Fi (%s)" % links.summary())
            raise Failure(PAIRING_NEEDS_WIFI, {"title": "Pairing needs Wi-Fi", "action": None, "steps": [
                "Join Wi-Fi and keep Loopback on.", "Try again. siboot pairs this iPhone once; after that, "
                "Mobile Data Mode (beta) works on mobile data."]})

    def pair_now(self):
        """A new pairing: announced to Settings, the code shown when it asks
        (on the page, and in the Picture in Picture that keeps a-Shell
        running behind Settings). Below iOS 27 Settings has no Pair with
        siboot: a pairing file is imported instead."""
        if not flow.can_self_pair():
            raise Failure(NEEDS_PAIRING_FILE % ashell.ios_text(), IMPORT_GUIDE)
        self.pairing_network()
        go = self.ask("pairing", "Pair this iPhone", button="Start pairing", steps=[
            "Tap Start pairing, then open Settings › Privacy & Security › Developer Mode.",
            "Tap Pair with siboot at the bottom.",
            "Enter your passcode, then siboot's code.",
            "Come back to %s." % ashell.app_name()], notes=[
            "No Developer Mode in Settings? It appears once pairing starts.",
            "A Picture in Picture keeps siboot running while you're in Settings, and shows the code."]) is True
        if not go:
            raise Cancelled("Pairing cancelled.")

        def on_event(kind, value):
            # Called from the announcer's threads: shown, never raised from.
            if kind == "waiting":
                with self.lock:
                    self.i["pairing"] = {"code": None}
                self.show("Waiting for Settings")
            elif kind == "code":
                code, attempt = value
                with self.lock:
                    self.i["pairing"] = {"code": code}
                self.show("Enter the new code in Settings" if attempt > 1 else "Enter the code in Settings")
            elif kind == "wrong":
                with self.lock:
                    self.i["pairing"] = {"code": None, "left": value}
                self.show("That code didn't match")
            elif kind == "suspended":
                # The Picture in Picture was closed (or never played): the page says why Settings showed nothing.
                with self.lock:
                    if self.i["pairing"] is not None:
                        self.i["pairing"] = dict(self.i["pairing"], stopped=value)
            elif kind == "paired":
                self.show("Paired with %s" % value)

        try:
            record = flow.run(on_event, getattr(self.local, "cancel", None))
        except flow.Failed as e:
            raise Cancelled(str(e)) if str(e) == flow.CANCELLED else Failure(str(e))
        finally:
            with self.lock:
                self.i["pairing"] = None
        self.drop_session()
        with self.lock:
            self.i["device"].update(paired=True, udid=record.peer.udid, name=record.peer.name,
                                    model=record.peer.model, imported="", **ways_of(record))
            self.i["targets"] = None
        return record

    # ------------------------------------------------------------ Apple

    def apple(self):
        """The signed-in Apple ID: kept while its token lasts, the saved one
        renewed without a password, else a sign-in popup."""
        self.mobile.require_internet("apple")
        with self.apple_lock:
            if self.apple_pair and self.apple_pair[1].token_fresh():
                return self.apple_pair
            saved = gsa.Account.load()
            if saved is not None:
                self.status("Signing in with the saved sign-in")
                try:
                    return self._signed_in(gsa.resume(self._save_account))
                except (gsa.Offline, gsa.Unreachable, Cancelled):
                    raise           # a password wouldn't get there either
                except Exception as e:
                    log("apple: the saved sign-in didn't work (%s); asking for the password" % e)
            answer = self.ask("signin", "Sign in with your Apple ID", "Your password goes only to Apple and is "
                              "never saved.", email=saved.email if saved else "")
            if not isinstance(answer, dict):
                raise Cancelled("Sign-in cancelled.")
            email = str(answer.get("email") or "").strip().lower()
            password = str(answer.get("password") or "")
            if not email or not password:
                raise Cancelled("Sign-in cancelled.")

            def ask_code(prompt):
                v = self.ask("code", "Verification code", prompt.message,
                             ["%s\t%s" % (value, label) for value, label in prompt.options])
                return v if isinstance(v, str) else None

            try:
                gs, account = gsa.login(email, password, ask_code, self.status, sources.client())
            except gsa.Cancelled:
                raise Cancelled("Sign-in cancelled.")
            try:
                self._save_account(account)
            except OSError as e:
                raise Failure("Signed in, but the sign-in couldn't be kept: %s" % e)
            return self._signed_in((gs, account))

    def _save_account(self, account):
        """Saves a sign-in, unless it was cancelled meanwhile: its Apple ID
        may be signed out by now, and would be back."""
        with self.lock:
            self.check_cancel()
            account.save()

    def _signed_in(self, pair):
        with self.lock:
            self.check_cancel()
            self.apple_pair = pair
            self.i["account"]["email"] = pair[1].email
        return pair

    def portal(self, apple):
        return portal_mod.Portal(apple[0], apple[1])

    def team(self, apple):
        """The team that signs: saved, or asked once when Apple lists several."""
        saved = saved_team()
        if saved and saved[2] is not None:
            return portal_mod.Team(saved[0], saved[1], "", saved[2])
        self.status("Reading your developer teams")
        teams = self.portal(apple).teams()
        if not teams:
            raise Failure("This Apple ID has no developer team.")
        team = teams[0]
        if len(teams) > 1:
            labels = ["%s · %s (%s)" % ("Free" if t.free else "Paid", t.name, t.id) for t in teams]
            pick = self.choose("Which team signs?", "Free teams' apps last 7 days, paid teams' a year.", labels)
            if pick not in labels:
                raise Cancelled("Cancelled.")
            team = teams[labels.index(pick)]
        with self.lock:
            self.check_cancel()
            try:
                state.write_private(state.path("team"), "%s\n%s\n%s" % (team.id, team.name,
                                                                       "free" if team.free else "paid"))
            except OSError:
                pass
            self.i["account"].update(team=team.id, team_name=team.name, free=team.free)
        return team

    def sign_in_handoff(self, apple, team, cert):
        """What SideStore and Madeira take over with a sign-in."""
        gs, account = apple
        with gs.anisette_lock:
            a = gs.anisette
            identifier, adi_pb, server = a.keychain_id, a.adi_pb, a.server
        if not adi_pb:
            return None
        servers = anisette.same_kind(server)
        try:
            data = p12.pkcs12(cert.der, cert.key, cert.machine_id, "siboot")
        except Exception as e:
            log("handoff: no .p12 for the sign-in: %s" % e)
            return None
        return handoff.SignIn(account.email, account.adsid, team.id, account.xcode_token,
                              account.xcode_expiry_ms // 1000, data, cert.machine_id, identifier, adi_pb, servers)

    def context(self, apple, team):
        with self.lock:
            udid, name = self.i["device"]["udid"], self.i["device"]["name"] or "iPhone"
        return install.Context(self.portal(apple), team, udid, name, self.choose, self.status, self.progress)

    # ------------------------------------------------------------ Install

    def choose_build(self, build, channel):
        with self.lock:
            offered = catalog.channels(build, self.i["madeira_stable"] is True)
            channel = channel if channel in offered else offered[0]
            self.i["choice"] = {"build": build, "channel": channel, "version": None}
            self.i["versions"] = None
            if not self.i["run"]["running"]:
                self.i["run"] = self._run(build)
        if build == catalog.MADEIRA:
            def ask_github():
                released = catalog.madeira_stable_released()
                with self.lock:
                    self.i["madeira_stable"] = released
            threading.Thread(target=ask_github, daemon=True).start()

    def choose_version(self, index):
        with self.lock:
            picked = None
            if index is not None and self.i["versions"] and isinstance(self.i["versions"][1], list):
                listed = self.i["versions"][1]
                picked = listed[index] if 0 <= index < len(listed) else None
            if self.i["choice"]:
                self.i["choice"]["version"] = picked

    def _choice(self):
        with self.lock:
            return dict(self.i["choice"] or {"build": catalog.SIDEINSTALLER, "channel": catalog.STABLE,
                                             "version": None})

    def load_versions(self):
        c = self._choice()
        with self.lock:
            ios = self.i["device"]["ios"] or "27.0"
            self.i["versions"] = None
        key = "%s|%s" % (c["build"], c["channel"])

        def load():
            try:
                listed = catalog.versions(c["build"], c["channel"], ios)
            except catalog.CatalogError as e:
                listed = str(e)
            with self.lock:
                self.i["versions"] = (key, listed)

        threading.Thread(target=load, daemon=True, name="versions").start()

    def set_custom(self, path):
        """Keeps an IPA as Custom. One that just came in (downloads/Custom.part)
        is read for what it is first, and takes the last import's place only
        when it's an app: anything else leaves that one where it is."""
        arrived = os.path.basename(path) == CUSTOM_PART
        try:
            peek = bundle.peek(path)
            names = bundle.names(path)
        except Exception:
            if arrived:
                os.remove(path)
            raise
        if arrived:
            part, path = path, os.path.join(os.path.dirname(path), "Custom.ipa")
            os.replace(part, path)
        sidestore_inside = any("/Frameworks/SideStoreApp.framework/" in n or "/Frameworks/SideStore.framework/" in n
                               for n in names)
        custom = {"path": path, "name": peek.name, "bundle_id": peek.id, "version": peek.version,
                  "minimum_os": peek.minimum_os,
                  "size": os.path.getsize(path), "recognized": catalog.recognize(peek.id, sidestore_inside)}
        with self.lock:
            self.i["custom"] = custom
            self.i["choice"] = {"build": catalog.CUSTOM, "channel": catalog.STABLE, "version": None}
        return custom

    def _downloaded_custom(self, url, sha256=""):
        """`url` downloaded, checked to be an IPA (and against `sha256` when
        given), and kept as Custom (`set_custom`)."""
        self.mobile.require_internet("download")
        d = catalog.downloads_dir()
        os.makedirs(d, exist_ok=True)
        part = os.path.join(d, CUSTOM_PART)
        _, sha = catalog.fetch(url, part, self.downloading())
        if sha256 and sha256.lower() != sha:
            os.remove(part)
            raise Failure("The download doesn't match its source's checksum.")
        if not catalog.is_zip(part):
            os.remove(part)
            raise Failure("That link isn't an IPA.")
        return self.set_custom(part)

    def custom_from_link(self, url):
        if not url.startswith(("https://", "http://")):
            raise Failure("Paste the IPA's full https:// link.")
        custom = self._downloaded_custom(url)
        return "%s is ready to install." % (custom["name"] or "The IPA")

    def keep_custom(self, prepared):
        """A custom IPA once installed, kept under a name of its own: the next
        one picked would take downloads/Custom.ipa's place, and a refresh that
        signs the app again needs this one. Listed with the other downloads."""
        with self.lock:
            src = self.i["custom"]["path"] if self.i["custom"] else ""
        dest = os.path.join(catalog.downloads_dir(), "Custom (%s).ipa" % prepared.original_id.replace("/", "-"))
        if not src or not os.path.isfile(src):
            return src
        if os.path.abspath(src) != os.path.abspath(dest):
            try:
                os.replace(src, dest)
            except OSError as e:
                log("install: %s stays at %s (%s)" % (prepared.name, src, e))
                return src
            with self.lock:
                if self.i["custom"] and self.i["custom"]["path"] == src:
                    self.i["custom"]["path"] = dest
        catalog.keep_info(dest, {"build": catalog.CUSTOM, "channel": catalog.STABLE, "version": prepared.version,
                                 "key": "", "size": os.path.getsize(dest), "sha256": "", "name": prepared.name})
        return dest

    def set_step(self, key, st):
        with self.lock:
            for s in self.i["run"]["steps"]:
                if s["key"] == key:
                    s["state"] = st

    def start_install(self):
        c = self._choice()
        with self.lock:
            custom = self.i["custom"]
        if c["build"] == catalog.CUSTOM and custom is None:
            raise Failure("Choose an IPA first.")
        started_job = self._start()
        if started_job is None:
            raise Failure(BUSY)
        number, cancel = started_job
        name = custom["name"] if c["build"] == catalog.CUSTOM else catalog.SHORT[c["build"]]
        with self.lock:
            self.i["run"] = dict(self._run(c["build"]), build=c["build"], name=name, running=True)
            self.i["task"] = None

        def run():
            self.local.cancel, self.worker = cancel, threading.get_ident()
            mobile = self.mobile.begin("Install", cancelled="Install cancelled.")
            try:
                try:
                    done, error, guide = self.install_run(c, custom), None, None
                except Failure as e:
                    done, error, guide = None, str(e), e.guide
                except Exception as e:
                    done, error, guide = None, words(e), None
                self.mobile.finish(mobile)
                with self.lock:
                    if self.job != number or cancel.is_set():
                        log("install: ended after its cancel")
                        return
                    r = self.i["run"]
                    r.update(running=False, progress=None)
                    if error is None:
                        log("install: done: %s" % done["title"])
                        r["done"] = done
                    else:
                        log("install: stopped: %s" % error)
                        # A cancel (a popup closed) isn't a failure: the step is left undone.
                        st = PENDING if error.endswith("cancelled.") else FAILED
                        for s in r["steps"]:
                            if s["state"] in (ACTIVE, WAITING):
                                s["state"] = st
                                break
                        r["error"], r["guide"] = error, guide
                    self.i["question"], self.i["pairing"] = None, None
            finally:
                self.busy_lock.release()

        threading.Thread(target=run, daemon=True, name="install").start()

    def cancel_install(self):
        with self.lock:
            r = self.i["run"]
            if r["running"]:
                r.update(running=False, progress=None, error="Install cancelled.")
                for s in r["steps"]:
                    if s["state"] in (ACTIVE, WAITING):
                        s["state"] = PENDING
                self._stop()
            self.i["pairing"] = None
        self._close_questions()
        log("install: cancelled")

    def get_build(self, build, c, ios):
        """The IPA of one of SideInstaller's builds: the newest (or the version
        picked under Advanced), downloaded unless it's kept already. When the
        newest can't be asked for (GitHub blocked, or no internet), the copy
        kept from an earlier install is installed. (path, Release or None)"""
        self.mobile.require_internet("download")
        ios = ios or "27.0"
        self.status("Finding the newest %s" % catalog.NAMES[build])
        release = c["version"]
        if release is None:
            try:
                release = catalog.latest(build, c["channel"], ios)
            except catalog.CatalogError as e:
                kept = catalog.kept_path(build, c["channel"])
                k = catalog.kept(kept)
                if k:
                    log("install: %s; installing the kept %s %s" % (e, catalog.NAMES[build], k.get("version")))
                    return kept, None
                raise Failure("%s Where GitHub is blocked: %s" % (e, (
                    # Its own connection takes no VPN, or the install waits for the user's: that one stays on.
                    "connect the VPN that reaches GitHub, and tap Install again."
                    if self.snapshot_device()["direct"] or self.pauses_for_vpn()
                    else "turn Loopback off, connect the VPN that reaches GitHub, and tap Install. siboot gets %s "
                         "first, then asks for Loopback." % catalog.SHORT[build])))
        dest = catalog.kept_path(build, c["channel"], c["version"].version if c["version"] else None)
        name = catalog.SHORT[build]
        path = catalog.download(build, c["channel"], release, dest, self.downloading("%s · " % name))
        return path, release

    def pauses_for_vpn(self):
        """Whether an install over Loopback waits for the user to switch VPNs
        (Settings › iPhone › Pause to switch VPNs). Not on mobile data alone,
        where Mobile Data Mode has its own steps."""
        return state.settings()["pause_for_vpn"] and not self.mobile.on and not netinfo.links().mobile_only

    def wait_for_own_vpn(self):
        """For where Apple is only reached through another VPN: iOS runs one at
        a time, so an install that has what it needs from the iPhone for now
        waits here until the user turned theirs on in Loopback's place.
        Loopback is asked for again once there's a signed app to install
        (`_dial`). SideInstaller 2.7.0's (Engine.waitForOwnVPN)."""
        log("install: Pause to switch VPNs: done with this iPhone for now; waiting for Continue")
        self.set_step("signin", WAITING)
        back = "Come back to %s and tap Continue." % ashell.app_name()
        if not self.snapshot_device()["direct"]:
            back += " siboot asks for Loopback again when it's time to install."
        if self.ask("guide", "Switch to your VPN",
                    "siboot has what it needs from this iPhone for now. Next it signs in to Apple, downloads the app "
                    "and has Apple sign it.",
                    steps=["Turn on the VPN you reach Apple with. iOS turns Loopback off by itself.", back],
                    button="Continue") is not True:
            raise Cancelled("Install cancelled.")
        log("install: Pause to switch VPNs: going on with the sign-in, download and signing")
        self.set_step("signin", ACTIVE)

    def connection_first(self, record):
        """An install's first step with a pairing file that needs no VPN: Wi-Fi
        or Personal Hotspot on, or else the backup connection; its popup
        waits for one of them. Whether it opens is step 3's (`_dial`)."""
        if session_mod.override_endpoint() or self.direct_ready() or session_mod.direct_endpoints():
            return
        if not (flow.backup_opens(record) and self.backup_on(tries=2)):
            self.wait_for_way(record, [])

    def loopback_first(self, build, c):
        """An install's first step with any other pairing file, or before this
        iPhone paired with itself: Loopback on (WireGuard, or LocalDevVPN
        where it's still installed), and Wi-Fi with it. Where GitHub is
        blocked it's reached only through another VPN, and iOS runs one VPN
        at a time: while Loopback isn't on, the IPA is got first (step 5,
        early), then Loopback is asked for. That IPA, or None. Not where the
        install pauses to switch VPNs, which has its own time for it."""
        asked, early = False, None
        while True:
            why = self.note_route(session_mod.route())
            # On mobile data alone, step 3 asks whether to use Mobile Data Mode.
            if why is None or why == session_mod.MOBILE_DATA:
                return early
            if why in (session_mod.NO_VPN, session_mod.WIREGUARD_TAKEN) and not asked:
                asked = True
                if build != catalog.CUSTOM and not self.pauses_for_vpn():
                    self.set_step("download", ACTIVE)
                    with self.lock:
                        ios = self.i["device"]["ios"]
                    try:
                        early = self.get_build(build, c, ios)
                        self.set_step("download", DONE)
                    except Cancelled:
                        raise
                    except Exception as e:
                        # Tried again at step 5, once Loopback is on.
                        log("install: no download before Loopback: %s" % words(e))
                        self.set_step("download", PENDING)
                self.set_step("network", WAITING)
                self.wait_for_loopback("Install cancelled.")
                self.set_step("network", ACTIVE)
                continue
            raise Failure(why, route_guide(why))

    def install_run(self, c, custom):
        build = c["build"]
        if build == catalog.CUSTOM:
            made_for = custom["name"] or "The app", custom.get("minimum_os") or ""
        else:
            made_for = catalog.NAMES[build], str(catalog.minimum_ios(build) or "")
        # Until it's connected only the kernel tells this iPhone's iOS, sure in its first number alone.
        why = catalog.ios_problem(made_for[0], ashell.ios_text(), made_for[1], major=True)
        if why:
            raise Failure(why)
        record = flow.load_record()
        if record is None and not flow.can_self_pair():
            # Before anything about a network: which one it takes depends on the file.
            self.set_step("pair", ACTIVE)
            raise Failure(NEEDS_PAIRING_FILE % ashell.ios_text(), IMPORT_GUIDE)

        # 1 · Check the connection.
        self.set_step("network", ACTIVE)
        self.status("Checking the connection")
        early = None
        if flow.opens_directly(record):
            self.connection_first(record)
        else:
            early = self.loopback_first(build, c)
        self.set_step("network", DONE)

        # 2 · Get pairing file, 3 · Open the device link.
        paired_now = False
        while True:
            if flow.load_record() is None:
                if not flow.can_self_pair():
                    raise Failure(NEEDS_PAIRING_FILE % ashell.ios_text(), IMPORT_GUIDE)
                self.set_step("pair", WAITING)
                self.pair_now()
                paired_now = True
            self.set_step("pair", DONE)
            self.set_step("connect", ACTIVE)
            self.status("Opening the device link")
            # An iPhone paired just now starts its pairing service then: looked for again a few times.
            last = None
            for attempt in range(3 if paired_now else 1):
                if attempt:
                    time.sleep(3)
                    self.check_cancel()
                try:
                    s = self.device()
                    last = None
                    break
                except (session_mod.OpenError, NotPairedYet) as e:
                    last = e
            if last is None:
                session = s
                break
            if isinstance(last, session_mod.NotPaired) and not paired_now:
                record = flow.load_record()
                if record is not None and record.imported:
                    # Only an iPhone that pairs with itself gets past a refused file. One that
                    # needed no VPN isn't swapped for a pairing that does without a word.
                    if not flow.can_self_pair():
                        raise Failure(IMPORTED_REFUSED % record.imported, IMPORT_GUIDE)
                    if flow.opens_directly(record):
                        raise Failure(IMPORTED_REFUSED % record.imported, NEW_FILE_GUIDE)
                    log("install: the iPhone doesn't take the imported pairing file; pairing it with itself")
                    imported.clear()
                else:
                    log("install: the iPhone no longer takes the saved pairing; pairing again")
                    try:
                        os.remove(flow.record_path())
                    except OSError:
                        pass
                self.set_step("connect", PENDING)
                continue
            if isinstance(last, session_mod.LockdownClosed):
                raise Failure(str(last), IMPORT_GUIDE)
            if isinstance(last, (session_mod.NoRoute, session_mod.NoService)):
                raise Failure(str(last))
            raise Failure("Couldn't reach this iPhone (%s). %s" % (
                last, session_mod.OTHER_NETWORK if self.snapshot_device()["direct"] else
                "Check Loopback and try again."))
        with self.lock:
            devmode, ios = self.i["device"]["devmode"], self.i["device"]["ios"]
        if devmode is False:
            raise Failure(DEVMODE_OFF, {"title": "Turn on Developer Mode", "action": [
                "Show Developer Mode in Settings", "devmode_show"], "steps": [
                "Turn on Settings › Privacy & Security › Developer Mode.",
                "The iPhone restarts. Unlock it and tap Turn On.",
                "Type siboot in %s and install again." % ashell.app_name()]})
        why = catalog.ios_problem(made_for[0], ios, made_for[1])
        if why:
            raise Failure(why)
        self.set_step("connect", DONE)

        # 4 · Sign in to Apple ID.
        self.set_step("signin", ACTIVE)
        switched = False
        if self.pauses_for_vpn():
            if session.direct:
                log("install: Pause to switch VPNs: not needed, as this iPhone was reached with no VPN")
            else:
                self.wait_for_own_vpn()
                switched = True
        self.mobile.require_internet("install")
        apple = self.apple()
        team = self.team(apple)
        self.set_step("signin", DONE)

        # 5 · Download (done already when it came before Loopback).
        self.set_step("download", ACTIVE)
        if build == catalog.CUSTOM:
            ipa, release = custom["path"], None
        elif early is not None:
            ipa, release = early
        else:
            ipa, release = self.get_build(build, c, ios)
        self.set_step("download", DONE)

        # 6 · Sign the app.
        self.set_step("sign", ACTIVE)
        record = flow.load_record()
        ctx = self.context(apple, team)
        try:
            sh = install.shared(ctx)
        except (install.InstallError, portal_mod.PortalError) as e:
            raise sign_failure(e)
        known = (custom or {}).get("recognized") if build == catalog.CUSTOM else build
        if build == catalog.CUSTOM:
            cost = install.app_id_cost(sh, custom["bundle_id"], team)
            if cost:
                new, left, nxt = cost
                self.set_step("sign", WAITING)
                when = " Another frees up on %s." % day(nxt) if nxt else ""
                if not self.confirm("Use an App ID?", "%s uses %d of your %d App IDs left this week.%s" % (
                        custom["name"], new, left, when), "Install"):
                    raise Cancelled("Install cancelled.")
                self.set_step("sign", ACTIVE)
        try:
            prepared = install.sign(ctx, sh, ipa, known, record)
        except (install.InstallError, portal_mod.PortalError, bundle.BundleError, p12.P12Error) as e:
            raise sign_failure(e)
        self.set_step("sign", DONE)

        # 7 · Install.
        self.set_step("install", ACTIVE)
        try:
            self.check_cancel()
            if switched:
                log("install: Pause to switch VPNs: Apple's part is done; on to the install")
                self.status("Opening the device link")
                if not session_mod.vpn_up(tries=1, quiet=True):
                    self.drop_session()     # it went with Loopback
            # The tunnel may have closed since step 3 (another Wi-Fi, a-Shell stopped):
            # reused while it answers, else opened again, waiting for a connection if need be.
            try:
                session = self.device()
            except session_mod.OpenError as e:
                raise Failure("The connection to this iPhone was lost before installing: %s" % e)
            try:
                install.install(session, prepared, lambda stage, pct: self.progress(
                    "%s %d%%" % ("Uploading" if stage == "Uploading" else "Installing", pct), pct))
            except install.TooManyApps as e:
                raise Failure(str(e), TOO_MANY_APPS)
            except install.InstallError as e:
                raise Failure(str(e))
        finally:
            install.discard_signed()
        self.set_step("install", DONE)

        # 8 · Finish setup.
        self.set_step("finish", ACTIVE)
        self.status("Handing over the pairing")
        notes = []
        if prepared.build and record is not None:
            if prepared.build == catalog.SIDEINSTALLER:
                # SideInstaller takes the certificate alone, which needs no
                # anisette identity.
                sign_in = certificate_only(team.id, sh.cert)
            else:
                sign_in = self.sign_in_handoff(apple, team, sh.cert) if prepared.build in (
                    catalog.SIDESTORE, catalog.LIVECONTAINER, catalog.MADEIRA) else None
            signed = handoff.Signed(prepared.info, prepared.source,
                                    prepared.sidestore_executable or prepared.executable)
            try:
                notes += handoff.hand_over(session, prepared.build, prepared.bundle_id, record, signed,
                                           sign_in).notes
            except Exception as e:
                if prepared.build in (catalog.SIDESTORE, catalog.LIVECONTAINER):
                    raise Failure("%s is installed, but couldn't be given the pairing file (%s). Write it from "
                                  "Tools › Pairing." % (prepared.name, e))
                notes.append("Couldn't give %s the pairing file (%s)." % (prepared.name, e))
        if prepared.watch_apps:
            notes.append("Its Apple Watch app was left out: a sideloaded app can't put one on the Watch.")
        if build == catalog.CUSTOM:
            ipa = self.keep_custom(prepared)
        first = all(e.team != team.id for e in install.installed())
        install.remember(install.Installed(
            bundle_id=prepared.bundle_id, original_id=prepared.original_id, name=prepared.name,
            version=prepared.version, build=prepared.build or "", channel=c["channel"], ipa=ipa, team=team.id,
            cert_serial=prepared.cert_serial, expires=prepared.expires, installed_at=install.now()))
        with self.lock:
            self.i["apps"] = self.i["targets"] = self.i["jit_apps"] = None
            self._apple_changed()
        self.set_step("finish", DONE)
        if release is not None:
            log("install: %s %s installed as %s" % (catalog.NAMES[build], release.version, prepared.bundle_id))
        lc_certificate = None
        if prepared.build == catalog.LIVECONTAINER or prepared.original_id == "com.kdt.livecontainer":
            try:
                lc_certificate = livecontainer_certificate_url(
                    p12.pkcs12(sh.cert.der, sh.cert.key, sh.cert.machine_id, "siboot"), sh.cert.machine_id)
            except Exception as e:
                log("install: no certificate link for LiveContainer: %s" % e)
        return {"title": "%s is installed" % prepared.name, "notes": notes, "trust": first,
                "open": catalog.URL_SCHEMES.get(prepared.build) if prepared.build else None,
                "lc_certificate": lc_certificate}

    # ------------------------------------------------------------ Tools

    def load_apps(self):
        """Tools › Sideloaded apps: apps installed with a profile, each with the
        profile that expires last. My apps shows the ones siboot installed
        (`by_siboot`), which can all be refreshed: a new profile needs no IPA,
        and signing again uses the one siboot kept."""
        s = self.device_for_tool()
        self.status("Reading the iPhone's apps and profiles")
        apps = services.installed_apps(s)
        try:
            profiles = install.profiles_on(s)
        except Exception as e:
            log("apps: no profiles (%s)" % e)
            profiles = []
        kept = install.installed()
        listed = []
        for a in apps:
            if a.get("ProfileValidated") is not True or _text(a, "SignerIdentity") == \
                    "Apple iPhone OS Application Signing":
                continue
            bid = _text(a, "CFBundleIdentifier")
            app_id = _text(a.get("Entitlements"), "application-identifier")
            expires = 0
            for p in profiles:
                pid = _text(p.get("Entitlements"), "application-identifier")
                if pid and (pid == app_id or pid.endswith("." + bid) or (pid.endswith("*") and
                                                                         app_id.startswith(pid[:-1]))):
                    expires = max(expires, install._unix(p.get("ExpirationDate")))
            record = next((e for e in kept if e.bundle_id == bid), None)
            listed.append({"bundle_id": bid, "name": display_name(a), "version": _text(a, "CFBundleShortVersionString"),
                           "app_id": app_id, "expires": expires, "refreshable": record is not None,
                           "by_siboot": record is not None, "build": record.build if record else "",
                           "original_id": record.original_id if record else ""})
        listed.sort(key=lambda a: (a["expires"], a["name"]))
        self._keep(apps=listed)
        return ""

    def refresh(self, only=None):
        """Refreshes apps siboot installed: a new profile when it's signed with
        the certificate siboot signs with, else signed and installed again
        from the IPA it was installed from."""
        entries = [e for e in install.installed() if only is None or e.bundle_id == only]
        if not entries:
            raise Failure("siboot didn't install this app, so it has no IPA to sign it again from." if only else
                          "siboot hasn't installed an app yet: there's nothing to refresh.")
        session = self.device_for_tool()
        self.mobile.require_internet("refresh")
        apple = self.apple()
        team = self.team(apple)
        ctx = self.context(apple, team)
        sh = install.shared(ctx)
        # As before an install's last steps: the tunnel may have closed meanwhile.
        session = self.device_for_tool()
        try:
            on_device = [_text(a, "CFBundleIdentifier") for a in services.installed_apps(session)]
        except Exception:
            on_device = []
        gone = [e.bundle_id for e in entries if on_device and e.bundle_id not in on_device]
        if gone:
            log("refresh: gone from the iPhone, so forgotten: %s" % ", ".join(gone))
            install.save([e for e in install.installed() if e.bundle_id not in gone])
            entries = [e for e in entries if e.bundle_id not in gone]
        done, failed = [], []
        record = flow.load_record()
        for entry in entries:
            self.status("Refreshing %s" % entry.name)
            try:
                try:
                    expires = install.refresh_profile(ctx, session, sh, entry)
                except install.InstallError as why:
                    log("refresh: %s needs signing again: %s" % (entry.name, why))
                    if not os.path.isfile(entry.ipa):
                        raise Failure("%s: its IPA is gone; install it again from the Install tab" % entry.name)
                    try:
                        prepared = install.sign(ctx, sh, entry.ipa, catalog.from_key(entry.build), record)
                        install.install(session, prepared, lambda stage, pct: self.progress(
                            "%s %d%%" % (stage, pct), pct))
                    finally:
                        install.discard_signed()
                    entry.cert_serial = prepared.cert_serial
                    expires = prepared.expires
                entry.expires = expires
                done.append(entry.name)
                install.remember(entry)
            except Cancelled:
                raise
            except portal_mod.Lost as e:
                # The others need Apple too.
                failed.append(e.words(" while refreshing %s" % entry.name))
                break
            except Exception as e:
                failed.append("%s: %s" % (entry.name, e))
        with self.lock:
            self._apple_changed()
        # Read again, so the list shows the new days.
        if not self.headless:
            try:
                self.load_apps()
            except Exception:
                with self.lock:
                    self.i["apps"] = None
        if not failed:
            return "Refreshed %s." % (", ".join(done) if done else "nothing")
        raise Failure("Refreshed %d of %d. %s" % (len(done), len(entries), " ".join(failed)))

    def delete_app(self, bundle_id):
        s = self.device_for_tool()
        self.status("Deleting the app")
        services.uninstall(s, bundle_id)
        install.save([e for e in install.installed() if e.bundle_id != bundle_id])
        with self.lock:
            self.i["apps"] = None
        return "Deleted."

    def load_certs(self):
        """Tools › Certificates."""
        apple = self.apple()
        team = self.team(apple)
        self.status("Reading the certificates")
        self._keep(certs=[c.json() for c in self.portal(apple).certificate_list(team.id)])
        return ""

    def use_certificate(self, data, password):
        """Tools › Certificates › Use SideStore's certificate: SideStore's
        answer (the .p12 it keeps) checked against the team's certificates,
        then signed with from now on once the user says yes, so on a free
        Apple ID siboot and SideStore stop revoking each other's."""
        key, refused = None, None
        try:
            key = p12.open_p12_trying(data, list(dict.fromkeys([password, ""])))[1]
        except p12.WrongPassword as e:
            refused = e
        apple = self.apple()
        team = self.team(apple)
        if key is None:
            key = self.sidestore_key(data, {password, ""}, apple, team, refused)
        self.status("Checking the certificate")
        cert = self.portal(apple).certificate_with_key(team.id, key)
        if cert is None:
            raise Failure("That certificate isn't on this Apple ID. It may be revoked, or SideStore may use another "
                          "Apple ID.")
        if not portal_mod.signs_with(key) and not self.confirm(
                "Use SideStore's certificate?", "siboot will sign with “%s” (…%s). Nothing is revoked."
                % (cert.name, cert.serial[-6:]), "Use it"):
            raise Failure("Nothing changed.")
        return self._sign_with(cert, key)

    def open_certificate(self, data, password):
        """The key in a .p12 picked on the Certificates page (`data` in
        base64). Opened before Apple is asked anything, so a mistyped
        password is said while its popup is still there. With no password an
        export has the empty one, which is tried too."""
        try:
            raw = base64.b64decode(data or "", validate=True)
        except (ValueError, TypeError):
            raise Failure("The file wasn't received whole.")
        try:
            return p12.open_p12_trying(raw, list(dict.fromkeys([password, ""])))[1]
        except p12.WrongPassword:
            log("certs: the picked .p12 (%d bytes): wrong password" % len(raw))
            raise Failure("Wrong password. Nothing was changed.")
        except Exception as e:
            log("certs: the picked file (%d bytes): %s" % (len(raw), e))
            raise Failure(str(e) if isinstance(e, p12.P12Error) and str(e) != p12.NOT_P12 else
                          "That file isn't a .p12 certificate. Nothing was changed.")

    def import_certificate(self, key):
        """Tools › Certificates › Import certificate: signs with a .p12's
        certificate from now on, one exported on another iPhone or iPad say,
        once Apple lists it for this Apple ID. On a free one, neither device
        then has to revoke the other's (SideInstaller 2.7.0, its #222)."""
        apple = self.apple()
        team = self.team(apple)
        self.status("Checking the certificate")
        cert = self.portal(apple).certificate_with_key(team.id, key)
        if cert is None:
            raise Failure("That certificate isn't one of this Apple ID's: it has been revoked, or it belongs to "
                          "another Apple ID. Nothing was changed.")
        return self._sign_with(cert, key)

    def _sign_with(self, cert, key):
        """Signs with `key`, Apple's `cert`, from now on. Nothing is revoked."""
        if portal_mod.signs_with(key):
            return "siboot already uses “%s”." % cert.name
        self.check_cancel()
        portal_mod.use_key(key)
        log("certs: signing with %s (%s) from now on" % (cert.name, cert.serial))
        try:
            self.load_certs()
        except Exception:
            pass
        return "siboot now signs with “%s”." % cert.name

    def sidestore_key(self, data, tried, apple, team, refused):
        """The key in SideStore's .p12 when neither the password SideStore
        sent nor the empty one opens it: SideStore 0.6.4 sends a certificate
        kept from 0.5.x with its machine identifier, while AltSign wrote it
        with the empty password, and other builds used the certificate's
        machine identifier or serial number. So each of the team's
        certificates' is tried, as SideStore does with its own archive
        (SideInstaller #130). The passwords never reach the log."""
        self.status("Opening SideStore's certificate")
        more = []
        for c in self.portal(apple).certificates(team.id):
            for k in ("machineId", "serialNumber", "serialNum"):
                v = c.get(k)
                if isinstance(v, str) and v and v not in tried:
                    tried.add(v)
                    more.append(v)
        try:
            _, key, _ = p12.open_p12_trying(data, more)
        except p12.WrongPassword:
            log("certs: SideStore's .p12 opened with none of %d passwords (%s)" % (len(tried), refused))
            raise Failure("SideStore's certificate didn't open: neither the password SideStore sent, nor the "
                          "empty one, nor any of this Apple ID's certificate IDs is its password.")
        log("certs: SideStore's .p12 opened with one of the team's certificate IDs")
        return key

    def revoke(self, serial):
        apple = self.apple()
        team = self.team(apple)
        self.status("Revoking")
        self.portal(apple).revoke(team.id, serial)
        log("certs: revoked …%s" % serial[-6:])
        try:
            self.load_certs()
        except Cancelled:
            raise
        except Exception as e:
            # Apple has revoked it: a list that can't be read again doesn't change that.
            log("certs: the list couldn't be read again after the revoke: %s" % e)
            with self.lock:
                if self.i["certs"] is not None:
                    self.i["certs"] = [c for c in self.i["certs"] if c["serial"] != serial]
        return "Revoked."

    def export_certificate(self, password):
        """The certificate siboot signs with, as a .p12 for another signer."""
        apple = self.apple()
        team = self.team(apple)
        cert = self.portal(apple).own_certificate(team.id)
        if cert is None:
            raise Failure("siboot has no certificate on this Apple ID yet: install an app first, which makes it.")
        data = p12.pkcs12(cert.der, cert.key, password, "siboot")
        return {"name": "siboot %s.p12" % team.id, "data": base64.b64encode(data).decode(),
                "type": "application/x-pkcs12"}

    def load_targets(self):
        """Tools › Pairing: the installed apps that read a pairing file."""
        s = self.device_for_tool()
        self.status("Scanning the apps")
        found = handoff.match_targets(services.installed_apps(s))
        listed = [{"target": t.name, "bundle_id": bid, "name": shown, "copies": handoff.copies(shown, found) > 1}
                  for t, bid, shown in found]
        self._keep(targets=listed)
        return ""

    def write_pairing(self, only=None):
        s = self.device_for_tool()
        record = flow.load_record()
        if record is None:
            raise Failure(not_paired())
        found = handoff.match_targets(services.installed_apps(s))
        written, failed = [], []
        for target, bid, shown in found:
            if only is not None and bid != only:
                continue
            # Installed more than once, each copy has its own container: its bundle ID tells it apart.
            title = "%s (%s)" % (shown, bid) if handoff.copies(shown, found) > 1 else shown
            self.status("Writing the pairing into %s" % title)
            try:
                handoff.write_into(s, target, bid, record)
                written.append(title)
            except Cancelled:
                raise
            except Exception as e:
                # The others get it all the same.
                log("pairing: couldn't write into %s: %s" % (title, words(e)))
                failed.append("%s: %s" % (title, words(e).rstrip(".")))
        if failed:
            raise Failure("Couldn't write into %s.%s" % (
                "; ".join(failed), " The pairing file went into %s." % ", ".join(written) if written else ""))
        if not written:
            raise Failure("None of your apps uses a pairing file.")
        return "Written to %s. Reopen %s to use it." % (", ".join(written), "it" if len(written) == 1 else "them")

    def export_pairing(self):
        """The pairing file as apps get it: siboot's own RemotePairing record,
        or the file imported, under its own name (as a .plist, which Files
        opens and siboot saves)."""
        record = flow.load_record()
        if record is None:
            raise Failure(not_paired())
        name = "rp_pairing_file.plist"
        if record.imported:
            stem = os.path.splitext(os.path.basename(record.imported))[0] or "pairing_file"
            name = stem + ".plist"
        with self.lock:
            udid = self.i["device"]["udid"]
        return {"name": name, "type": "application/x-plist",
                "data": base64.b64encode(record.handed_over(udid)).decode()}

    def import_pairing(self, filename, data):
        """A pairing file picked in Files (the page sends it whole, in base64):
        the pairing siboot connects with from now on, in place of the one
        before, as SideInstaller's Import pairing file. Its words for the
        page."""
        if self.busy():
            raise Failure(BUSY)
        try:
            raw = base64.b64decode(data or "", validate=True)
        except (ValueError, TypeError):
            raise Failure("The file wasn't received whole.")
        try:
            k = flow.import_file(raw, filename)
        except ValueError as e:
            log("pairing: %s isn't a pairing file (%d bytes)" % (os.path.basename(filename or ""), len(raw)))
            raise Failure(str(e))
        record = flow.load_record()
        self.drop_session()
        session_mod.direct_ended(True)      # what didn't open with another file may with this one
        with self.lock:
            # What the network says (Loopback on or off) stays: only the pairing changed.
            was = self.i["device"]
            self.i["device"] = dict(unpaired_device(), paired=True, udid=k.udid, imported=record.imported,
                                    **dict(ways_of(record), **{n: was.get(n) for n in ("vpn", "via", "mobile")}))
            self.i["targets"] = self.i["apps"] = self.i["jit_apps"] = self.i["lc_apps"] = None
        log("pairing: imported %s (%d bytes, %s record%s%s)" % (
            record.imported, len(raw), k.records(), "s" if k.remote and k.lockdown else "",
            ", UDID %s" % k.udid if k.udid else ""))
        # An imported file skips the pairing that has iOS ask for the local network,
        # which it blocks a connection to this iPhone's own address without.
        threading.Thread(target=netinfo.ask_local_network, daemon=True, name="local-network").start()
        self.check_network()
        return "Imported %s. %s" % (record.imported, (
            "siboot connects with it from now on, with no VPN: over Wi-Fi or Personal Hotspot." if k.lockdown else
            "siboot connects with it from now on, through Loopback: it has no lockdown record, which is what needs "
            "no VPN."))

    def pair_again(self):
        if not flow.can_self_pair():
            raise Failure(NEEDS_PAIRING_FILE % ashell.ios_text(), IMPORT_GUIDE)
        self.pairing_network()
        self.check_route()
        record = self.pair_now()
        return "Paired with %s." % record.peer.name

    def load_app_ids(self):
        """Tools › Entitlements: the team's App IDs."""
        apple = self.apple()
        self.developer.read("app_ids", self.portal(apple), self.team(apple))
        return ""

    def add_capabilities(self, app_id, capabilities):
        apple = self.apple()
        team = self.team(apple)
        p = self.portal(apple)
        app = next((a for a in p.app_ids(team.id) if a.id == app_id), None)
        if app is None:
            raise Failure("That App ID is gone.")
        ok, refused = [], []
        for cap in capabilities:
            self.status("Asking Apple for %s" % cap)
            try:
                p.add_capability(team.id, app, cap)
                ok.append(cap)
            except portal_mod.PortalError as e:
                refused.append(str(e))
        msg = "" if not ok else ("%s on for %s. The app gets it once it's signed and installed again (My apps › "
                                 "Refresh, or install it again)." % (", ".join(ok), app.identifier))
        if refused:
            msg = (msg + " " + " ".join(refused)).strip()
        if not ok:
            raise Failure(msg)
        with self.lock:
            self.i["portal"] = None
        return msg

    def _apple_changed(self):
        """What's listed from Apple isn't so any more (an install registers an
        App ID, another team has others): read again as its page opens. With
        the lock."""
        self.i["certs"] = self.i["app_ids"] = self.i["portal"] = None

    def load_jit_apps(self):
        """Tools › JIT: the apps that can be debugged (get-task-allow), with
        the script Auto picks for each."""
        s = self.device_for_tool()
        self.status("Reading the apps")
        listed = sorted(({"bundle_id": _text(a, "CFBundleIdentifier"), "name": display_name(a),
                          "jit_auto": jit.choose(display_name(a), _text(a, "CFBundleIdentifier"),
                                                 jit_requests_of(_text(a, "CFBundleIdentifier")), self.facts)}
                         for a in services.installed_apps(s)
                         if isinstance(a.get("Entitlements"), dict) and a["Entitlements"].get("get-task-allow") is True),
                        key=lambda a: a["name"])
        self._keep(jit_apps=listed, jit_txm=jit.has_txm(self.facts or {}))
        return ""

    def enable_jit(self, bundle_id, name, script=None):
        """JIT for an app: the developer disk image (once), then the app started
        under the debugger and served as StikDebug serves it (device/jit.py).
        `script`: the user's choice (`siboot openjit APP script`), else the
        one saved for the app (Tools › JIT), else Auto (`jit.choose`)."""
        chosen = script or state.settings()["jit_scripts"].get(bundle_id) or None
        s = self.jit_device()
        e = next((x for x in install.installed() if x.bundle_id == bundle_id), None)
        if e is not None and not e.jit_read and not chosen and os.path.isfile(e.ipa):
            # What Auto goes by when StikDebug's lists don't name the app: its code, read once.
            self.status("Reading %s" % name)
            try:
                found = sorted(bundle.jit_requests(e.ipa))
            except bundle.BundleError as err:
                log("jit: %s's code not read: %s" % (name, err))
            else:
                log("jit: %s asks for JIT as %s" % (name, " and ".join(found) or "no script"))
                saved = install.installed()
                for x in saved:
                    if x.bundle_id == bundle_id:
                        x.jit_requests, x.jit_read = found, True
                install.save(saved)
        script = jit.choose(name, bundle_id, jit_requests_of(bundle_id), self.facts, chosen)
        record = flow.load_record()
        # A served app's own tunnel goes through Mobile Data Mode too: on mobile
        # data alone, Airplane Mode is asked for again before it opens.
        return jit.enable(s, lambda: self._dial(record), bundle_id, name, self.status, script)

    def jit_device(self):
        """The iPhone's services for JIT: the developer disk image on it
        (downloaded once, asked first)."""
        s, size = self.device_for_tool(), 0
        if not jit.ddi_installed(s):
            # iOS 26.4 and later take a cryptex; iOS 17 to 26.3 (an imported
            # pairing file) the personalized image (jit.uses_cryptex).
            kept = jit.ddi_kept(s)      # before the size is looked up, which keeps the manifest
            try:
                size = jit.ddi_download_size(sources.client(), s)
            except Exception:
                pass
            # Part of it may be missing: a download that was cancelled.
            if size > 0 or not kept:
                mb = " (%d MB)" % max(size // 1000000, 1) if size > 0 else ""
                if not self.confirm("Download the Developer Disk Image?", "JIT needs it on this iPhone. siboot "
                                    "downloads it once%s." % mb, "Download"):
                    raise Cancelled("JIT cancelled.")
            # Downloaded or not, Apple signs it for this iPhone.
            self.mobile.require_internet("disk image")
        if jit.ensure_ddi(s, sources.client(), self.progress, size):
            # debugserver appears with the image: RSD is asked again.
            s = self.services_again(s)
        return s

    def lc_id(self, s):
        """LiveContainer's identifier on the iPhone (the first one: its copies
        share its apps), else the one siboot installed."""
        ids = [_text(a, "CFBundleIdentifier") for a in services.installed_apps(s)]
        lc = next((i for i in ids if i.lower().startswith("com.kdt.livecontainer")), None) or next(
            (e.bundle_id for e in install.installed() if e.build == catalog.LIVECONTAINER
             or e.original_id.lower().startswith("com.kdt.livecontainer")), None)
        if lc is None:
            raise Failure("LiveContainer isn't on this iPhone: install it from the Install tab first.")
        return lc

    def load_lc_apps(self):
        """Tools › JIT › In LiveContainer: LiveContainer's apps, read in its
        own Documents (lcapps.py), kept for `siboot openjit lc`."""
        s = self.device_for_tool()
        lc = self.lc_id(s)
        self.status("Reading LiveContainer")
        afc = services.app_container(s, lc, False)
        try:
            apps = lcapps.read(afc)
        finally:
            afc.close()
        lcapps.save(lc, apps)
        self._keep(lc_apps=apps, jit_txm=jit.has_txm(self.facts or {}))
        log("livecontainer: %d app(s) in %s" % (len(apps), lc))
        return ""

    def enable_jit_lc(self, bundle_id, script=None):
        """JIT for an app inside LiveContainer, in one tap: LiveContainer
        started under the debugger with the app as its `selected` one, as its
        own JIT launch does (lcapps.py), served as StikDebug serves it.
        `script`: the user's choice (`siboot openjit lc APP script`), else the
        one saved for the app (Tools › JIT: "lc:" and its identifier), else
        LiveContainer's (Universal: its apps ask through its process)."""
        s = self.jit_device()
        lc = self.lc_id(s)
        before = (lcapps.saved() or {"apps": []})["apps"]
        self.status("Reading LiveContainer")
        afc = services.app_container(s, lc, False)
        try:
            a = lcapps.find(afc, bundle_id, before)
            if a is not None:
                lcapps.give_container(afc, a["folder"], a["bundle_id"])
        finally:
            afc.close()
        if a is None:
            raise Failure("LiveContainer doesn't have %s, or hides or locks it." % bundle_id.strip())
        chosen = script or state.settings()["jit_scripts"].get(lcapps.PREFIX + a["bundle_id"]) or None
        script = jit.choose(a["name"], lc, [], self.facts, chosen)
        record = flow.load_record()
        return jit.enable(s, lambda: self._dial(record), lc, a["name"], self.status, script,
                          ["-selected", a["folder"]])

    def services_again(self, s):
        """The device's services once the disk image is on. In Mobile Data
        Mode RSD is asked through the tunnel open, since a new tunnel needs
        Airplane Mode again; otherwise, or when that doesn't list
        debugserver, a new session is opened."""
        if self.mobile.on:
            try:
                s.discover()
                if jit.DEBUG_PROXY in s.services:
                    log("jit: RSD asked again through the open tunnel")
                    return s
                log("jit: RSD asked again lists no debugserver; opening a new tunnel")
            except session_mod.OpenError as e:
                log("jit: RSD asked again through the open tunnel: %s; opening a new tunnel" % e)
        self.drop_session()
        return self.device_for_tool()

    def refresh_catalog(self):
        with self.lock:
            if self.i["refreshing"]:
                return
            self.i["refreshing"] = True

        def fetch():
            try:
                listed, kept = sources.refresh()
            except Exception as e:
                log("sources: the refresh failed: %s" % e)
                listed, kept = self.i["catalog"], sources.sources()
            with self.lock:
                self.i["catalog"], self.i["sources"], self.i["refreshing"] = listed, kept, False

        threading.Thread(target=fetch, daemon=True, name="sources").start()

    def add_source(self, url):
        url = url.strip().rstrip("/")
        if not url.startswith(("https://", "http://")):
            raise Failure("Paste the source's full https:// link.")
        listed = sources.sources()
        if any(s["url"] == url for s in listed):
            raise Failure("You already have that source.")
        listed.append({"url": url, "name": catalog.host_of(url), "error": ""})
        sources.save_sources(listed)
        with self.lock:
            self.i["sources"] = sources.sources()
        self.refresh_catalog()

    def remove_source(self, url):
        sources.save_sources([s for s in sources.sources() if s["url"] != url])
        with self.lock:
            self.i["sources"] = sources.sources()
        self.refresh_catalog()

    def _source_app(self, key):
        with self.lock:
            app = next((a for a in self.i["catalog"] if a["key"] == key), None)
        if app is None:
            raise Failure("That app is no longer listed.")
        return app

    def source_history(self, key):
        """An app's versions but the ones offered, for its page."""
        return sources.history(self._source_app(key), *self.this_ios())

    def source_download(self, key, url):
        """Downloads a source's version, then sets it up as Custom for the
        Install tab, as SideInstaller installs a source's app. Not one this
        iPhone's iOS can't run."""
        app = self._source_app(key)
        v = next((v for v in app["versions"] if v["url"] == url), None)
        if v is None:
            raise Failure("That version is no longer listed.")
        ios, major = self.this_ios()
        why = catalog.ios_problem("%s %s" % (app["name"], v["version"]), ios, v.get("min_os"), v.get("max_os"), major)
        if why:
            raise Failure(why)
        self._downloaded_custom(v["url"], v.get("sha256") or "")
        return "%s %s is ready to install." % (app["name"], v["version"])

    # ------------------------------------------------------------ Settings

    def sign_out(self):
        """Not while something works with the Apple ID. What a cancelled task
        still brings is dropped (`_keep`, `_signed_in`)."""
        with self.lock:
            if self.working():
                raise Failure(BUSY)
            self.apple_pair = None
            for f in ("account.plist", "team", "anisette-server"):
                try:
                    os.remove(state.path(f))
                except OSError:
                    pass
            self.i["account"] = {"email": "", "team": "", "team_name": "", "free": None}
            self._apple_changed()

    def set_anisette_client(self, fields):
        """Settings › Anisette server › Client config. As another device to
        Apple, siboot has to sign in again: the saved sign-in is the last
        one's."""
        with self.lock:
            if self.working():
                raise Failure(BUSY)
            another = anisette.configure(fields)
            self.apple_pair = None
            again = another and gsa.saved_session() is not None
            if another:
                gsa.forget_session()
        return "Saved. siboot signs in again with it, so it asks for your password next time." if again else "Saved."

    def anisette_server_info(self):
        """What the anisette server says it is, for the client config: the one
        picked, else the one siboot signed in through, else Auto's first that
        answers."""
        picked, route = anisette.chosen(), gsa.saved_route()
        servers = [picked] if picked else list(dict.fromkeys(([route[0]] if route else []) + anisette.SERVERS))[:3]
        for server in servers:
            try:
                info = anisette.advertised(gsa.http_client(), server)
            except anisette.AnisetteError as e:
                log("anisette: %s" % e)
                failed = e
                continue
            return {"server": gsa.host_of(server), "fields": {"clientInfo": info["client_info"].strip(),
                                                              "userAgent": info["user_agent"].strip()}}
        raise Failure("The anisette server didn't say: %s" % failed)

    def forget_team(self):
        """Another team is asked for the next time. Its certificates and App
        IDs aren't this one's."""
        with self.lock:
            if self.working():
                raise Failure(BUSY)
            try:
                os.remove(state.path("team"))
            except OSError:
                pass
            self.i["account"].update(team="", team_name="", free=None)
            self._apple_changed()

    def forget_pairing(self):
        self.drop_session()
        flow.forget()
        session_mod.direct_ended(True)
        try:
            os.remove(state.path(lcapps.SAVED))
        except OSError:
            pass
        with self.lock:
            self.i["device"] = unpaired_device()
            self.i["targets"] = self.i["apps"] = self.i["jit_apps"] = self.i["lc_apps"] = None
        self.check_network()

    def developer_mode(self, turn_on):
        s = self.device_for_tool()
        if services.developer_mode(s) is True:
            return "Developer Mode is already on."
        try:
            services.developer_mode_request(s, services.TURN_ON_DEVELOPER_MODE if turn_on
                                            else services.SHOW_DEVELOPER_MODE)
        except services.ServiceError as e:
            if turn_on:
                raise Failure("iOS only allows this without a passcode (%s). Show it in Settings instead." % e)
            raise
        if turn_on:
            return "The iPhone is restarting. Unlock it and tap Turn On."
        return "Developer Mode is now in Settings › Privacy & Security."

    def update_siboot(self):
        """About › Check for updates: the published build in place of this
        one, then siboot starts again into it at the same address (the page
        reloads by itself)."""
        from . import update
        version = update.run(self.status)
        if version is None:
            return "siboot %s is the newest." % VERSION

        def restart():
            time.sleep(1.5)     # time for the page to see the task's end
            log("update: %s is in place; starting it" % version)
            if self.on_updated:
                self.on_updated()

        threading.Thread(target=restart, daemon=True).start()
        return "Updated to %s. siboot starts again; this page reloads by itself." % version

    def open_app(self, url):
        """Hands an app's URL to iOS (a-Shell's `openurl`): whether it opened."""
        opened = ashell.open_url(url, lambda: self.hidden_at)
        log("open: %s %s" % (url.split("?")[0], "opened" if opened else "not opened"))
        return opened
