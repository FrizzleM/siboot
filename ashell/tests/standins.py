"""An iPhone and an Apple Account stood in for, in memory, with siboot's own
signing in between: what an app is signed as and with is read from the IPA that
arrives, as iOS would. For the tests of installs that follow one another
(reused App IDs, refreshes, updates, copies)."""

import datetime
import hashlib
import os
import plistlib
import sys
import threading
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from helpers import macho, make_ipa, scratch  # noqa: E402
from siboot import app as app_mod, catalog, handoff, install, owncert, sources, state  # noqa: E402
from siboot.apple import gsa, portal  # noqa: E402
from siboot.device import services  # noqa: E402
from siboot.pairing import identity as pairing_identity  # noqa: E402
from siboot.sign import bundle  # noqa: E402

TEAM = "TEAM123456"
GROUPS = "com.apple.security.application-groups"
MEMORY = "com.apple.developer.kernel.increased-memory-limit"


def info(bid, exe, extra=None):
    d = {"CFBundleIdentifier": bid, "CFBundleExecutable": exe, "CFBundleName": exe,
         "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"}
    d.update(extra or {})
    return plistlib.dumps(d)


def ipa(bid="com.example.a", name="A", version="1.0", extensions=(), watch=False, extra=None, code=None, path=None):
    """An IPA of an app with these `extensions` ({name: last part of its
    identifier}), and an Apple Watch app: its path."""
    at = "Payload/%s.app" % name
    files = [(at + "/Info.plist", info(bid, name, dict({"CFBundleShortVersionString": version, "CFBundleVersion": version},
                                                      **(extra or {}))), 0o644),
             (at + "/" + name, code or macho(0x8000), 0o755)]
    for e in extensions:
        files += [("%s/PlugIns/%s.appex/Info.plist" % (at, e), info("%s.%s" % (bid, e), e), 0o644),
                  ("%s/PlugIns/%s.appex/%s" % (at, e, e), macho(0x8000), 0o755)]
    if watch:
        w = at + "/Watch/W.app"
        files += [(w + "/Info.plist", info(bid + ".watchkitapp", "W", {
            "WKCompanionAppBundleIdentifier": bid, "CFBundleSupportedPlatforms": ["WatchOS"]}), 0o644),
                  (w + "/W", helpers.watch_macho(0x8000), 0o755)]
    path = path or os.path.join(scratch("ipa"), "%s.ipa" % name)
    make_ipa(path, files)
    return path


class Session:
    udid, properties, direct = "00008140-TEST", {}, False

    def close(self):
        pass


class IPhone:
    """What installation_proxy and misagent say, by what was installed.
    `refuse(ids)`: what iOS says against an app with these bundle IDs, by
    folder; `lost`: installs whose answer doesn't arrive."""

    def __init__(self):
        self.apps, self.profiles, self.installs, self.refuse, self.lost = {}, [], [], lambda signed: "", 0
        self.watches, self.on_watch, self.icons, self.n = [], [], {}, 0

    def read(self, path):
        """{folder: (Info.plist, profile)} of a signed IPA."""
        out = {}
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            for n in names:
                d = n[:-len("/Info.plist")]
                if n.endswith((".app/Info.plist", ".appex/Info.plist")):
                    out[d] = plistlib.loads(z.read(n)), z.read(d + "/embedded.mobileprovision")
        return out

    def put(self, bundle_id, name="Other", version="1.0", team=TEAM, **extra):
        """An app some other tool installed."""
        self.n += 1
        self.apps[bundle_id] = dict({
            "CFBundleIdentifier": bundle_id, "CFBundleDisplayName": name, "CFBundleShortVersionString": version,
            "CFBundleVersion": version, "ProfileValidated": True, "SignerIdentity": "Apple Development: Test",
            "Path": "/private/var/containers/Bundle/Application/%d/%s.app" % (self.n, name),
            "Entitlements": {"application-identifier": "%s.%s" % (team, bundle_id), "get-task-allow": True}}, **extra)

    def install(self, session, path, status):
        read = self.read(path)
        main = min(read, key=len)
        plist, profile = read[main]
        why = self.refuse({d: p["CFBundleIdentifier"] for d, (p, _) in read.items()})
        if why:
            raise services.ServiceError(why)
        rights = bundle.profile_plist(profile)["Entitlements"]
        self.put(plist["CFBundleIdentifier"], plist["CFBundleName"], plist["CFBundleShortVersionString"],
                 CFBundleVersion=plist["CFBundleVersion"], Entitlements=rights)
        self.profiles += [p for _, p in read.values()]
        self.installs.append(read)
        if self.lost:
            self.lost -= 1
            raise services.InstallUnconfirmed()

    def remove_profile(self, session, uuid):
        self.profiles = [p for p in self.profiles if bundle.profile_plist(p)["UUID"] != uuid]


