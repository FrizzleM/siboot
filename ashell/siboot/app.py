"""siboot while it runs: SideInstaller's app, served as a page. The state the
page shows, the install run with SideInstaller's eight steps, the one tool
task at a time, the popups it asks through, and the device and Apple
sessions it keeps between them (BariStore's app is the model).

Each install or tool task runs on a thread of its own. Python can't stop a
thread from outside, so Cancel ends the run on the page at once and the
thread stops at its next step, question or download piece."""

import base64
import os
import pkgutil
import re
import threading
import time
import traceback
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import (VERSION, appletv, ashell, awake, catalog, customize, devportal, handoff, held, home, http, install, lcapps,
               location, loopback, maps, mobiledata, owncert, planner, report, routes, share, sidebyside, sounds, sources,
               state, update)
from .apple import accounts, anisette, gsa, portal as portal_mod
from .device import dvt, jit, jsjit, services, session as session_mod, tcp, tls_psk, xpc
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
# The imported certificate that installs sign with can't (owncert).
SIGNING_GUIDE = {"title": "Your certificate can't sign this", "action": ["Open Settings › Signing", "#settings"], "steps": [
    "In Settings, under Signing, import another certificate and profile, or pick your Apple ID.",
    "Then tap Install again."]}
SIDESTORE_NEEDS_GROUP = ("SideStore can't be signed with your certificate: its profile has no SideStore app group, and "
                         "SideStore won't start without one.")
# An IPA picked in Files or got from a link, until it's known to be an app (App.set_custom); one downloaded for an app
# that's here already, until it's known to be that app (App.ipa_of, App.update_apps).
CUSTOM_PART, AGAIN_PART = "Custom.part", "Again.part"
# When iOS's answer to an install was lost: the app is looked for this long (seconds), longer for a big one (bytes a
# second), up to a limit, and this often. An iPhone 11 Pro took 83 s to install 200 MB (#30).
CONFIRM_FOR, CONFIRM_RATE, CONFIRM_MOST, CONFIRM_EVERY = 60, 2e6, 600, 3
# An Apple Watch app is signed and sent to the Watch again once it has less than this left (seconds).
WATCH_EARLY = 4 * 86400
OWN_IDS = "Give each an App ID"
NEW_CERTIFICATE = "Make a new certificate"
OWN_REFUSED = ("iOS says your certificate is no longer valid: it was revoked or has run out. In Settings, under Signing, import "
               "another certificate and profile, or pick your Apple ID.")
OWN_BANNED = ("iOS says your provisioning profile is banned (0xe8008024). In Settings, under Signing, import another "
              "certificate and profile, or pick your Apple ID.")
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


def bounded(f, secs, why):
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


def known_as(bundle_id):
    """What an installed app is, for what goes by its bundle ID: an app that
    took another one's App ID by its own (`Installed.reused`)."""
    e = next((x for x in install.installed() if x.bundle_id == bundle_id), None)
    return e.original_id if e is not None and e.reused else bundle_id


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
             services.ServiceError, tcp.TcpError, xpc.XpcError, tls_psk.TlsError, owncert.CertificateError,
             location.LocationError, sidebyside.SideError, appletv.TVError, dvt.DvtError, routes.RouteError,
             planner.PlanError, maps.MapError, RuntimeError, ValueError, OSError, TimeoutError)
    if isinstance(e, known):
        return str(e) or type(e).__name__
    log("crashed:\n%s" % "".join(traceback.format_exception(type(e), e, e.__traceback__)))
    return "siboot failed: %s: %s" % (type(e).__name__, e)


def confirm_for(size):
    """How long an app of `size` bytes is looked for when iOS's answer to its
    install was lost, in seconds."""
    return min(CONFIRM_FOR + size / CONFIRM_RATE, CONFIRM_MOST)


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


# The entitlements any app has: the others are what a profile's App ID may do.
USUAL = ("application-identifier", "com.apple.developer.team-identifier", "keychain-access-groups", "get-task-allow")


def profile_facts(p):
    """What Tools › Sideloaded apps says of a profile on the iPhone."""
    rights = p.get("Entitlements") if isinstance(p.get("Entitlements"), dict) else {}
    return {"app_id": _text(rights, "application-identifier"), "name": _text(p, "AppIDName") or _text(p, "Name"),
            "team": _text(p, "TeamName"), "team_id": next((t for t in p.get("TeamIdentifier") or [] if isinstance(t, str)), ""),
            "uuid": _text(p, "UUID"), "made": install._unix(p.get("CreationDate")),
            "expires": install._unix(p.get("ExpirationDate")), "can": sorted(k for k in rights if k not in USUAL)}


