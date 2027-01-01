"""Tools › Apple TV: apps on an Apple TV on this iPhone's network, paired,
signed, installed and kept open from here. After BariStore's devices.py (MIT).

1. Pair. On its Settings › Remotes and Devices › Remote App and Devices page
   an Apple TV offers `_remotepairing-manual-pairing._tcp` and shows a code,
   which is typed here (rppairing.Control.pair).
2. Connect. From then on it's reached at `_remotepairing._tcp`: where it was
   last, else wherever on this network one answers. No VPN takes part.
3. Sign and install as on this iPhone, for the Apple TV's UDID and with
   tvOS's profiles (install.Context). Always with an Apple ID.

A free Apple ID's App IDs are the same ten for every device, so the apps there
count as theirs (`apps`): install.fit_app_ids and the lists of App IDs ask.

What's kept is a folder for each, apple-tv/<id>/: tv.json (its name, UDID,
model, tvOS and last address), pairing.plist (the pairing) and apps.json (what
siboot installed there). What was customized is in customize/tv-<id>-<app>.

Another device on the Wi-Fi may take an address that was the Apple TV's, so it
signs what it says with the key it paired with. That's asked of it (`proves`)
once it did so right after pairing, at the address where the code was right:
no Apple TV was seen doing it yet, and one that doesn't still has to work.

Never run with an Apple TV yet: BariStore's users did, with the same steps."""

import json
import os
import re
import time

from . import app as app_mod, ashell, catalog, customize, install, state
from .apple import portal as portal_mod
from .device import rppairing, services, session as session_mod
from .log import line as log
from .pairing import identity, netinfo
from .sign import bundle, p12

TOOL, TITLE = "appletv", "Apple TV"
FOLDER = "apple-tv"
PAIRING_SERVICE = "_remotepairing-manual-pairing._tcp.local"
LOOK = 4                # seconds the devices around have to answer
CODES = 3               # codes that may be typed wrong before it's over
# An Apple TV may not take a pairing it just made at once: tried again after these seconds.
SETTLES = (2, 4)

NO_WIFI = "Join Wi-Fi first: the Apple TV has to be on the same network as this iPhone."
NONE_READY = ("siboot found no Apple TV that's ready to pair. On the Apple TV, open Settings › Remotes and Devices › Remote "
              "App and Devices and stay on that page, then try again. If it's open already, check that Local Network is on "
              "for %s in this iPhone's Settings.")
SILENT = "%s doesn't answer. Turn it on, on the same Wi-Fi as this iPhone, then try again."
REFUSED = "%s no longer accepts siboot's pairing. Pair it again."
UNFINISHED = "The Apple TV didn't finish pairing. Open its Remote App and Devices page again, then try again."
WRONG = "That wasn't the code. Open the Remote App and Devices page on the Apple TV again, then try again."
GONE = "That Apple TV isn't paired any more."
NOT_FOR_TV = "%s isn't an Apple TV app."
FOR_TV = "%s is an Apple TV app. Install it from Tools › Apple TV."
TOO_OLD = "%s needs tvOS %s or later, and this Apple TV runs tvOS %s."


class TVError(Exception):
    pass


class TV:
    """One that's paired. `entries`: the apps siboot put there."""

    def __init__(self, ident, about):
        text = lambda k: about[k] if isinstance(about.get(k), str) else ""
        self.id, self.name = ident, text("name") or TITLE
        self.udid, self.model, self.tvos, self.host = text("udid"), text("model"), text("tvos"), text("host")
        self.port = about["port"] if isinstance(about.get("port"), int) else 0
        self.proves = about.get("proves") is True
        self.entries = install.installed_in(self.path("apps.json"))

    def path(self, name):
        return state.path(os.path.join(FOLDER, self.id, name))

    def save(self, **changes):
        for k, v in changes.items():
            setattr(self, k, v)
        state.write_private(self.path("tv.json"), json.dumps({k: getattr(self, k) for k in (
            "name", "udid", "model", "tvos", "host", "port", "proves")}))

    def keep(self, entry=None, gone=()):
        """Remembers what's there: `entry` is, `gone` (bundle IDs) isn't."""
        gone = set(gone) | ({entry.bundle_id} if entry else set())
        self.entries = [e for e in self.entries if e.bundle_id not in gone] + ([entry] if entry else [])
        install.save(self.entries, self.path("apps.json"))

    def record(self):
        try:
            with open(self.path("pairing.plist"), "rb") as f:
                return identity.PairingRecord.from_bytes(f.read())
        except OSError:
            return None

    def choices(self, bundle_id):
        """What the app there was signed with (customize.Kept)."""
        return customize.of_installed(bundle_id, "tv-%s" % self.id)

    def json(self):
        return {"id": self.id, "name": self.name, "model": self.model, "tvos": self.tvos, "apps": [
            {"bundle_id": e.bundle_id, "original_id": e.original_id, "name": e.name,
             "version": e.shown_version or e.version, "expires": e.expires}
            for e in sorted(self.entries, key=lambda e: (e.expires, e.name))]}