class Apple:
    """A free team: 10 App IDs, profiles that list what its App IDs may do."""

    def __init__(self, cert):
        self.cert, self.ids, self.groups, self.memory, self.devices, self.asked = cert, [], {}, set(), [], []
        self.day, self.n = datetime.datetime(2030, 1, 1), 0
        self.free, self.refuses_groups = True, ()

    def fill(self, *identifiers):
        self.ids += [portal.AppId("ID-" + i, i, i.split(".")[2].title(), {}, 1900000000 + n)
                     for n, i in enumerate(identifiers)]

    def teams(self):
        return [portal.Team(TEAM, "Test", "", self.free)]

    def certificate(self, team):
        return self.cert

    def app_ids(self, team):
        return list(self.ids)

    def app_ids_and_room(self, team):
        return self.app_ids(team), portal.FREE_APP_IDS - len(self.ids)

    def ensure_device(self, team, udid, name, platform=""):
        self.devices.append((udid, platform))

    def add_app_id(self, team, identifier, name):
        self.asked.append(identifier)
        if self.free and len(self.ids) >= portal.FREE_APP_IDS:
            raise portal.PortalError("You have reached the maximum number of App IDs", 9120)
        self.ids.append(portal.AppId("ID-" + identifier, identifier, name, {}, 1900000000))
        return self.ids[-1]

    def add_capability(self, team, app, capability):
        self.memory.add(app.identifier)

    def group_ids(self, team, groups):
        return {g: "GRP-" + g for g in groups if g not in self.refuses_groups}

    def assign_groups(self, team, app, ids):
        self.groups[app.identifier] = [i[4:] for i in ids]
        return True

    def profile(self, team, app, platform=""):
        self.n += 1
        rights = {"application-identifier": "%s.%s" % (team, app.identifier), "get-task-allow": True,
                  GROUPS: sorted(self.groups.get(app.identifier, []))}
        if app.identifier in self.memory:
            rights[MEMORY] = True
        return b"cms-head" + plistlib.dumps({
            "UUID": "PROFILE-%d" % self.n, "Entitlements": rights, "TeamIdentifier": [team], "LocalProvision": True,
            "CreationDate": self.day, "ExpirationDate": self.day + datetime.timedelta(days=7),
            "ProvisionedDevices": [Session.udid] + [udid for udid, _ in self.devices], "Platform": [platform or "ios"],
            "DeveloperCertificates": [self.cert.der]}) + b"cms-tail"