def steps_for(build):
    name = catalog.SHORT[build]
    titles = {"network": "Check the connection", "pair": "Get pairing file", "connect": "Open the device link",
              "signin": "Use your certificate" if owncert.chosen() else "Sign in to Apple ID",
              "download": "Use your imported IPA" if build == catalog.CUSTOM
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
    elif "app ids, and" in m:
        guide = {"title": "Not enough App IDs", "action": None, "steps": [
            "Each extension and Apple Watch app that has its own App ID takes one of the 10 a free Apple ID gets a week.",
            "Wait for some to expire, or leave extensions or the Apple Watch app out under Customize."]}
    elif "1102" in m:
        guide = {"title": "Apple won't sign for this Apple ID", "action": None, "steps": [
            "Apple's developer services aren't available to this Apple ID.", "Use another Apple ID."]}
    elif "2160" in m:
        guide = {"title": "Verify the Apple ID's email", "action": None, "steps": [
            "Verify your email at account.apple.com.", "Then install again."]}
    elif "register th" in m or "8220" in m:
        guide = {"title": "Apple wouldn't register this iPhone", "action": None, "steps": [
            "A team can register 100 devices a year.", "Try again later, or use another Apple ID."]}
    else:
        guide = None
    return Failure(str(e), guide)


def day(unix):
    return time.strftime("%Y-%m-%d", time.gmtime(unix))


def saved_team(home=""):
    """The team saved for the Apple ID in `home`: (id, name, free or None)."""
    lines = [l.strip() for l in state.read_text(os.path.join(home, "team")).splitlines()]
    if not lines or not lines[0]:
        return None
    kind = lines[2] if len(lines) > 2 else ""
    return lines[0], lines[1] if len(lines) > 1 else "", True if kind == "free" else False if kind == "paid" else None


def on_iphone(listed, entries, apps):
    """The sources' apps this iPhone has: {key: [(bundle ID, version)]}, more
    than one for an app that's there twice (LiveContainer's copies). Those
    siboot installed, and once Sideloaded apps or My apps was read, any other
    app too, however it got there. What siboot installed is told by what it
    is, not by its bundle ID, which may be another app's (a reused App ID).
    `listed`: sources.shown's."""
    ours, out = {e.bundle_id: e.source_id() for e in entries}, {}
    for app in listed:
        its = [(e.bundle_id, e.version) for e in entries if ours[e.bundle_id] == app["bundle_id"]]
        its = [(a["bundle_id"], a["own_version"]) for a in apps or []
               if (ours[a["bundle_id"]] == app["bundle_id"] if a["bundle_id"] in ours else
                   sources.is_from(a["bundle_id"], app["bundle_id"]))] or its
        if its:
            out[app["key"]] = its
    return out


def sources_updates(listed, have, ours=()):
    """Updates the sources offer for apps on this iPhone (`on_iphone`'s), on
    its iOS. `ours`: the bundle IDs siboot installed, which it can update in
    one go (`mine`)."""
    out = []
    for app in listed:
        newest = next((v for v in app["versions"] if not v["channel"] and not v["why"]), None)
        offered = catalog.version_numbers(newest["version"]) if newest is not None and app["key"] in have else None
        for bundle_id, version in have.get(app["key"], ()) if offered else ():
            if offered > catalog.version_numbers(version):
                out.append({"bundle_id": bundle_id, "key": app["key"], "name": app["name"], "have": version,
                            "version": newest["version"], "url": newest["url"], "mine": bundle_id in ours})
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
        self.awake = None           # lets go of what keeps a-Shell running for the install or task under way
        self.awake_again = False    # that's to be taken up once the page is in front (`seen`)
        self.on_updated = None      # set by main: siboot starts again into a new build
        self.headless = False       # `siboot refresh` / `openjit` with no page to answer on (main)
        self.facts = None           # the iPhone's model and iOS (RSD's ProductType, OSVersion), once connected
        self.listed = None          # `listing`'s last answer, and what it was made from
        self.crashes = []           # crash logs read from the iPhone (report.crash)
        self.read_sources = None    # the sources' list changed while they were read: read again, with what's here
        self.links = 0              # links opened (`open_link`)
        self.mobile = mobiledata.Mode(self, Cancelled)
        self.developer = devportal.Developer(self)
        self.customizer = customize.Editor(self)
        self.location = location.Location(self)
        self.side = sidebyside.SideBySide(self)
        self.tv = appletv.AppleTV(self)
        self.i = {
            "device": unpaired_device(),
            "mobile": {"on": False, "connecting": False, "note": False},
            "account": {"email": "", "team": "", "team_name": "", "free": None},
            "choice": None, "custom": None, "run": self._run(catalog.SIDEINSTALLER), "task": None,
            "question": None, "next_id": 0, "pairing": None, "versions": None, "madeira_stable": None,
            "apps": None, "unused": [], "certs": None, "targets": None, "app_ids": None, "jit_apps": None, "jit_txm": False,
            "scripts": jsjit.listed(),
            "lc_apps": None, "portal": None, "update": None, "crashes": None,
            "catalog": sources.cached_catalog(), "sources": sources.sources(), "news": sources.cached_news(),
            "refreshing": False, "link": None,
        }
        record = flow.load_record()
        if record is not None:
            self.i["device"].update(paired=True, udid=record.peer.udid, name=record.peer.name,
                                    model=record.peer.model, imported=record.imported or "", **ways_of(record))
        self._show_accounts()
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
            have, settings = on_iphone(apps, entries, i["apps"]), state.settings()
            return {
                "version": VERSION, "app_name": ashell.app_name(), "boot": boot_id(), "device": dict(i["device"]),
                "account": dict(i["account"]), "accounts": i["accounts"],
                "choice": dict(choice, version=choice["version"].json() if choice["version"] else None),
                "builds": builds, "custom": i["custom"], "customized": self.customizer.changed(), "run": i["run"],
                "task": i["task"],
                "question": i["question"], "pairing": i["pairing"], "versions": versions, "apps": i["apps"],
                "unused": i["unused"],
                "certs": i["certs"], "targets": i["targets"], "app_ids": i["app_ids"], "portal": i["portal"],
                "jit_apps": i["jit_apps"],
                "jit_txm": i["jit_txm"], "scripts": i["scripts"], "lc_apps": i["lc_apps"],
                "settings": {k: v for k, v in settings.items() if k != "proxy"}, "proxy": http.proxy_shown(settings),
                "silent": sounds.silent(),
                "jit_on": [{"bundle_id": a.bundle_id, "name": a.name, "prepared": a.prepared} for a in jit.sessions()],
                "sources": i["sources"], "suggested": sources.suggested(i["sources"]), "catalog": apps,
                "catalog_at": apps_at, "refreshing": i["refreshing"], "news": sources.news(i["news"], i["sources"]),
                "link": self._link_shown(),
                "updates": sources_updates(apps, have, {e.bundle_id for e in entries}),
                "on_iphone": {k: its[0][1] for k, its in have.items()},
                "installed": [e.json() for e in entries], "downloads": downloads,
                "signing": owncert.listed(i["device"]["udid"]),
                "anisette": anisette.chosen() or "", "anisette_servers": anisette.SERVERS,
                "anisette_fields": {k: [h, anisette.OWN.get(k, "")] for k, h in anisette.CLIENT_FIELDS.items()},
                "mobile": dict(i["mobile"]), "loopback": loopback.info(), "update": i["update"],
                "self_pair": flow.can_self_pair(), "this_ios": ashell.ios_text(), "to_27": ashell.updates_to_27(),
                "crashes": i["crashes"], "location": self.location.shown(), "side": self.side.shown(),
                "tvs": self.tv.shown(),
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

    def note(self, tool, title, error="", result=""):
        """What a tool has to say with no task to show it in (SideStore's
        answer while siboot was busy, a route's end): shown unless a task is
        running."""
        log("%s: %s" % (tool, error or result))
        with self.lock:
            if not (self.i["task"] and self.i["task"]["running"]):
                self.i["task"] = {"tool": tool, "title": title, "status": "", "progress": None, "running": False,
                                  "error": error, "result": result}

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
                self.i["task"].update(status=text, progress=None, stops=False)

    def status(self, text):
        """The status line; a cancelled run's or task's thread stops here."""
        self.check_cancel()
        self.show(text)

    def progress(self, text, pct=None, stops=False):
        """The status line, with how far it is in percent (None: not known).
        `stops`: a task that may be cancelled at this point (a download)."""
        self.check_cancel()
        pct = None if pct is None else min(int(pct), 100)
        with self.lock:
            if self.i["run"]["running"]:
                self.i["run"].update(status=text, progress=pct)
            elif self.i["task"] is not None:
                self.i["task"].update(status=text, progress=pct, stops=stops)

    def downloading(self, what=""):
        """How far a download is (catalog.fetch), on the status line."""
        return lambda done, total: self.progress("Downloading %s%s" % (what, catalog.amount(done, total)),
                                                 done * 100 // total if total > 0 else None, stops=True)

    def _start(self):
        """Takes the busy lock for a new install or task: (its number, its
        Cancel), or None while another runs."""
        if not self.busy_lock.acquire(blocking=False):
            return None
        with self.lock:
            self.job += 1
            self.current, self.worker = threading.Event(), None
            return self.job, self.current

    def _stay_awake(self):
        """Has silent audio (awake.py) keep a-Shell running for the install or
        task under way, so it goes on when the user leaves a-Shell or locks
        the iPhone, as SideInstaller's does. From the tap on: iOS lets an app
        in front start its audio. Not for a command run without the page: a
        Shortcut's has its own time from iOS."""
        with self.lock:
            self.awake_again = False
            if self.awake is None and not self.headless and ashell.is_ashell():
                self.awake = awake.hold()

    def _let_sleep(self, again=False):
        """The end of `_stay_awake`: at the end, and (`again`) from pairing on
        until the page is back in front. The page's Picture in Picture keeps
        a-Shell running then, and nothing else is to take its audio."""
        with self.lock:
            release, self.awake, self.awake_again = self.awake, None, again
        if release is not None:
            release()

    def seen(self):
        """The page is in front."""
        with self.lock:
            if self.awake_again and self.i["pairing"] is None:
                self._stay_awake()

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
        # SideStore's certificate comes while the page's Picture in Picture keeps a-Shell running.
        if not quiet and tool != "certs":
            self._stay_awake()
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
                self._let_sleep()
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
                if t["tool"] == "side":
                    self.side.again()
            if not self.i["run"]["running"]:
                self.i["pairing"] = None
        if not self.i["run"]["running"]:
            self._close_questions()

    def dismiss(self):
        with self.lock:
            if self.i["task"] and not self.i["task"]["running"]:
                self.i["task"] = None

    # ------------------------------------------------------------ the device

    def set_device_ip(self, typed):
        """Settings' Device IP, for a LocalDevVPN whose addresses were
        changed; empty, or the default, for `session.LOOPBACK`."""
        ip = state.ipv4(typed)
        if typed.strip() and not ip:
            raise Failure("That isn't an IP address. Loopback's is %s." % session_mod.LOOPBACK)
        if ip and netinfo.is_own(ip):
            raise Failure(session_mod.OWN_ADDRESS % ip)
        state.save_settings({"device_ip": "" if ip == session_mod.LOOPBACK else ip})
        with self.lock:
            self.i["device"].update(vpn=None, via=None)

    def set_proxy(self, address):
        """Settings › Proxy: an HTTP or SOCKS5 one for what siboot asks of the
        internet (`http.proxy_typed`). Nothing changes unless the internet is
        reached through it."""
        try:
            github, apple = http.try_proxy(address)
        except http.ProxyError as e:
            log("proxy: %s" % e)
            raise Failure({http.GONE: "The proxy can't be reached. Check its address and port.",
                           http.OTHER: "That isn't a proxy of this kind.",
                           http.USER: "The proxy refused the user name or password.",
                           http.CLOSED: "The proxy answers, but the internet can't be reached through it.",
                           http.LATE: "The proxy didn't answer in time."}.get(e.why)) from e
        state.save_settings({"proxy": address, "proxy_on": True})
        log("proxy: connected; GitHub %s, Apple %s" % tuple("answers" if x else "doesn't" for x in (github, apple)))
        self.refresh_catalog({})
        if github and apple:
            return "The proxy is connected."
        return "The proxy is connected, but %s doesn't answer through it." % ("Apple" if github else "GitHub")

    def turn_proxy(self, on, forget=False):
        """Off at once, and kept unless `forget`; on once it connects."""
        kept = state.settings()["proxy"]
        if on and kept:
            return self.set_proxy(kept)
        state.save_settings({"proxy": "" if forget else kept, "proxy_on": False})
        self.refresh_catalog({})
        return ""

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
                    dm = bounded(lambda: services.developer_mode(s), 10, session_mod.NO_ROUTE)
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
                s = bounded(lambda way=way: session_mod.Session(record, way), DIRECT_BOUND, "no answer")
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
                return bounded(lambda: session_mod.Session(record, where), 45, session_mod.NO_ANSWER)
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

        with self.lock:
            self.i["pairing"] = {"code": None}
        self._let_sleep(again=self.awake is not None)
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

    def _show_accounts(self):
        """The saved Apple IDs as the page shows them, `account` the one in
        use. With the lock."""
        used, listed = accounts.in_use(), []
        for a in accounts.saved():
            team = saved_team(a.home) or ("", "", None)
            listed.append({"email": a.email, "team": team[0], "team_name": team[1], "free": team[2]})
        self.i["accounts"] = listed
        self.i["account"] = next((dict(a) for a in listed if used and a["email"] == used.email),
                                 {"email": "", "team": "", "team_name": "", "free": None})

    def apple(self, account=None):
        """The signed-in Apple ID: the one in use, or `account` (a refresh's).
        Kept while its token lasts, the saved one renewed without a password,
        else a sign-in popup."""
        self.mobile.require_internet("apple")
        with self.apple_lock:
            saved = account or accounts.in_use()
            if self.apple_pair and self.apple_pair[1].token_fresh() and (
                    saved is None or self.apple_pair[1].home == saved.home):
                return self.apple_pair
            if saved is not None:
                self.status("Signing in with the saved sign-in")
                try:
                    return self._signed_in(gsa.resume(self._save_account, saved.home))
                except (gsa.Offline, gsa.Unreachable, Cancelled):
                    raise           # a password wouldn't get there either
                except Exception as e:
                    log("apple: the saved sign-in didn't work (%s); asking for the password" % e)
            return self._sign_in(saved.email if saved else "", account is not None)

    def _sign_in(self, email, only=False):
        """Asks for a password and signs in: as `email` alone with `only`,
        else as whichever Apple ID is typed, which is the one in use from
        then on. With `apple_lock`."""
        answer = self.ask("signin", "Sign in again" if only else "Sign in with your Apple ID", "Your password goes "
                          "only to Apple and is never saved.", email=email, only=only)
        if not isinstance(answer, dict):
            raise Cancelled("Sign-in cancelled.")
        if not only:
            email = str(answer.get("email") or "").strip().lower()
        password = str(answer.get("password") or "")
        if not email or not password:
            raise Cancelled("Sign-in cancelled.")

        gs, account = self.login(email, password, accounts.home_for(email))
        try:
            self._save_account(account)
            if not only:
                accounts.use(email)
        except OSError as e:
            raise Failure("Signed in, but the sign-in couldn't be kept: %s" % e)
        return self._signed_in((gs, account))

    def login(self, email, password, home):
        """(GrandSlam, Account): signs in with Apple, from the folder `home`,
        asking for a verification code when Apple does. Nothing of it is
        saved here."""
        def ask_code(prompt):
            v = self.ask("code", "Verification code", prompt.message,
                         ["%s\t%s" % (value, label) for value, label in prompt.options])
            return v if isinstance(v, str) else None

        try:
            return gsa.login(email, password, ask_code, self.status, sources.client(), home)
        except gsa.Cancelled:
            raise Cancelled("Sign-in cancelled.")

    def add_account(self):
        """Settings › Apple ID › Add an Apple ID. Its team is asked for now:
        a refresh finds the Apple ID an app was signed with by it."""
        self.mobile.require_internet("apple")
        with self.apple_lock:
            pair = self._sign_in("")
        self.team(pair)
        return "Signed in as %s." % pair[1].email

    def use_account(self, email):
        """Settings › Apple ID: what installs and the tools sign in with."""
        with self.lock:
            if self.working():
                raise Failure(BUSY)
            if accounts.find(email) is None:
                raise Failure("That Apple ID is signed out.")
            accounts.use(email)
            self._show_accounts()
            self._apple_changed()

    def _save_account(self, account):
        """Saves a sign-in, unless it was cancelled meanwhile: its Apple ID
        may be signed out by now, and would be back."""
        with self.lock:
            self.check_cancel()
            account.save()

    def _signed_in(self, pair):
        with self.lock:
            self.check_cancel()
            self.apple_pair, before = pair, self.i["account"]["email"]
            self._show_accounts()
            if self.i["account"]["email"] != before:
                self._apple_changed()
        return pair

    def portal(self, apple):
        return portal_mod.Portal(apple[0], apple[1])

    def team(self, apple):
        """The team that signs: saved, or asked once when Apple lists several."""
        saved = saved_team(apple[1].home)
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
                state.write_private(apple[1].path("team"), "%s\n%s\n%s" % (team.id, team.name,
                                                                           "free" if team.free else "paid"))
            except OSError:
                pass
            self._show_accounts()
        return team

    def sign_in_handoff(self, apple, team, cert):
        """What SideStore and Madeira take over with a sign-in."""
        gs, account = apple
        with gs.anisette_lock:
            a = gs.anisette
            identifier, adi_pb, server, serial = a.keychain_id, a.adi_pb, a.server, a.serial
        if not adi_pb:
            return None
        servers = anisette.same_kind(server)
        try:
            data = p12.pkcs12(cert.der, cert.key, cert.machine_id, "siboot")
        except Exception as e:
            log("handoff: no .p12 for the sign-in: %s" % e)
            return None
        return handoff.SignIn(account.email, account.adsid, team.id, account.xcode_token,
                              account.xcode_expiry_ms // 1000, data, cert.machine_id, identifier, adi_pb, servers,
                              serial)

    def context(self, apple, team, apps=None, watches=()):
        """`apps`, `watches`: what's on the iPhone and paired with it, read
        before (`apps_on`, `watches_of`): while an install signs, the iPhone
        may be out of reach (Pause to switch VPNs). An Apple TV's apps use
        App IDs too."""
        with self.lock:
            udid, name = self.i["device"]["udid"], self.i["device"]["name"] or "iPhone"
        return install.Context(self.portal(apple) if apple else None, team, udid, name, self.choose, self.status,
                               self.progress, watches=lambda: watches,
                               apps=lambda: None if apps is None else apps + install.as_apps(self.tv.apps()))

    def apps_on(self, s):
        """The apps on the iPhone (services.installed_apps), or None when it
        doesn't say."""
        try:
            return bounded(lambda: services.installed_apps(s), 20, session_mod.NO_ANSWER)
        except Exception as e:
            log("device: its apps weren't read: %s" % e)
            return None

    def watches_of(self, s):
        """The UDIDs of the Apple Watches paired with the iPhone."""
        try:
            found = bounded(lambda: services.paired_watches(s), 20, session_mod.NO_ANSWER)
        except Exception as e:
            log("device: its Apple Watches weren't read: %s" % e)
            return []
        log("device: %d paired Apple Watch%s" % (len(found), "" if len(found) == 1 else "es"))
        return found

    # ------------------------------------------------------------ Signing with a certificate of the user's own

    def own_certificate(self, build=None):
        """The imported certificate installs sign with (Settings › Signing), or
        None for the Apple ID; Failure when it can't sign for this iPhone, or
        can't sign `build`."""
        try:
            own = owncert.in_use(self.snapshot_device()["udid"])
        except owncert.CertificateError as e:
            raise Failure(str(e), SIGNING_GUIDE)
        if own is not None and build == catalog.SIDESTORE and not own.signs_sidestore():
            log("signing: the profile “%s” grants no app group SideStore accepts" % own.profile_name)
            raise Failure(SIDESTORE_NEEDS_GROUP, dict(SIGNING_GUIDE, steps=[
                "In Settings, under Signing, pick your Apple ID.", "Then tap Install again."]))
        return own

    def import_signing(self, files, password):
        """Settings › Signing › Import certificate. `files`: [(name, bytes)],
        what's been picked so far. What's still to pick ({"needs": …}), that
        it takes a password ({"password": why}), or {} once it's imported."""
        try:
            archive, profile, passwords = owncert.sort_files(files)
            if archive is None or profile is None:
                return {"needs": "certificate" if archive is None else "profile"}
            pair = owncert.inspect(archive, [password] if password else passwords + [""], profile)
        except owncert.WrongPassword as e:
            return {"password": str(e) if password else ""}
        except owncert.CertificateError as e:
            log("signing: not imported: %s" % e)
            raise Failure(str(e))
        return self._sign_as(pair)

    def order_certificate(self, link):
        """Settings › Signing › From sideinstaller.net: the certificate of an
        order there."""
        self.mobile.require_internet("download")
        log("signing: a certificate bought on sideinstaller.net: downloading it")
        try:
            archive, profile, passwords = owncert.from_order(link)
            self.check_cancel()
            pair = owncert.inspect(archive, passwords + [""], profile)
        except owncert.CertificateError as e:
            raise Failure(str(e))
        self._sign_as(pair)
        return "Installs sign with it now."

    def _sign_as(self, pair):
        owncert.keep(pair)
        self.signing_changed()
        return {}

    def signing_changed(self):
        """The install's steps say what signs."""
        with self.lock:
            if not self.i["run"]["running"]:
                self.i["run"] = self._run((self.i["choice"] or {}).get("build") or catalog.SIDEINSTALLER)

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
        custom = {"path": path, "name": peek.name, "bundle_id": peek.id, "version": peek.version,
                  "minimum_os": peek.minimum_os, "watch": peek.watch, "tv": peek.tv, "url": "", "sha256": "",
                  "size": os.path.getsize(path), "recognized": catalog.recognize(peek.id, catalog.holds_sidestore(names))}
        with self.lock:
            self.i["custom"] = custom
            self.i["choice"] = {"build": catalog.CUSTOM, "channel": catalog.STABLE, "version": None}
        return custom

    def _get_ipa(self, url, sha256="", name=CUSTOM_PART, what=""):
        """`url` downloaded to downloads/`name` and checked to be an IPA (and
        against `sha256` when given): its path. `what`: what the status line
        calls it."""
        self.mobile.require_internet("download")
        d = catalog.downloads_dir()
        os.makedirs(d, exist_ok=True)
        part = os.path.join(d, name)
        _, sha = catalog.fetch(url, part, self.downloading("%s · " % what if what else ""))
        if sha256 and sha256.lower() != sha:
            os.remove(part)
            raise Failure("The download doesn't match its source's checksum.")
        if not catalog.is_zip(part):
            os.remove(part)
            raise Failure("That link isn't an IPA.")
        return part

    def _downloaded_custom(self, url, sha256=""):
        """The IPA at `url`, kept as Custom (`set_custom`) with where it came
        from."""
        custom = self.set_custom(self._get_ipa(url, sha256))
        with self.lock:
            custom.update(url=url, sha256=sha256)
        return custom

    def custom_from_link(self, url):
        if not url.startswith(("https://", "http://")):
            raise Failure("Paste the IPA's full https:// link.")
        custom = self._downloaded_custom(url)
        return "%s is ready to install." % (custom["name"] or "The IPA")

    def custom_from_file(self, path):
        """An IPA a command names: a copy of it, and that file stays."""
        if not catalog.is_zip(path):
            raise Failure("That file isn't an IPA.")
        os.makedirs(catalog.downloads_dir(), exist_ok=True)
        part = os.path.join(catalog.downloads_dir(), CUSTOM_PART)
        with open(path, "rb") as f, open(part, "wb") as to:
            while True:
                self.check_cancel()
                piece = f.read(4 << 20)
                if not piece:
                    break
                to.write(piece)
        return "%s is ready to install." % (self.set_custom(part)["name"] or "The IPA")

    def keep_custom(self, prepared, tv=False):
        """A custom IPA once installed (`tv`: on an Apple TV), kept under a
        name of its own: the next one picked would take downloads/Custom.ipa's
        place, and a refresh that signs the app again needs this one. Listed
        with the other downloads."""
        with self.lock:
            src = self.i["custom"]["path"] if self.i["custom"] else ""
        if not src or not os.path.isfile(src):
            return src
        copied = install.LIVECONTAINER_ID if prepared.copy else ""      # LiveContainer's own IPA, which its copies share
        dest = self._keep_ipa(src, copied or prepared.original_id, "LiveContainer" if copied else prepared.name,
                              prepared.version, tv)
        with self.lock:
            if self.i["custom"] and self.i["custom"]["path"] == src:
                self.i["custom"]["path"] = dest
        return dest

    def _keep_ipa(self, src, original_id, name, version, tv=False):
        """The IPA at `src` kept as the one of the app `original_id`, in place
        of the last one of it: where it is then. An Apple TV app can have the
        identifier of the iPhone's."""
        dest = os.path.join(catalog.downloads_dir(), "%s (%s).ipa" % ("Apple TV" if tv else "Custom",
                                                                      original_id.replace("/", "-")))
        if os.path.abspath(src) != os.path.abspath(dest):
            try:
                os.replace(src, dest)
            except OSError as e:
                log("install: %s stays at %s (%s)" % (name, src, e))
                return src
        catalog.keep_info(dest, {"build": catalog.CUSTOM, "channel": catalog.STABLE, "version": version,
                                 "key": "", "size": os.path.getsize(dest), "sha256": "",
                                 "name": "%s (Apple TV)" % name if tv else name})
        return dest

    def ipa_of(self, entry, tv=False):
        """The IPA `entry` was signed from (`tv`: for an Apple TV). One that's
        gone (Downloads lets the user delete it to make room) is downloaded
        again where its source, or its release, still has that version
        (BariStore's)."""
        if os.path.isfile(entry.ipa):
            return entry.ipa
        log("refresh: the IPA of %s is gone; looking for %s again" % (entry.name, entry.version))
        app, build = entry.source_id(), catalog.from_key(entry.build)
        with self.lock:
            listed = [v for a in self.i["catalog"] if a["bundle_id"] == app for v in a["versions"]]
        places = [(entry.url, entry.sha256)] + [(v["url"], v.get("sha256") or "") for v in listed
                                                if v["version"] == entry.version]
        if build and build != catalog.CUSTOM:
            try:
                places += [(r.url, r.sha256 or "") for r in catalog.versions(
                    build, entry.channel or catalog.STABLE, self.this_ios()[0] or "27.0")
                    if r.version == entry.version and not r.zipped]
            except catalog.CatalogError as e:
                log("refresh: its releases weren't read: %s" % e)
        tried = [""]
        for url, sha256 in places:
            if url in tried:
                continue
            tried.append(url)
            try:
                part = self._get_ipa(url, sha256, AGAIN_PART, entry.name)
                its = bundle.peek(part)
            except Cancelled:
                raise
            except Exception as e:
                log("refresh: not from %s: %s" % (catalog.host_of(url), e))
                continue
            if (its.id, its.version, its.tv) == (app, entry.version, tv):
                entry.ipa = self._keep_ipa(part, app, entry.name, entry.version, tv)
                return entry.ipa
            log("refresh: %s has %s %s now" % (catalog.host_of(url), its.id, its.version))
            os.remove(part)
        if not entry.version:
            raise Failure("its IPA is gone. Install it again from the Install tab")
        raise Failure("its IPA is gone, and siboot found version %s nowhere. Install it again from the Install tab" %
                      entry.version)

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
        if c["build"] == catalog.CUSTOM and custom.get("tv"):
            raise Failure(appletv.FOR_TV % custom["name"])
        started_job = self._start()
        if started_job is None:
            raise Failure(BUSY)
        number, cancel = started_job
        self._stay_awake()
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
                self._let_sleep()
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

    def get_build(self, build, c, ios, blocked=""):
        """The IPA of one of SideInstaller's builds: the newest (or the version
        picked under Advanced), downloaded unless it's kept already. When the
        newest can't be asked for (GitHub blocked, or no internet), the copy
        kept from an earlier install is installed. `blocked`: what to do where
        GitHub is, when it isn't what an install here takes. (path, Release or
        None)"""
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
                if catalog.BETA and build == catalog.SIDEINSTALLER:
                    raise Failure(str(e))
                raise Failure("%s Where GitHub is blocked: %s" % (e, blocked or (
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
        where Mobile Data Mode has its own steps, nor with an imported
        certificate, which needs nothing from Apple."""
        return (state.settings()["pause_for_vpn"] and not owncert.chosen() and not self.mobile.on and
                not netinfo.links().mobile_only)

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
        kept = self.customizer.kept(build)
        choices = kept.choices()
        if build == catalog.CUSTOM:
            made_for = custom["name"] or "The app", choices["minimum_os"] or custom.get("minimum_os") or ""
        else:
            made_for = catalog.NAMES[build], str(catalog.minimum_ios(build) or "")
        # Until it's connected only the kernel tells this iPhone's iOS, sure in its first number alone.
        why = catalog.ios_problem(made_for[0], ashell.ios_text(), made_for[1], major=True)
        if why:
            raise Failure(why)
        own = self.own_certificate(custom["recognized"] if build == catalog.CUSTOM else build)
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
        if own is not None:
            own = self.own_certificate()        # now that it's known which iPhone this is
        # Now, while it's connected: signing may ask which App IDs are free, and a lost answer whether it's here.
        there = self.apps_on(session)
        watches = self.watches_of(session) if choices["watch"] and own is None else []
        self.set_step("connect", DONE)

        # 4 · Sign in to Apple ID.
        self.set_step("signin", ACTIVE)
        switched, apple, team = False, None, None
        if own is not None:
            log("install: signing with an imported certificate: no Apple ID sign-in")
        elif self.pauses_for_vpn():
            if session.direct:
                log("install: Pause to switch VPNs: not needed, as this iPhone was reached with no VPN")
            else:
                self.wait_for_own_vpn()
                switched = True
        if own is None:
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
        ctx = self.context(apple, team, there, watches)
        entry = self._place_of(custom["bundle_id"] if build == catalog.CUSTOM else catalog.BUNDLE_IDS[build],
                               made_for[0], choices, team, there) if own is None else None
        try:
            sh = install.shared(ctx) if own is None else None
        except (install.InstallError, portal_mod.PortalError) as e:
            raise sign_failure(e)
        known = (custom or {}).get("recognized") if build == catalog.CUSTOM else build
        if build == catalog.CUSTOM and own is None:
            cost = install.app_id_cost(
                sh, "com.kdt." + choices["copy"] if choices["copy"] else choices["bundle_id"] or custom["bundle_id"], team,
                entry.bundle_id if entry else choices["app_id"], [] if choices["copy"] else bundle.part_ids(
                    ipa, choices["own_ids"], bool(watches), choices["removed"]))
            self.set_step("sign", WAITING)
            self.ask_app_id(custom["name"], cost)
            self.set_step("sign", ACTIVE)
        no_watch, installed_now, renewed = "", False, False
        while not installed_now:
            try:
                prepared = install.sign(ctx, sh, ipa, known, record, kept, own, entry)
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
                    session = self._install(session, prepared, there, lambda stage, pct: self.progress(
                        "%s %d%%" % ("Uploading" if stage == "Uploading" else "Installing", pct), pct))
                    installed_now = True
                except install.TooManyApps as e:
                    raise Failure(str(e), TOO_MANY_APPS)
                except install.SharedProfileRefused as e:
                    self.set_step("install", WAITING)
                    self._own_ids_instead(prepared, e)
                    kept.change({"own_ids": True})
                    self.set_step("install", PENDING)
                    if switched:
                        self.wait_for_own_vpn()
                    self.set_step("sign", ACTIVE)
                    continue
                except install.CertificateRefused as e:
                    if renewed:
                        raise Failure(str(e))
                    self.set_step("install", WAITING)
                    self._certificate_refused(own, e)
                    self.set_step("install", PENDING)
                    if switched:
                        self.wait_for_own_vpn()
                    self.set_step("sign", ACTIVE)
                    try:
                        install.renew_certificate(ctx, sh)
                    except (install.InstallError, portal_mod.PortalError) as why:
                        raise sign_failure(why)
                    renewed = True
                    continue
                except install.ProfileBanned as e:
                    raise Failure(str(e) if own is None else OWN_BANNED)
                except install.InstallError as e:
                    raise Failure(str(e))
                no_watch = self._onto_watch(session, prepared, team)
            finally:
                install.discard_signed()
        self.set_step("install", DONE)

        # 8 · Finish setup.
        self.set_step("finish", ACTIVE)
        self.status("Handing over the pairing")
        notes = []
        if prepared.build and record is not None:
            if own is not None:
                sign_in = None      # there's none to hand over
            elif prepared.build == catalog.SIDEINSTALLER:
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
        if no_watch:
            notes.append(no_watch)
        elif prepared.watch_apps and choices["watch"] and own is None:
            notes.append("Its Apple Watch app was left out: no paired Apple Watch was found.")
        elif prepared.watch_apps:
            notes.append("Its Apple Watch app was left out. To have it on your Watch too, turn on Install on Apple Watch "
                         "under Customize and install it again.")
        if build == catalog.CUSTOM:
            ipa = self.keep_custom(prepared)
        signed_by = own.id if own is not None else ""
        trust = all((e.team, e.signed_by) != (own.team if own else team.id, signed_by) for e in install.installed())
        if own is not None:
            # iOS checks a paid account's certificate by itself.
            trust = trust and own.needs_trust() and (own.developer() if own.kind == owncert.ENTERPRISE else True)
        install.remember(install.Installed(
            bundle_id=prepared.bundle_id, original_id=prepared.original_id, name=prepared.name,
            version=prepared.version, build=prepared.build or "",
            shown_version=prepared.shown_version if prepared.shown_version != prepared.version else "",
            channel=c["channel"], ipa=ipa, team=own.team if own else team.id, cert_serial=prepared.cert_serial,
            signed_by=signed_by, expires=prepared.expires, installed_at=install.now(), number=prepared.number,
            ids=prepared.ids, groups=prepared.groups, copy=prepared.copy, reused=prepared.reused,
            watch_until=prepared.expires if prepared.for_watch and not no_watch else 0,
            url=release.url if release is not None and not release.zipped else (custom or {}).get("url", "")
            if build == catalog.CUSTOM else "",
            sha256=(release.sha256 or "") if release is not None else (custom or {}).get("sha256", "")
            if build == catalog.CUSTOM else ""))
        try:
            kept.copy_to(customize.of_installed(prepared.bundle_id))
            self._leave_watch(prepared.bundle_id, no_watch)
        except OSError as e:
            log("install: what was customized isn't kept for a refresh: %s" % e)
        install.places_seen(self.apps_on(session) or [])
        if own is None:
            install.tidy_profiles(session, team.id)
        with self.lock:
            self.i["apps"] = self.i["targets"] = self.i["jit_apps"] = None
            self._apple_changed()
        self.set_step("finish", DONE)
        if release is not None:
            log("install: %s %s installed as %s" % (catalog.NAMES[build], release.version, prepared.bundle_id))
        lc_certificate = None
        if prepared.build == catalog.LIVECONTAINER or prepared.original_id == "com.kdt.livecontainer":
            try:
                password = os.urandom(16).hex() if own else sh.cert.machine_id
                signer = (own.cert, own.key) if own else (sh.cert.der, sh.cert.key)
                lc_certificate = livecontainer_certificate_url(p12.pkcs12(*signer, password, "siboot"), password)
            except Exception as e:
                log("install: no certificate link for LiveContainer: %s" % e)
        return {"title": "%s is installed" % prepared.name, "notes": notes, "trust": trust,
                "open": catalog.URL_SCHEMES.get(prepared.build) if prepared.build else None,
                "lc_certificate": lc_certificate}

    def _place_of(self, original_id, name, choices, team, there):
        """The app on this iPhone an install takes the place of when that's not
        told by its identifier: the same app, installed under another app's App
        ID (`Installed.reused`). None for any other install. Failure when the
        App ID picked for it is some other app's now."""
        if choices["copy"]:
            return None
        here, picked = install.signed_for(there or [], team.id), choices["app_id"]
        if picked:
            e = next((x for x in install.installed() if x.bundle_id == picked), None)
            if e is not None and e.original_id == original_id:
                return e
            on_tv = self.tv.names(team.id).get(picked)
            if picked in here or on_tv:
                raise Failure("%s has the App ID that was picked for %s. Pick another one under Customize." % (
                    e.name if e is not None else on_tv or picked, name))
            return None
        e = install.under_another(original_id, team.id) if not choices["bundle_id"] else None
        return e if e is not None and (there is None or e.bundle_id in here) else None

    def ask_app_id(self, name, cost):
        """Asks before an install takes one of a free Apple ID's App IDs
        (`cost`: install.app_id_cost's). With none left, signing asks for one
        to take the place of (install.fit_app_ids)."""
        if not cost or not cost[1]:
            return
        new, left, nxt = cost
        when = " Another frees up on %s." % day(nxt) if nxt else ""
        if not self.confirm("Use an App ID?", "%s uses %d of your %d App IDs left this week.%s" % (name, new, left, when),
                            "Install"):
            raise Cancelled("Install cancelled.")

    def _own_ids_instead(self, prepared, why):
        """Asks whether to give each extension an App ID of its own, after iOS
        (or tvOS) refused them on the app's profile. Failure, with what it
        said, when the user would rather not."""
        log("install: %s: with %d extension(s) on the app's profile" % (why, prepared.sharing))
        many = "%s has %d extensions signed with the app's own profile, and it was refused that way. With an App ID each " \
               "they may work: that takes %d more of your App IDs. Or leave extensions out under Customize."
        one = "%s has an extension signed with the app's own profile, and it was refused that way. With an App ID of its " \
              "own it may work: that takes one more of your App IDs. Or leave it out under Customize."
        n = prepared.sharing
        pick = self.choose("Its extensions were refused", one % prepared.name if n == 1 else many % (prepared.name, n, n),
                           [OWN_IDS])
        if pick != OWN_IDS:
            raise Failure(str(why))
        log("install: signing it again, with an App ID for each extension")

    def _certificate_refused(self, own, why):
        """Asks whether to make a new certificate, after iOS (or tvOS) refused
        the one that signed the app. Failure when the user would rather not,
        and for one of their own (`own`), which siboot can't replace."""
        if own is not None:
            raise Failure(OWN_REFUSED)
        if self.choose("Its certificate was refused",
                       "It was revoked or has run out. If the date on this device is wrong, set it right first and try "
                       "again. Otherwise siboot can revoke it and make a new one. Apps signed with it stop opening until "
                       "they're signed again.", [NEW_CERTIFICATE]) != NEW_CERTIFICATE:
            raise Failure(str(why))

    def _install(self, session, prepared, there, status, again=None):
        """Installs a signed app (install.install): the session that's open
        after it, a new one when iOS's answer was lost with the old. `there`:
        the apps on the iPhone before. `again`: opens another session with the
        device it's for, when that isn't this iPhone."""
        opened, drop = [], self.drop_session if again is None else lambda: None

        def landed():
            # The app is only looked for: a second install would get in the way of the one iOS may still be at.
            self.show("Checking whether it was installed")
            if there is None:
                return False
            end = time.monotonic() + confirm_for(os.path.getsize(prepared.ipa))
            drop()
            while True:
                try:
                    s = again() if again else self.device()
                    if install.landed(prepared, there, bounded(lambda: services.installed_apps(s), 12,
                                                               session_mod.NO_ANSWER)):
                        opened.append(s)
                        services.clear_staging(s)
                        return True
                except Exception as e:
                    log("install: the app wasn't looked for: %s" % e)
                    drop()
                if self.stopped() or time.monotonic() >= end:
                    return False
                time.sleep(CONFIRM_EVERY)

        install.install(session, prepared, status, landed)
        return opened[0] if opened else session

    def _onto_watch(self, session, prepared, team, alone=False):
        """Puts the Apple Watch app of what was just installed on the paired
        Watch: why it isn't there, in words, or "". A paid team's gets there by
        itself, from the iPhone's copy, unless that wasn't installed with it
        (`alone`); watchOS takes no free one's so."""
        if not prepared.for_watch or not team.free and not alone:
            return ""
        installing = lambda: self.show("Installing on your Apple Watch")
        installing()
        return install.put_on_watch(session, prepared, lambda: self.show("Tap Trust on your Apple Watch"), installing)

    @staticmethod
    def _leave_watch(bundle_id, why):
        """A Watch too old for the app `bundle_id` isn't sent it again."""
        if why == install.WATCH_TOO_OLD:
            customize.of_installed(bundle_id).change({"watch": False})

    # ------------------------------------------------------------ Tools

    def load_apps(self):
        """Tools › Sideloaded apps: apps installed with a profile, each with its
        profiles, the one that expires last first, and the profiles no app
        here runs on (`unused`). My apps shows the ones siboot installed
        (`by_siboot`), which can all be refreshed: a new profile needs no IPA,
        and signing again uses the one siboot kept."""
        s = self.device_for_tool()
        self.status("Reading the iPhone's apps and profiles")
        apps = services.installed_apps(s)
        install.places_seen(apps)
        try:
            profiles = [profile_facts(p) for p in install.profiles_on(s)]
        except Exception as e:
            log("apps: no profiles (%s)" % e)
            profiles = []
        profiles.sort(key=lambda p: -p["expires"])
        kept = install.installed()
        listed, used = [], []
        for a in apps:
            if a.get("ProfileValidated") is not True or _text(a, "SignerIdentity") == \
                    "Apple iPhone OS Application Signing":
                continue
            bid = _text(a, "CFBundleIdentifier")
            app_id = _text(a.get("Entitlements"), "application-identifier")
            own_profiles = [p for p in profiles if p["app_id"] and (
                p["app_id"] == app_id or p["app_id"].endswith("." + bid) or
                (p["app_id"].endswith("*") and app_id.startswith(p["app_id"][:-1])))]
            used += own_profiles
            expires = own_profiles[0]["expires"] if own_profiles else 0
            record = next((e for e in kept if e.bundle_id == bid), None)
            if record and record.signed_by and record.expires:
                expires = min(expires, record.expires)      # its certificate may run out before its profile
            version = _text(a, "CFBundleShortVersionString")
            # One changed on the Customize page isn't the version updates are compared with.
            own = record.version if record and record.shown_version == version else version
            listed.append({"bundle_id": bid, "name": display_name(a), "version": version, "own_version": own,
                           "app_id": app_id, "expires": expires, "refreshable": record is not None,
                           "by_siboot": record is not None, "build": record.build if record else "",
                           "original_id": record.original_id if record else "", "profiles": own_profiles,
                           "reused": bool(record and record.reused), "copy": record.copy if record else "",
                           "watch_until": record.watch_until if record else 0})
        listed.sort(key=lambda a: (a["expires"], a["name"]))
        self._keep(apps=listed, unused=[p for p in profiles if p not in used])
        return ""

    def refresh(self, only=None, again=False):
        """Refreshes apps siboot installed: a new profile when it's signed with
        the certificate siboot signs with, else signed and installed again
        from the IPA it was installed from. Each with what signed it, an
        Apple ID or an imported certificate: its identifier depends on it. Only
        the Apple IDs' need Apple. `again`: signed and installed again whatever
        a new profile would do (My apps › Sign again)."""
        entries = [e for e in install.installed() if only is None or e.bundle_id == only]
        if not entries:
            raise Failure("siboot didn't install this app, so it has no IPA to sign it again from." if only else
                          "siboot hasn't installed an app yet: there's nothing to refresh.")
        return self._put_again(entries, "Refreshed", again=again)

    def update_apps(self, only=None):
        """My apps › Update all: each app siboot installed that a source has a
        newer version of, downloaded, signed as it was (the same identifier,
        signer and Customize choices) and installed in its place."""
        entries = {e.bundle_id: e for e in install.installed()}
        with self.lock:
            listed, apps = self.listing()[0], self.i["apps"]
        offered = {u["bundle_id"]: u for u in sources_updates(listed, on_iphone(listed, entries.values(), apps), entries)
                   if u["mine"] and only in (None, u["bundle_id"])}
        if not offered:
            raise Failure("Your apps are up to date.")
        return self._put_again([entries[i] for i in offered], "Updated", offered)

    def _put_again(self, entries, did, updates=None, again=False):
        """A refresh, or an update to what `updates` offers (by bundle ID), of
        `entries`: what became of them, in words that start with `did`."""
        session = self.device_for_tool()
        there = self.apps_on(session)
        here = {_text(a, "CFBundleIdentifier") for a in there or []}
        gone = [e.bundle_id for e in entries if here and e.bundle_id not in here]
        if gone:
            log("refresh: gone from the iPhone, so forgotten: %s" % ", ".join(gone))
            install.save([e for e in install.installed() if e.bundle_id not in gone])
            for bundle_id in gone:
                customize.of_installed(bundle_id).forget()
            entries = [e for e in entries if e.bundle_id not in gone]
        done, failed = [], []
        groups = self.signers(entries)
        for account, group in groups:
            try:
                if not self._refresh(account, group, done, failed, there, updates, again):
                    break           # no connection to Apple, which the others need too
            except Cancelled:
                raise
            except Exception as why:
                if len(groups) == 1:
                    raise
                failed.append("%s: %s" % (", ".join(e.name for e in group), why))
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
            return "%s %s." % (did, ", ".join(done) if done else "nothing")
        raise Failure("%s %d of %d. %s" % (did, len(done), len(entries), " ".join(failed)))

    def signers(self, entries):
        """`entries` by what refreshes them, [(account, entries)]: an imported
        certificate (None), the Apple ID whose team signed the app, or the one
        in use when no saved one's did (SideInstaller has only that one)."""
        used, by_team = accounts.in_use(), {}
        for a in accounts.saved():
            team = saved_team(a.home)
            if team and (team[0] not in by_team or a.email == used.email):
                by_team[team[0]] = a
        groups = {}
        for e in entries:
            a = None if e.signed_by else by_team.get(e.team, used)
            groups.setdefault((not e.signed_by, a.home if a else ""), (a, []))[1].append(e)
        return [groups[k] for k in sorted(groups)]

    def _refresh(self, account, entries, done, failed, there=None, updates=None, again=False):
        """Refreshes `entries`, which one Apple ID signed (or imported
        certificates did): the names of those that worked into `done`, what
        became of the others into `failed`. False when Apple can't be reached
        any more. `there`: the apps on the iPhone; `updates`, `again`: as
        _put_again's and refresh's."""
        ctx, sh, updates = self.context(None, None), None, updates or {}
        if not entries[0].signed_by:
            self.mobile.require_internet("refresh")
            apple = self.apple(account)
            watches = self.watches_of(self.device_for_tool()) if any(
                customize.of_installed(e.bundle_id).choices()["watch"] for e in entries) else []
            ctx = self.context(apple, self.team(apple), there, watches)
            sh = install.shared(ctx)
        # As before an install's last steps: the tunnel may have closed meanwhile.
        session, record = self.device_for_tool(), flow.load_record()
        for entry in entries:
            self.status(("Updating %s" if updates else "Refreshing %s") % entry.name)
            try:
                own = self.signer_of(entry, ctx.udid) if entry.signed_by else None
                if own is None and entry.team not in ("", ctx.team.id):
                    # Signed for this one it would be another app, and take one of its App IDs.
                    raise Failure("it's signed for team %s. Add that team's Apple ID in Settings to refresh it, or "
                                  "install it again from the Install tab." % entry.team)
                update, notes = updates.get(entry.bundle_id), []
                if update is not None:
                    session = self._update(ctx, sh, session, record, entry, own, there, update, notes)
                else:
                    try:
                        if again:
                            raise install.InstallError("asked for")
                        app = next((a for a in there or [] if _text(a, "CFBundleIdentifier") == entry.bundle_id), None)
                        entry.expires = install.refresh_profile(ctx, session, sh, entry, own, app)
                        self._refresh_watch(ctx, sh, session, record, entry, notes)
                    except install.InstallError as why:
                        log("refresh: %s needs signing again: %s" % (entry.name, why))
                        session = self._sign_again(ctx, sh, session, record, entry, own, there, self.ipa_of(entry), notes)
                done.append(entry.name)
                install.remember(entry)
                failed += ["%s: %s" % (entry.name, n) for n in notes]
            except Cancelled:
                raise
            except portal_mod.Lost as e:
                failed.append(e.words(" while refreshing %s" % entry.name))
                return False
            except Exception as e:
                failed.append("%s: %s" % (entry.name, e))
        if not entries[0].signed_by:
            install.tidy_profiles(session, ctx.team.id)
        install.places_seen(self.apps_on(session) or [])
        return True

    def _sign_again(self, ctx, sh, session, record, entry, own, there, ipa, notes):
        """Signs the app `entry` from `ipa` as it was, and installs it in its
        place. The session that's open after it; `entry` says what it is then,
        `notes` gets what went wrong with its Apple Watch app."""
        try:
            prepared = install.sign(ctx, sh, ipa, catalog.from_key(entry.build), record,
                                    customize.of_installed(entry.bundle_id), own, entry)
            if prepared.bundle_id != entry.bundle_id:
                raise Failure("what signs it now would install it as another app (%s). Install it again "
                              "from the Install tab" % prepared.bundle_id)
            session = self._install(session, prepared, there, lambda stage, pct: self.progress(
                "%s %d%%" % (stage, pct), pct))
            entry.now_as(prepared, own.id if own else "")
            if prepared.for_watch:
                why = self._onto_watch(session, prepared, ctx.team)
                notes += [why] if why else []
                entry.watch_until = 0 if why else prepared.expires
                self._leave_watch(entry.bundle_id, why)
        except (install.CertificateRefused, install.ProfileBanned) as e:
            if own is None:
                raise
            raise Failure(OWN_BANNED if isinstance(e, install.ProfileBanned) else OWN_REFUSED)
        finally:
            install.discard_signed()
        return session

    def _refresh_watch(self, ctx, sh, session, record, entry, notes):
        """Signs the Apple Watch app of `entry` again and sends it to the
        Watch, once it has less than WATCH_EARLY left, or when it has yet to
        get there: watchOS takes no new profile alone. The iPhone's app,
        refreshed already, stays as it is."""
        if entry.signed_by or not customize.of_installed(entry.bundle_id).choices()["watch"] or not ctx.watches() or \
                entry.watch_until > install.now() + WATCH_EARLY:
            return
        try:
            prepared = install.sign(ctx, sh, self.ipa_of(entry), catalog.from_key(entry.build), record,
                                    customize.of_installed(entry.bundle_id), None, entry)
            why = self._onto_watch(session, prepared, ctx.team, True)
        except (Cancelled, portal_mod.Lost):
            raise
        except Exception as e:
            why = "Its Apple Watch app wasn't refreshed: %s" % e
        finally:
            install.discard_signed()
        if why:
            notes.append(why)
            self._leave_watch(entry.bundle_id, why)
        else:
            entry.watch_until = prepared.expires

    def _update(self, ctx, sh, session, record, entry, own, there, update, notes):
        """Puts the version `update` offers in the place of `entry`, and keeps
        its IPA in place of the old one's once it's there. The session that's
        open after it."""
        app = self._source_app(update["key"])
        v = next((v for v in app["versions"] if v["url"] == update["url"]), None)
        if v is None:
            raise Failure("that version is no longer listed")
        part = self._get_ipa(v["url"], v.get("sha256") or "", AGAIN_PART, entry.name)
        try:
            its = bundle.peek(part)
            inside = catalog.holds_sidestore(bundle.names(part))
            if its.id != entry.source_id() or its.tv or (
                    catalog.recognize(its.id, inside) or "") != entry.build and not entry.copy:
                raise Failure("its source has another app now (%s). Install it from the Sources tab to go on with it" %
                              its.name)
            session = self._sign_again(ctx, sh, session, record, entry, own, there, part, notes)
            entry.ipa = self._keep_ipa(part, entry.source_id(), "LiveContainer" if entry.copy else entry.name, its.version)
            entry.url, entry.sha256, entry.installed_at = v["url"], v.get("sha256") or "", install.now()
            entry.jit_requests, entry.jit_read = [], False
        finally:
            if os.path.isfile(part):
                os.remove(part)
        return session

    def signer_of(self, entry, udid):
        """The imported certificate that refreshes `entry`: the one it's signed
        with or, once that has run out or is gone, the one chosen in
        Settings."""
        try:
            return owncert.usable(entry.signed_by, udid)
        except owncert.CertificateError as e:
            other = owncert.chosen()
            if other in ("", entry.signed_by):
                raise
            log("refresh: %s: %s Signing it with the certificate chosen in Settings" % (entry.name, e))
            return owncert.usable(other, udid)

    def delete_app(self, bundle_id):
        s = self.device_for_tool()
        self.status("Deleting the app")
        services.uninstall(s, bundle_id)
        install.save([e for e in install.installed() if e.bundle_id != bundle_id])
        customize.of_installed(bundle_id).forget()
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
        if not portal_mod.signs_with(key, apple[1].home) and not self.confirm(
                "Use SideStore's certificate?", "siboot will sign with “%s” (…%s). Nothing is revoked."
                % (cert.name, cert.serial[-6:]), "Use it"):
            raise Failure("Nothing changed.")
        return self._sign_with(cert, key, apple[1].home)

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
        return self._sign_with(cert, key, apple[1].home)

    def _sign_with(self, cert, key, home):
        """Signs with `key`, Apple's `cert`, from now on, for the Apple ID in
        `home`. Nothing is revoked."""
        if portal_mod.signs_with(key, home):
            return "siboot already uses “%s”." % cert.name
        self.check_cancel()
        portal_mod.use_key(key, home)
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
        found = self._targets(s)
        listed = [{"target": t.name, "bundle_id": bid, "name": shown, "copies": handoff.copies(shown, found) > 1}
                  for t, bid, shown in found]
        self._keep(targets=listed)
        return ""

    def _targets(self, s):
        """The apps on the iPhone that read a pairing file; one siboot installed
        is told by what it is, not by its bundle ID (a reused App ID)."""
        return handoff.match_targets(services.installed_apps(s), {e.bundle_id: e.original_id for e in install.installed()
                                                                  if e.reused})

    def write_pairing(self, only=None):
        s = self.device_for_tool()
        record = flow.load_record()
        if record is None:
            raise Failure(not_paired())
        found = self._targets(s)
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

    def load_app_ids(self, here=False):
        """Tools › Entitlements, and Customize's App ID: the team's App IDs.
        `here`: with this iPhone connected first, which says which of them are
        free (`users_of`)."""
        if here:
            self.device_for_tool()
        apple = self.apple()
        self.developer.read("app_ids", self.portal(apple), self.team(apple))
        return ""

    def near(self):
        """The session with this iPhone, a new one where that opens without a
        question; None when there's none to have."""
        with self.session_lock:
            s = self.session
        if s is not None or self.snapshot_device()["reach"] not in (DIRECT, BACKUP):
            return s
        asked = getattr(self.local, "mobile", None)
        try:
            self.mobile.begin("Reading the iPhone", quiet=True)
            return self.device()
        except Cancelled:
            raise
        except Exception as e:
            log("device: not connected, and nobody asked for it: %s" % e)
            return None
        finally:
            self.local.mobile = asked

    def users_of(self, team, identifiers):
        """Which app each of the team's App IDs belongs to: {identifier: its
        name, "" for a free one}. An iPhone that's connected says it for
        sure; without it, siboot only knows of the apps it installed, and says
        nothing of the other App IDs. An Apple TV isn't asked: siboot knows
        what it put there."""
        s = self.near()
        apps = self.apps_on(s) if s is not None else None
        names = {e.bundle_id: e.name for e in install.installed() if e.team == team and not e.signed_by}
        if apps is not None:
            here = install.signed_for(apps, team)
            names = {_text(a, "CFBundleIdentifier"): display_name(a) for a in apps
                     if _text(a, "CFBundleIdentifier") in here}
        names = dict(self.tv.names(team), **names)
        users = {i: install.user_of(i, names) for i in identifiers}
        return {i: names[u] if u else "" for i, u in users.items() if u or (apps is not None and "*" not in i)}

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
                          "jit_auto": jit.choose(display_name(a), known_as(_text(a, "CFBundleIdentifier")),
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
        return self._start_jit(s, bundle_id, name,
                               jit.choose(name, known_as(bundle_id), jit_requests_of(bundle_id), self.facts, chosen))

    def _start_jit(self, s, bundle_id, name, script, arguments=(), js=None):
        """An app started with `script`: one of siboot's, or the user's own
        (`js`, else the one the pick names), whose errors come after the task's
        end."""
        if js is None and script.startswith(jsjit.PREFIX):
            js = script[len(jsjit.PREFIX):], jsjit.source(script) or ""
        if js is not None:
            js = jsjit.Script(*js, txm=self.facts is None or jit.has_txm(self.facts), failed=lambda error, own=js[0]: self.note(
                "jit", "JIT for %s" % name, "%s stopped: %s" % (own, error))).checked()
        record = flow.load_record()
        # A served app's own tunnel goes through Mobile Data Mode too: on mobile
        # data alone, Airplane Mode is asked for again before it opens.
        return jit.enable(s, lambda: self._dial(record), bundle_id, name, self.status, script, arguments, js)

    def add_scripts(self, files):
        """JIT scripts of the user's own (device/jsjit.py)."""
        if not files:
            raise Failure("Choose a .js script first.")
        try:
            for name, data in files:
                jsjit.add(name, data)
        finally:
            with self.lock:
                self.i["scripts"] = jsjit.listed()

    def remove_script(self, name):
        """One of them is gone; the apps that had it are on Auto again."""
        jsjit.remove(name)
        picks = state.settings()["jit_scripts"]
        state.save_settings({"jit_scripts": {k: v for k, v in picks.items() if v != jsjit.PREFIX + name}})
        with self.lock:
            self.i["scripts"] = jsjit.listed()

    def quit_jit(self, bundle_id):
        """Quits an app siboot serves, on that app's own tunnel: whatever task
        runs goes on."""
        for a in jit.sessions():
            if a.bundle_id == bundle_id:
                try:
                    a.quit()
                except Exception as e:
                    log("jit: couldn't quit %s: %s" % (a.name, e))
                    raise Failure("siboot couldn't quit %s. Close it in the App Switcher." % a.name)

    def jit_device(self):
        return self.developer_device("JIT")

    def developer_device(self, what):
        """The iPhone's services with the developer disk image on it, which
        `what` needs (downloaded once, asked first)."""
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
                if not self.confirm("Download the Developer Disk Image?", "%s needs it on this iPhone. siboot "
                                    "downloads it once%s." % (what, mb), "Download"):
                    raise Cancelled("%s cancelled." % what)
            # Downloaded or not, Apple signs it for this iPhone.
            self.mobile.require_internet("disk image")
        if jit.ensure_ddi(s, sources.client(), self.progress, size):
            # debugserver appears with the image: RSD is asked again.
            s = self.services_again(s)
        return s

    def hand_over(self, s):
        """`s` is kept by another from here on (a location that's held): the
        next task opens a tunnel of its own."""
        with self.session_lock:
            if self.session is s:
                self.session = None

    def lc_id(self, s):
        """LiveContainer's identifier on the iPhone (the first one: its copies
        share its apps), else the one siboot installed."""
        ids = {_text(a, "CFBundleIdentifier"): known_as(_text(a, "CFBundleIdentifier")).lower() + "."
               for a in services.installed_apps(s)}
        lc = next((i for start in ("com.kdt.livecontainer.", "com.kdt.livecontainer") for i, known in ids.items()
                   if known.startswith(start)), None) or next(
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
        the one the app has in LiveContainer's own settings, else
        LiveContainer's (Universal: its apps ask through its process)."""
        s = self.jit_device()
        lc = self.lc_id(s)
        before = (lcapps.saved() or {"apps": []})["apps"]
        self.status("Reading LiveContainer")
        afc = services.app_container(s, lc, False)
        try:
            a = lcapps.find(afc, bundle_id, before)
            its = lcapps.script(afc, a["folder"]) if a is not None and a["script"] else ""
            if a is not None:
                lcapps.give_container(afc, a["folder"], a["bundle_id"])
        finally:
            afc.close()
        if a is None:
            raise Failure("LiveContainer doesn't have %s, or hides or locks it." % bundle_id.strip())
        chosen = script or state.settings()["jit_scripts"].get(lcapps.PREFIX + a["bundle_id"]) or None
        script = jit.choose(a["name"], lc, [], self.facts, chosen)
        js = ("LiveContainer's script for %s" % a["name"], its) if its and not chosen and script != jit.DETACH else None
        return self._start_jit(s, lc, a["name"], script, ["-selected", a["folder"]], js)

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

    def refresh_catalog(self, said=None):
        """Reads the sources again. `said`: their list changed, and this is
        what new ones just said ({} for nothing), so a round that's under way
        is followed by another."""
        with self.lock:
            if self.i["refreshing"]:
                if said is not None:
                    self.read_sources = dict(self.read_sources or {}, **said)
                return
            self.i["refreshing"] = True

        def fetch(said):
            while True:
                try:
                    listed, kept = sources.refresh(said)
                    news = sources.cached_news()
                except Exception as e:
                    log("sources: the refresh failed: %s" % e)
                    listed, kept, news = self.i["catalog"], sources.sources(), self.i["news"]
                with self.lock:
                    self.i.update(catalog=listed, sources=kept, news=news)
                    said, self.read_sources = self.read_sources, None
                    if said is None:
                        self.i["refreshing"] = False
                        return

        threading.Thread(target=fetch, args=(said,), daemon=True, name="sources").start()

    def _change_sources(self, how, said=None):
        """Changes the saved list; what it holds then is shown at once, and the
        sources are read again (not when `said` is False: nothing they say
        changes)."""
        listed = sources.change(how)
        with self.lock:
            errors = {s["url"]: s["error"] for s in self.i["sources"]}
            self.i["sources"] = [dict(s, error="" if s["off"] else errors.get(s["url"], "")) for s in listed]
        if said is not False:
            self.refresh_catalog(said or {})

    def add_source(self, url):
        url = sources.link_of(url)
        if url is None:
            raise Failure("That isn't a source link. Paste the whole https:// address of the source.")
        have = next((s for s in sources.sources() if s["url"] == url), None)
        if have is not None and have["off"]:
            return self.set_source(url, off=False)
        if have is not None:
            raise Failure("You already have that source.")
        self._change_sources(lambda listed: listed.append(sources._source(url, catalog.host_of(url))))

    def remove_source(self, url):
        self._change_sources(lambda listed: listed.__setitem__(slice(None), [
            s for s in listed if s["url"] != url or url == sources.BUILT_IN]))

    def move_source(self, url, up):
        self._change_sources(lambda listed: sources.move(listed, url, -1 if up else 1), False)

    def set_source(self, url, **flags):
        """`off`: kept, and not read any more; `quiet`: its news aren't shown."""
        self._change_sources(lambda listed: [s.update(flags) for s in listed if s["url"] == url],
                             {} if "off" in flags else False)

    def import_sources(self, text):
        """Adds the sources a text names, each once it was read: one that can't
        be is left out, and why is said."""
        links, have = sources.links_in(text), {s["url"] for s in sources.sources()}
        if not links:
            raise Failure("There's no source link in it.")
        new, c, said = [l for l in links if l not in have][:sources.MOST], sources.client(), []
        cancel = getattr(self.local, "cancel", None) or threading.Event()
        self.progress("Reading the sources", 0)
        with ThreadPoolExecutor(sources.AT_ONCE) as pool:
            for doc in pool.map(lambda url: None if cancel.is_set() else sources.read(url, c), new):
                said.append(doc)
                self.progress("Reading the sources", len(said) * 100 // len(new), stops=True)
        good = {url: doc for url, doc in zip(new, said) if isinstance(doc, dict) and isinstance(doc.get("apps"), list)}
        if good:
            self._change_sources(lambda listed: listed.extend(
                sources._source(url, _text(doc, "name") or catalog.host_of(url)) for url, doc in good.items()), good)
        there, out = len([l for l in links if l in have]), [
            "%s (%s)" % (catalog.host_of(url), doc if isinstance(doc, str) else "not a source")
            for url, doc in zip(new, said) if url not in good]
        told = ["Added 1 source." if len(good) == 1 else "Added %d sources." % len(good)] if good else []
        if there:
            told.append("You already had 1 of them." if there == 1 else "You already had %d of them." % there)
        if out:
            told.append("Not added: %s." % ", ".join(out[:5] + (["%d more" % (len(out) - 5)] if len(out) > 5 else [])))
        if not good and not there:
            raise Failure(" ".join(told))
        return " ".join(told)

    def _source_app(self, key):
        with self.lock:
            app = next((a for a in self.i["catalog"] if a["key"] == key), None)
        if app is None:
            raise Failure("That app is no longer listed.")
        return app

    def source_history(self, key):
        """An app's versions but the ones offered, and what's new in each, for
        its page."""
        return sources.history(self._source_app(key), *self.this_ios())

    def _source_version(self, key, url):
        """An app of the sources and its version at `url`, unless this
        iPhone's iOS can't run it."""
        app = self._source_app(key)
        v = next((v for v in app["versions"] if v["url"] == url), None)
        if v is None:
            raise Failure("That version is no longer listed.")
        ios, major = self.this_ios()
        why = catalog.ios_problem("%s %s" % (app["name"], v["version"]), ios, v.get("min_os"), v.get("max_os"), major)
        if why:
            raise Failure(why)
        return app, v

    def source_download(self, key, url):
        """Downloads a source's version, then sets it up as Custom for the
        Install tab, as SideInstaller installs a source's app."""
        app, v = self._source_version(key, url)
        self._downloaded_custom(v["url"], v.get("sha256") or "")
        return "%s %s is ready to install." % (app["name"], v["version"])

    # ------------------------------------------------------ links and Home Screen icons

    def open_link(self, link):
        """What a link asks for (links.py), shown on the page, which asks
        before anything is added or downloaded. JIT starts at once: the tap on
        the icon was the question."""
        kind = link["kind"]
        log("link: %s" % " ".join(filter(None, (kind, link["app"], link["error"]))))
        if kind in ("jit", "lcjit"):
            lc, bundle_id = kind == "lcjit", link["app"]
            bundle_id, name = (bundle_id, lcapps.name_of(bundle_id)) if lc else jit_target(bundle_id)
            if not self.spawn_task("jit", "JIT for %s" % name, lambda x: x.enable_jit_lc(bundle_id) if lc else
                                   x.enable_jit(bundle_id, name)):
                link = dict(link, error=BUSY)
        with self.lock:
            self.links += 1
            self.i["link"] = dict(link, id=self.links)

    def _link_shown(self):
        """The link with what's known of it now: whether its source is in the
        list, and the app it's for in the sources."""
        link = self.i["link"]
        if link is None:
            return None
        url, bundle_id = link["url"], link["app"]
        key = next((a["key"] for a in self.i["catalog"] if a["bundle_id"] == bundle_id and
                    (not url or any(v.get("source_url") == url for v in a["versions"]))), "") if bundle_id else ""
        return dict(link, key=key, have=any(s["url"] == url and not s["off"] for s in self.i["sources"]))

    def link_done(self, number):
        with self.lock:
            if self.i["link"] and self.i["link"]["id"] == number:
                self.i["link"] = None

    SAFARI_ASKS, SAFARI_AGAIN = 60, 20      # seconds Safari has to ask for a profile, and to ask once more

    def add_home(self, bundle_id, name, lc):
        """A Home Screen icon that opens an app with JIT: its profile (home.py),
        given to Safari from siboot's own address (share.py). It asks a second
        time once the user allows the download."""
        self.status("Reading its icon")
        picture = None
        try:
            picture = home.icon(self._icon_of(bundle_id, lc) or pkgutil.get_data(__package__, "assets/JITLogo.png"),
                                state.settings()["main_color"] or "2669ED")
        except ValueError as e:
            log("home: %s has no icon siboot can read: %s" % (bundle_id, e))
        path = state.path("home.mobileconfig")
        state.write_private(path, home.profile(name, bundle_id, lc, picture))
        file = share.Share(path, home.file_name(name), home.KIND)
        try:
            self.status("Opening Safari")
            if not self.open_app(file.url()):
                raise Failure("Safari didn't open.")
            self.status("Tap Allow in Safari")
            since, times = time.monotonic(), 0
            while times < 2 and time.monotonic() - since < (self.SAFARI_AGAIN if times else self.SAFARI_ASKS):
                time.sleep(.25)
                self.check_cancel()
                if file.times != times:
                    since, times = time.monotonic(), file.times
        finally:
            file.close()
            os.remove(path)
        if not times:
            raise Failure("Safari didn't take the profile. Try again, and tap Allow when Safari asks.")
        return "Safari has the profile. In Settings, tap Profile Downloaded, then Install."

    def _icon_of(self, bundle_id, lc):
        """An app's icon, read on the iPhone when it's in reach; b"" without
        one. LiveContainer's own stands in for an app in it that has none."""
        try:
            s = self.near()
            if s is None or not lc:
                return services.app_icon(s, bundle_id) if s is not None else b""
            its = self.lc_id(s)
            afc = services.app_container(s, its, False)
            try:
                a = lcapps.find(afc, bundle_id, (lcapps.saved() or {"apps": []})["apps"])
                picture = lcapps.icon(afc, a["folder"]) if a is not None else b""
            finally:
                afc.close()
            return picture or services.app_icon(s, its)
        except (Failure, services.ServiceError, session_mod.OpenError, tcp.TcpError, OSError) as e:
            log("home: no icon for %s: %s" % (bundle_id, e))
            return b""

    # ------------------------------------------------------ into LiveContainer

    LC_ASKS, LC_READS = 120, 60     # seconds LiveContainer has to ask for an IPA, and to go on reading it

    def _give_livecontainer(self, url):
        """LiveContainer's own link, which has it download the IPA at `url`
        and install it inside itself."""
        self.status("Opening LiveContainer")
        if not self.open_app("livecontainer://install?url=" + urllib.parse.quote(url, safe="")):
            raise Failure("LiveContainer didn't open. Is it on this iPhone, and trusted in Settings › General › VPN & Device "
                          "Management?")

    def source_into_livecontainer(self, key, url):
        """A source's version, which LiveContainer downloads by itself: no App
        ID, no signature and none of the 3 apps a free Apple ID gets."""
        app, v = self._source_version(key, url)
        self._give_livecontainer(v["url"])
        return "LiveContainer downloads and installs %s %s." % (app["name"], v["version"])

    def custom_into_livecontainer(self):
        """The imported IPA as it is, handed over from siboot's own address
        (share.py). siboot stays until LiveContainer has all of it: a task's
        silent audio keeps a-Shell running behind it."""
        with self.lock:
            custom = self.i["custom"]
        if not custom or not os.path.isfile(custom["path"]):
            raise Failure("Choose an IPA first.")
        if custom.get("tv"):
            raise Failure(appletv.FOR_TV % custom["name"])
        name = custom["name"] or "the IPA"
        file = share.Share(custom["path"], "%s.ipa" % (re.sub(r"[^\w .-]", "_", name).strip(". ")[:60] or "App"))
        try:
            self._give_livecontainer(file.url())
            self.status("Waiting for LiveContainer to ask for %s" % name)
            got, since = (0, 0), time.monotonic()
            while not file.whole:
                time.sleep(.25)
                self.check_cancel()
                asked, sent = file.asked, file.sent
                if (asked, sent) != got:
                    got, since = (asked, sent), time.monotonic()
                    self.progress("LiveContainer is getting %s%s" % (name, catalog.amount(sent, file.size)),
                                  sent * 100 // max(file.size, 1))
                elif time.monotonic() - since > (self.LC_READS if asked else self.LC_ASKS):
                    raise Failure("LiveContainer stopped reading the app. Try again." if asked else
                                  "LiveContainer didn't ask for the app. Open it, close what runs in it, then try again.")
        finally:
            file.close()
        log("livecontainer: it has %s (%d MB)" % (name, file.size // 1000000))
        return "LiveContainer has %s and installs it now." % name

    # ------------------------------------------------------------ Settings

    def sign_out(self, email=""):
        """The Apple ID in use, or another saved one. Not while something
        works with it. What a cancelled task still brings is dropped (`_keep`,
        `_signed_in`)."""
        with self.lock:
            if self.working():
                raise Failure(BUSY)
            account = accounts.find(email) if email else accounts.in_use()
            self.apple_pair = None
            accounts.forget(account.home if account else "")
            self._show_accounts()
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
            again = another and any(a.signed_in() for a in accounts.saved())
            for a in accounts.saved() if another else ():
                gsa.forget_session(a.home)
        return "Saved. siboot signs in again with it, so it asks for your password next time." if again else "Saved."

    def anisette_server_info(self):
        """What the anisette server says it is, for the client config: the one
        picked, else the one siboot signed in through, else Auto's first that
        answers."""
        used = accounts.in_use()
        picked, route = anisette.chosen(), gsa.saved_route(used.home if used else "")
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
        """Another team of the Apple ID in use is asked for the next time. Its
        certificates and App IDs aren't this one's."""
        with self.lock:
            if self.working():
                raise Failure(BUSY)
            account = accounts.in_use()
            try:
                os.remove(account.path("team") if account else state.path("team"))
            except OSError:
                pass
            self._show_accounts()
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

    def find_crashes(self):
        """Settings › Report a problem: the newest crash logs of the apps
        siboot installs, and of a-Shell."""
        s = self.device_for_tool()
        self.status("Looking for crash logs")
        found = [report.crash(path, data) for path, data in services.crash_reports(s, report.pick)]
        log("report: %d crash log(s) on this iPhone from the last %d days" % (len(found), report.DAYS))
        self.crashes = found
        self._keep(crashes=[{k: c[k] for k in ("name", "app", "date")} for c in found])
        return "" if found else "No crash logs from the last %d days." % report.DAYS

    def report(self, description, without=()):
        """The report as it stands, with the crash logs not in `without`."""
        return report.Report(self, description, [c for c in self.crashes if c["name"] not in without])

    def look_for_update(self):
        """The Install tab's banner, when a newer siboot is published
        (SideInstaller's UpdateChecker): looked for at each start."""
        def look():
            found = update.newer()
            if found:
                log("update: siboot %s is published" % found)
                with self.lock:
                    self.i["update"] = found

        threading.Thread(target=look, daemon=True, name="update").start()

    def dismiss_update(self):
        with self.lock:
            self.i["update"] = None

    def update_siboot(self):
        """About › Check for updates: the published build in place of this
        one, then siboot starts again into it at the same address (the page
        reloads by itself)."""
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