def saved():
    """Every one there's a folder of."""
    root, out = state.path(FOLDER), []
    for ident in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        try:
            with open(os.path.join(root, ident, "tv.json"), "rb") as f:
                about = json.load(f)
        except (OSError, ValueError):
            continue
        if re.fullmatch("[0-9a-f]{16}", ident) and isinstance(about, dict):
            out.append(TV(ident, about))
    return out


class Link:
    """The session with an Apple TV while a task needs it: `again` opens
    another one in its place."""

    def __init__(self, tool, tv):
        self.tool, self.tv = tool, tv
        self.session = tool.connect(tv)

    def again(self):
        self.close()
        self.session = self.tool.connect(self.tv)
        return self.session

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class AppleTV:
    def __init__(self, app):
        self.app = app
        self.tvs = saved()

    def shown(self):
        return [t.json() for t in self.tvs]

    def apps(self):
        """What siboot installed on all of them: they use App IDs too."""
        return [e for t in self.tvs for e in t.entries]

    def names(self, team):
        """{bundle ID: "an app, where"} of `team`'s, for the lists of App
        IDs."""
        return {e.bundle_id: "%s (%s)" % (e.name, t.name) for t in self.tvs for e in t.entries if e.team == team}

    def find(self, ident):
        t = next((t for t in self.tvs if t.id == ident), None)
        if t is None:
            raise TVError(GONE)
        return t

    # ------------------------------------------------------------ the network

    @staticmethod
    def _networks():
        nets = netinfo.networks()
        if not nets:
            raise TVError(NO_WIFI)
        return nets

    @staticmethod
    def _answering(service, nets):
        """[(address, port, name)] of the devices that offer `service` there."""
        asked = [a for n in nets for a in [n["broadcast"]] + netinfo.neighbours(n) if a]
        return [x for x in session_mod.advertised(service, asked, LOOK, every=True)
                if any(netinfo.beside(n, x[0]) for n in nets)]

    def connect(self, tv):
        """A session with `tv`: where it was last, else wherever on this
        network a device takes its pairing."""
        app, record = self.app, tv.record()
        if record is None:
            raise TVError(GONE)
        app.status("Connecting to %s" % tv.name)
        nets = self._networks()
        last = tv.host if any(netinfo.beside(n, tv.host) for n in nets) else ""

        def places():
            if last and tv.port:
                yield last, tv.port
            for host, port, _ in self._answering(session_mod.SERVICE, nets):
                yield host, port
            if last:
                yield last, session_mod.PAIRING_PORT
        refused, tried = False, set()
        for where in places():
            app.check_cancel()
            if where in tried:
                continue
            tried.add(where)
            try:
                s = app_mod.bounded(lambda: session_mod.Session(record, where, tv.proves), 45, session_mod.NO_ANSWER)
            except session_mod.NotPaired:
                refused = refused or where[0] == last       # the others never knew siboot
                continue
            except session_mod.OpenError as e:
                log("apple tv: not at port %d: %s" % (where[1], e))
                continue
            tv.save(host=where[0], port=where[1])
            return s
        raise TVError((REFUSED if refused else SILENT) % tv.name)

    # ------------------------------------------------------------ pairing

    def pair(self):
        """Pairs with the Apple TV whose code is typed here."""
        app, nets = self.app, self._networks()
        app.status("Looking for an Apple TV")
        found = self._answering(PAIRING_SERVICE, nets)
        log("apple tv: %d ready to pair" % len(found))
        if not found:
            raise TVError(NONE_READY % ashell.app_name())
        at = found[0]
        if len(found) > 1:
            names = ["%s (%s)" % (name, host) for host, _, name in found]
            pick = app.choose("Which Apple TV?", "", names)
            if pick not in names:
                raise app_mod.Cancelled("Pairing cancelled.")
            at = found[names.index(pick)]
        record = self._type_code(*at)
        peer, host = record.peer, at[0]
        # The same one again keeps its apps.
        tv = next((t for t in self.tvs if peer.udid and t.udid == peer.udid), None)
        new = tv is None
        if new:
            tv = TV(os.urandom(8).hex(), {})
        state.write_private(tv.path("pairing.plist"), record.to_xml())
        tv.save(name=" ".join((peer.name or at[2] or TITLE).split())[:60], udid=peer.udid, model=peer.model, host=host,
                port=0, proves=False)
        if new:
            with app.lock:
                self.tvs = self.tvs + [tv]
        for wait in SETTLES + (None,):
            try:
                s = self.connect(tv)
                break
            except TVError as e:
                log("apple tv: paired, but not connected yet: %s" % e)
                if wait is None:
                    return "Paired with %s, but it doesn't answer yet. Try to install an app in a moment." % tv.name
            app.check_cancel()
            time.sleep(wait)
        try:
            return self._meet(tv, s, host)
        finally:
            s.close()

    def _type_code(self, host, port, name):
        """Pair-setup with the one at `host`, and the code it shows."""
        app, wrong = self.app, False
        for left in range(CODES - 1, -1, -1):
            stopped = []

            def pin(said):
                code = app.ask("pin", said or name, "That wasn't the code. Type the new one the Apple TV shows." if wrong
                               else "Type the code the Apple TV shows.", button="Pair")
                if not isinstance(code, str) or not code.strip():
                    stopped.append(True)
                    return None
                app.show("Pairing")
                return re.sub(r"\s", "", code)

            app.status("Pairing")
            try:
                return rppairing.Control.pair(host, port, "siboot", pin)
            except rppairing.WrongPin:
                log("apple tv: wrong code, %d more" % left)
                wrong = True
            except rppairing.VerifyError as e:
                app.check_cancel()
                if stopped:
                    raise app_mod.Cancelled("Pairing cancelled.")
                log("apple tv: pairing: %s" % e)
                raise TVError(UNFINISHED)
        raise TVError(WRONG)

    def _meet(self, tv, s, host):
        """The first session with one paired just now: what it is, and whether
        it proves so."""
        self._look(tv, s)
        proven = getattr(getattr(s.tunnel, "control", None), "proven", False)
        log("apple tv: its identity is %s" % ("proven" if proven else "not proven"))
        if tv.host == host:         # where the code was right
            tv.save(proves=proven)
        with self.app.lock:         # paired before under another UDID, or none: its apps are this one's
            for twin in [t for t in self.tvs if t is not tv and t.udid and t.udid == tv.udid]:
                for e in twin.entries:
                    twin.choices(e.bundle_id).copy_to(tv.choices(e.bundle_id))
                    tv.keep(e)
                self._drop(twin)
        try:
            ready = services.developer_mode(s)
            if ready is False:
                # Its Settings list it only once something asked for it.
                services.developer_mode_request(s, services.SHOW_DEVELOPER_MODE)
        except Exception as e:
            log("apple tv: Developer Mode: %s" % e)
            ready = None
        log("apple tv: paired, tvOS %s, Developer Mode %s" % (tv.tvos or "?", {True: "on", False: "off"}.get(ready, "unknown")))
        return "Paired with %s." % tv.name if ready is not False else (
            "Paired with %s. Turn on Developer Mode there too: Settings › Privacy & Security › Developer Mode." % tv.name)

    @staticmethod
    def _look(tv, s):
        """Its name, model, tvOS and UDID now."""
        try:
            values = services.device_values(s)
        except Exception as e:
            log("apple tv: it gave no values (%s)" % e)
            values = {}
        text = lambda k, rsd: next((v for v in (values.get(k), s.properties.get(rsd)) if isinstance(v, str) and v), "")
        tv.save(name=" ".join(text("DeviceName", "").split())[:60] or tv.name, tvos=text("ProductVersion", "OSVersion"),
                model=text("ProductType", "ProductType") or tv.model, udid=s.udid or text("UniqueDeviceID", "") or tv.udid)

    def _drop(self, tv):
        self.tvs = [t for t in self.tvs if t is not tv]
        for e in tv.entries:
            tv.choices(e.bundle_id).forget()
        state.remove_tree(os.path.dirname(tv.path("tv.json")))

    def forget(self, ident):
        with self.app.lock:
            tv = self.find(ident)
            self._drop(tv)
        log("apple tv: forgotten")
        return "%s is forgotten. Its apps stay on it until they run out." % tv.name

    # ------------------------------------------------------------ its apps

    def _context(self, tv, apple, team, there):
        """What signs for `tv`. `there`: its apps, before."""
        app = self.app
        others = install.as_apps(install.installed() + [e for t in self.tvs if t is not tv for e in t.entries])
        return install.Context(app.portal(apple), team, tv.udid, tv.name, app.choose, app.status, app.progress,
                               install.APPLE_TV, apps=lambda: None if there is None else there + others)

    def _apps_on(self, tv, link):
        """The apps on `tv`, or None; those that are gone are forgotten."""
        there = self.app.apps_on(link.session)
        here = {a.get("CFBundleIdentifier") for a in there or []}
        gone = [e.bundle_id for e in tv.entries if here and e.bundle_id not in here]
        if gone:
            log("apple tv: gone from it, so forgotten: %s" % ", ".join(gone))
            for bundle_id in gone:
                tv.choices(bundle_id).forget()
            tv.keep(gone=gone)
        return there

    def _put(self, ctx, sh, link, tv, ipa, kept, entry, there):
        """Signs `ipa` and installs it on `tv`, in the place of `entry` if it's
        there: what it was signed as."""
        app, renewed = self.app, False
        while True:
            try:
                prepared = install.sign(ctx, sh, ipa, None, None, kept, None, entry)
            except (install.InstallError, portal_mod.PortalError, bundle.BundleError, p12.P12Error) as e:
                raise app_mod.sign_failure(e)
            try:
                app.check_cancel()
                link.session = app._install(link.session, prepared, there, lambda stage, pct: app.progress(
                    "%s %d%%" % ("Uploading" if stage == "Uploading" else "Installing", pct), pct), link.again)
                return prepared
            except install.SharedProfileRefused as e:
                app._own_ids_instead(prepared, e)
                kept.change({"own_ids": True})
            except install.CertificateRefused as e:
                if renewed:
                    raise
                app._certificate_refused(None, e)
                try:
                    install.renew_certificate(ctx, sh)
                except (install.InstallError, portal_mod.PortalError) as why:
                    raise app_mod.sign_failure(why)
                renewed = True
            finally:
                install.discard_signed()

    def install(self, ident):
        """Installs the IPA that was picked, in the place of the one siboot put
        there before."""
        app, tv = self.app, self.find(ident)
        with app.lock:
            custom = app.i["custom"]
        if custom is None or not os.path.isfile(custom["path"]):
            raise TVError("Choose an IPA first.")
        name, kept = custom["name"], app.customizer.kept(catalog.CUSTOM)
        if not custom.get("tv"):
            raise TVError(NOT_FOR_TV % name)
        choices = kept.choices()
        with Link(self, tv) as link:
            self._look(tv, link.session)
            needs = choices["minimum_os"] or custom["minimum_os"] or ""
            if needs and tv.tvos and not catalog.at_least(catalog.version_numbers(tv.tvos), catalog.version_numbers(needs)):
                raise TVError(TOO_OLD % (name, needs, tv.tvos))
            there = self._apps_on(tv, link)
            app.mobile.require_internet("install")
            apple = app.apple()
            team = app.team(apple)
            entry = self._place_of(tv, custom["bundle_id"], name, choices, team, there)
            ctx = self._context(tv, apple, team, there)
            try:
                sh = install.shared(ctx)
            except (install.InstallError, portal_mod.PortalError) as e:
                raise app_mod.sign_failure(e)
            app.ask_app_id(name, install.app_id_cost(
                sh, choices["bundle_id"] or custom["bundle_id"], team, entry.bundle_id if entry else choices["app_id"],
                bundle.part_ids(custom["path"], choices["own_ids"], False, choices["removed"])))
            prepared = self._put(ctx, sh, link, tv, custom["path"], kept, entry, there)
            now = install.Installed(
                bundle_id=prepared.bundle_id, original_id=prepared.original_id, name=prepared.name,
                version=prepared.version, ipa=app.keep_custom(prepared, tv=True), team=team.id,
                installed_at=install.now(), reused=prepared.reused, url=custom["url"], sha256=custom["sha256"])
            now.now_as(prepared)
            try:
                kept.copy_to(tv.choices(prepared.bundle_id))
            except OSError as e:
                log("apple tv: what was customized isn't kept for a refresh: %s" % e)
            install.places_in([now], app.apps_on(link.session) or [])
            tv.keep(now)
            install.tidy_profiles(link.session, team.id)
        with app.lock:
            app._apple_changed()
        log("apple tv: %s %s installed as %s" % (prepared.name, prepared.version, prepared.bundle_id))
        return "%s is on %s." % (prepared.name, tv.name)

    def _place_of(self, tv, original_id, name, choices, team, there):
        """The app on `tv` an install takes the place of, or None. TVError when
        the App ID that was picked for it is some other app's now."""
        mine = [e for e in tv.entries if e.team == team.id]
        picked = choices["app_id"]
        if picked:
            e = next((e for e in mine if e.bundle_id == picked), None)
            if e is not None and e.original_id == original_id:
                return e
            here = {e.bundle_id: e.name for e in install.installed() if e.team == team.id}
            user = dict(here, **self.names(team.id)).get(picked) or (
                picked if picked in install.signed_for(there or [], team.id) else "")
            if user:
                raise TVError("%s has the App ID that was picked for %s. Pick another one under Customize." % (user, name))
            return None
        wanted = install.new_identifier(choices["bundle_id"] or original_id, team.id)
        return next((e for e in mine if e.bundle_id == wanted or e.original_id == original_id and e.reused), None)

    def refresh(self, ident="", only=None, again=False):
        """Seven more days for the apps on every Apple TV, on the one `ident`
        names, or for its app `only`: a new profile alone where that will do.
        `again`: signed and installed again whatever a profile would do."""
        tvs = [self.find(ident)] if ident else self.tvs
        tvs = [t for t in tvs if any(only in (None, e.bundle_id) for e in t.entries)]
        if not tvs:
            raise TVError("siboot hasn't installed an app on an Apple TV yet, so there's nothing to refresh.")
        done, failed = [], []
        for tv in tvs:
            try:
                self._refresh(tv, only, again, done, failed)
            except app_mod.Cancelled:
                raise
            except Exception as e:
                if len(tvs) == 1:
                    raise
                failed.append("%s: %s" % (tv.name, app_mod.words(e)))
        with self.app.lock:
            self.app._apple_changed()
        if not failed:
            return "Refreshed %s." % (", ".join(done) if done else "nothing")
        raise TVError("Refreshed %d of %d. %s" % (len(done), len(done) + len(failed), " ".join(failed)))

    def _refresh(self, tv, only, again, done, failed):
        app = self.app
        with Link(self, tv) as link:
            there = self._apps_on(tv, link)
            entries = [e for e in tv.entries if only in (None, e.bundle_id)]
            if entries:
                app.mobile.require_internet("refresh")
            for account, group in app.signers(entries):
                apple = app.apple(account)
                team = app.team(apple)
                ctx = self._context(tv, apple, team, there)
                sh = install.shared(ctx)
                for entry in group:
                    app.status("Refreshing %s" % entry.name)
                    try:
                        if entry.team != team.id:
                            raise TVError("it's signed for team %s. Add that team's Apple ID in Settings to refresh it, or "
                                          "install it again." % entry.team)
                        self._renew(ctx, sh, link, tv, entry, there, again)
                        tv.keep(entry)
                        done.append(entry.name)
                    except app_mod.Cancelled:
                        raise
                    except portal_mod.Lost as e:
                        raise TVError(e.words(" while refreshing %s" % entry.name))
                    except Exception as e:
                        failed.append("%s: %s" % (entry.name, app_mod.words(e)))
                install.tidy_profiles(link.session, team.id)
            if install.places_in(tv.entries, app.apps_on(link.session) or []):
                tv.keep()

    def _renew(self, ctx, sh, link, tv, entry, there, again):
        try:
            if again:
                raise install.InstallError("asked for")
            its = next((a for a in there or [] if a.get("CFBundleIdentifier") == entry.bundle_id), None)
            entry.expires = install.refresh_profile(ctx, link.session, sh, entry, None, its)
        except install.InstallError as why:
            log("apple tv: %s needs signing again: %s" % (entry.name, why))
            entry.now_as(self._put(ctx, sh, link, tv, self.app.ipa_of(entry, tv=True), tv.choices(entry.bundle_id), entry,
                                   there))

    def delete(self, ident, bundle_id):
        tv = self.find(ident)
        with Link(self, tv) as link:
            self.app.status("Deleting the app")
            services.uninstall(link.session, bundle_id)
        tv.choices(bundle_id).forget()
        tv.keep(gone=[bundle_id])
        return "Deleted."