class World:
    """siboot between the two. `answers`: what the user picks at each question
    ({title: a value, or a function of the question}); any other one is an
    error."""

    def __init__(self, test):
        ident, _, _ = helpers.identity()
        self.cert = portal.DevCert(ident.leaf, ident.key, "SERIAL", "MACHINE")
        self.iphone, self.apple, self.test = IPhone(), Apple(self.cert), test
        self.answers, self.questions, self.undo = {}, [], []
        record = pairing_identity.PairingRecord(pairing_identity.HostIdentity.generate(), pairing_identity.Peer(
            Session.udid, "11111111-2222-3333-4444-555555555555", "Test iPhone", "iPhone17,1", bytes(16), bytes(32)))
        i = self.iphone
        for owner, name, value in (
                (app_mod.session_mod, "route", lambda: None), (app_mod.flow, "load_record", lambda: record),
                (app_mod.App, "device", lambda a: Session()), (app_mod.App, "portal", lambda a, apple: self.apple),
                (app_mod.App, "apple", lambda a, account=None: (None, gsa.Account())),
                (app_mod.App, "team", lambda a, apple: self.apple.teams()[0]),
                (app_mod.App, "sign_in_handoff", lambda a, apple, team, cert: None),
                (app_mod, "CONFIRM_EVERY", 0.01), (app_mod, "CONFIRM_FOR", 0.2),
                (handoff, "hand_over", lambda *a: handoff.Handed()), (install, "chain", lambda leaf: []),
                (services, "installed_apps", lambda s: list(i.apps.values())), (services, "install", i.install),
                (services, "profiles", lambda s: list(i.profiles)), (services, "remove_profile", i.remove_profile),
                (services, "install_profile", lambda s, p: i.profiles.append(p)),
                (services, "paired_watches", lambda s: list(i.watches)), (services, "clear_staging", lambda s: None),
                (services, "app_icon", lambda s, bundle_id: i.icons.get(bundle_id, b"")),
                (services, "uninstall", lambda s, bundle_id: i.apps.pop(bundle_id))):
            self.patch(owner, name, value)
        install.save([])
        test.addCleanup(self.end)
        self.siboot = app_mod.App()

    def patch(self, owner, name, value):
        self.undo.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def end(self):
        for owner, name, value in reversed(self.undo):
            setattr(owner, name, value)
        install.save([])

    def wait(self, running):
        """Answers siboot's questions until `running` says it's over."""
        end, asked = time.monotonic() + 30, None
        while running():
            q = self.siboot.snapshot()["question"]
            if q and q["id"] != asked:
                asked = q["id"]
                self.questions.append(q)
                if q["title"] not in self.answers:
                    self.siboot.answer(q["id"], None)
                    self.test.fail("asked: %s: %s" % (q["title"], q["message"]))
                a = self.answers[q["title"]]
                self.siboot.answer(q["id"], a(q) if callable(a) else a)
            if time.monotonic() > end:
                self.test.fail("not over in 30 s")
            time.sleep(0.005)

    def install(self, path, **choices):
        """Installs the IPA at `path` with these Customize choices: the run."""
        d = catalog.downloads_dir()
        os.makedirs(d, exist_ok=True)
        part = os.path.join(d, app_mod.CUSTOM_PART)
        with open(path, "rb") as f, open(part, "wb") as to:
            to.write(f.read())
        self.siboot.set_custom(part)
        self.siboot.customizer.kept(catalog.CUSTOM).forget()
        if choices:
            self.siboot.customizer.kept(catalog.CUSTOM).change(choices)
        self.siboot.start_install()
        self.wait(lambda: self.siboot.snapshot()["run"]["running"])
        return self.siboot.snapshot()["run"]

    def task(self, job):
        """A tool's task: what it says at the end, as (error, result)."""
        self.test.assertTrue(self.siboot.spawn_task("apps", "t", job))
        self.wait(lambda: not self.siboot.snapshot()["task"] or self.siboot.snapshot()["task"]["running"])
        t = self.siboot.snapshot()["task"]
        return t["error"], t["result"]

    def later(self, days):
        """Time passes: new profiles last longer than the ones there are."""
        self.apple.day += datetime.timedelta(days=days)

    def serve(self, files):
        """What downloads get: {url: path}; anything else isn't found."""
        self.fetched = []

        def fetch(url, dest, *a, **k):
            self.fetched.append(url)
            if url not in files:
                raise catalog.CatalogError("not found")
            with open(files[url], "rb") as f, open(dest, "wb") as to:
                data = f.read()
                to.write(data)
            return len(data), hashlib.sha256(data).hexdigest()
        self.patch(catalog, "fetch", fetch)

    def source(self, *apps):
        """A source with these apps, read: [(bundle ID, name, [(version, url), …])]."""
        listed = [{"name": name, "bundleIdentifier": bid, "versions": [
            {"version": v, "downloadURL": url, "size": 1} for v, url in versions]} for bid, name, versions in apps]
        with self.siboot.lock:
            self.siboot.i["catalog"] = sources.parse_source({"name": "Test", "apps": listed}, {
                "url": "https://example.com/s.json", "name": "Test", "error": ""})[1]
            self.siboot.i["device"]["ios"] = "27.3"
