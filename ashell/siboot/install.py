"""From an IPA to an app on the iPhone, signed the way SideInstaller signs
(its vendored isideload, `Engine.performSign`):

* One App ID per app: the app's identifier with the team after it, made only
  when the team lacks it. Every extension is signed with the app's profile
  and entitlements, under the app's identifier plus its own suffix, so it
  costs no App ID of its own.
* Increased Memory Limit on the App ID, where it's safe: not for an app
  store that renews its own App ID (SideStore, AltStore), which would
  register the next one without it. Madeira needs it.
* An app group, `group.<App ID>` (SideStore's inside LiveContainer), for
  every app but Madeira, which can't restore one on a new App ID.
* What AltServer gives AltStore-family apps: `ALTAppGroups`, the certificate
  as `ALTCertificate.p12` with `ALTCertificateID`, AltStore's `ALTDeviceID`
  and the pairing sealed as `ALTPairingFile.dat`; StikStore's
  `Certificate.p12`; LiveContainer's keychain groups.

Then the install (AFC to /PublicStaging, installation_proxy) and the record
Tools › Sideloaded apps and My apps refresh from."""

import calendar
import datetime
import hashlib
import json
import os
import pkgutil
import time
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import catalog, der, state
from .apple import portal as portal_mod
from .device import services
from .log import line as log
from .sign import bundle, codesign, p12

INCREASED_MEMORY = "INCREASED_MEMORY_LIMIT"
INCREASED_MEMORY_ENTITLEMENT = "com.apple.developer.kernel.increased-memory-limit"

# Whether the App ID gets Increased Memory Limit first: OFF; REQUIRED, the
# app needs it (Madeira), a refusal stops the install; PREFERRED, a refusal
# only leaves it out.
OFF, REQUIRED, PREFERRED = "off", "required", "preferred"

# The apps signing sets up as AltServer does (isideload's `SpecialApp`).
SIDESTORE, SIDESTORE_LC, LIVECONTAINER, ALTSTORE, STIKSTORE = (
    "sidestore", "sidestore-lc", "livecontainer", "altstore", "stikstore")

# What the user answers to stop rather than revoke a certificate.
KEEP_IT = "Don't revoke anything"


class InstallError(Exception):
    pass


class TooManyApps(InstallError):
    """iOS refused a fourth app signed with a free Apple ID."""

    def __init__(self):
        super().__init__("iOS allows three apps signed with a free Apple ID on an iPhone at a time, and it refused a "
                         "fourth.")


def refused(e, message):
    """What to raise for a PortalError `e`: `message`, which says what Apple
    refused, or a lost connection as it is, since then it refused nothing."""
    return e if isinstance(e, portal_mod.Lost) else InstallError(message)


def special_of(main, bundles):
    if main.id == "com.rileytestut.AltStore":
        return ALTSTORE
    if main.id == "com.SideStore.SideStore":
        return SIDESTORE
    if main.id == "app.stik.store":
        return STIKSTORE
    if any(b.kind == bundle.FRAMEWORK and b.id == "com.SideStore.SideStore" for b in bundles):
        return SIDESTORE_LC
    return LIVECONTAINER if main.id == "com.kdt.livecontainer" else None


class Shared:
    """What one install, or one refresh pass, asks Apple once for every app:
    the certificate, and the team's App IDs (ones the task makes join them)."""

    def __init__(self, cert, app_ids):
        self.cert, self.app_ids = cert, app_ids


class Context:
    """`ask(title, message, options)`: the user's pick (None cancels);
    `status(text)`, `progress(text, pct)` for the page."""

    def __init__(self, portal, team, udid, device_name, ask, status, progress):
        self.portal, self.team, self.udid, self.device_name = portal, team, udid, device_name
        self.ask, self.status, self.progress = ask, status, progress


def date(unix):
    return time.strftime("%Y-%m-%d", time.gmtime(unix))


def certificate(ctx):
    """The certificate siboot signs with. When the Apple Account has no room
    for a new one (7460), the user picks one to revoke: none is revoked
    without asking."""
    team = ctx.team.id
    try:
        return ctx.portal.certificate(team)
    except portal_mod.PortalError as e:
        if e.code != portal_mod.CERTS_FULL:
            raise refused(e, str(e))
    certs = ctx.portal.certificate_list(team)
    labels = ["Revoke %s%s (…%s)" % (c.name, ", until %s" % date(c.expires) if c.expires else "", c.serial[-6:])
              for c in certs]
    message = ("Revoke one so siboot can make its own? Apps signed with it stop opening until they're signed "
               "again.")
    if certs.apple_development:
        message += (" Not listed: %s, the kind Xcode makes, which Apple doesn't let siboot revoke." %
                    ("an Apple Development certificate" if certs.apple_development == 1 else
                     "%d Apple Development certificates" % certs.apple_development))
    pick = ctx.ask("No room for another certificate", message, labels + [KEEP_IT])
    if pick not in labels:
        raise InstallError("Stopped. Nothing was revoked.")
    c = certs[labels.index(pick)]
    ctx.status("Revoking the certificate")
    log("install: revoking certificate %s (%s)" % (c.serial, c.name))
    ctx.portal.revoke(team, c.serial)
    return ctx.portal.certificate(team)


def shared(ctx):
    """The certificate, this iPhone registered with the team, and the team's
    App IDs, at the same time."""
    ctx.status("Registering this iPhone and getting the certificate")
    team = ctx.team.id
    with ThreadPoolExecutor(3) as pool:
        cert = pool.submit(certificate, ctx)
        device = pool.submit(ctx.portal.ensure_device, team, ctx.udid, ctx.device_name)
        app_ids = pool.submit(ctx.portal.app_ids, team)
        try:
            device.result()
        except portal_mod.PortalError as e:
            raise refused(e, "Apple wouldn't register this iPhone (%s)." % e)
        return Shared(cert.result(), app_ids.result())


class Prepared:
    """A signed IPA ready to install, and what it is: `bundle_id` as
    installed (with the team), `build` which of SideInstaller's builds it
    is, `expires` its profile's end (unix seconds; 0 unknown), `info` the
    app's Info.plist, `executable` / `sidestore_executable` the zip entries
    of the main executable and SideStore's inside LiveContainer, for the
    hand-off, `watch_apps` the Apple Watch apps signing left out."""

    def __init__(self, **kw):
        self.watch_apps = []
        self.__dict__.update(kw)


def new_identifier(original, team):
    """The identifier the app gets: its own with the team after it."""
    return original if original.endswith("." + team) else "%s.%s" % (original, team)


def extension_identifier(ext, main_old, main_new):
    """Each extension's identifier under the app's new one."""
    if ext.startswith(main_old + "."):
        return "%s.%s" % (main_new, ext[len(main_old) + 1:])
    return "%s.%s" % (main_new, ext.rsplit(".", 1)[-1] or "extension")


INTERMEDIATES = ("AppleWWDRCAG3.cer", "AppleWWDRCAG4.cer", "AppleWWDRCAG5.cer", "AppleWWDRCAG6.cer",
                 "AppleWWDRCAG2.cer")
ROOTS = ("AppleRootCA.cer", "AppleRootCAG3.cer")


def _cert(name):
    return pkgutil.get_data(__package__, "certs/" + name)


def chain(leaf):
    """Apple's intermediate and root for the certificate Apple issued."""
    info = der.cert_info(leaf)
    for name in INTERMEDIATES:
        cert = _cert(name)
        try:
            i = der.cert_info(cert)
        except ValueError:
            continue
        if i.subject != info.issuer:
            continue
        out = [cert]
        for root in ROOTS:
            r = _cert(root)
            if der.cert_info(r).subject == i.issuer:
                out.append(r)
                break
        return out
    raise InstallError("the certificate Apple issued chains to an Apple CA siboot doesn't know")


def seal_pairing(pairing, machine_id):
    """AltServer's seal of the pairing for AltStore 2.3: AES-256-GCM under
    SHA-256 of the certificate's machine id, laid out as CryptoKit's combined
    box (12-byte nonce, ciphertext, tag)."""
    nonce = os.urandom(12)
    return nonce + AESGCM(hashlib.sha256(machine_id.encode()).digest()).encrypt(nonce, pairing, None)


def app_id_cost(sh, original_id, team):
    """What the App IDs signing makes would leave a free team with, for the
    question before a custom IPA is signed: (new, left, next expiry), or
    None when it makes none."""
    i = new_identifier(original_id, team.id)
    if not team.free or any(a.identifier == i for a in sh.app_ids):
        return None
    nxt = min((a.expires for a in sh.app_ids if a.expires > 0), default=None)
    return 1, max(portal_mod.FREE_APP_IDS - len(sh.app_ids), 0), nxt


def _unix(v):
    if isinstance(v, datetime.datetime):
        return calendar.timegm(v.utctimetuple())
    return 0


def sign(ctx, sh, ipa_path, build, record):
    """Signs the IPA at `ipa_path` for this iPhone. `record` is the pairing,
    which AltStore 2.3 takes sealed in its bundle."""
    team = ctx.team.id
    ctx.status("Reading the app")
    shown = [-1]

    def reading(done, total):
        pct = done * 100 // max(total, 1)
        if pct != shown[0]:
            shown[0] = pct
            ctx.progress("Reading the app", pct)

    ipa = bundle.Ipa(ipa_path, reading)
    main = ipa.main_app()
    bundles = ipa.bundles()
    if ipa.watch_apps:
        log("install: %s's Apple Watch app left out (%s)" % (main.name, ", ".join(ipa.watch_apps)))
    if ipa.leftovers:
        log("install: %d file(s) macOS added to the IPA left out (__MACOSX, ._ files)" % ipa.leftovers)
    special = special_of(main, bundles)
    build = build or catalog.recognize(main.id, special == SIDESTORE_LC)
    madeira = build == catalog.MADEIRA
    if madeira:
        memory = REQUIRED
    elif special in (SIDESTORE, SIDESTORE_LC, ALTSTORE, STIKSTORE):
        memory = OFF        # stores that register their App ID again each week without it
    else:
        memory = PREFERRED
    main_new = new_identifier(main.id, team)

    # The App ID: the team's, or a new one.
    app_id = next((a for a in sh.app_ids if a.identifier == main_new), None)
    if app_id is None:
        if ctx.team.free and len(sh.app_ids) >= portal_mod.FREE_APP_IDS:
            nxt = min((a.expires for a in sh.app_ids if a.expires > 0), default=None)
            raise InstallError("This Apple Account has used all %d App IDs for this week.%s" % (
                portal_mod.FREE_APP_IDS, " Another frees up on %s." % date(nxt) if nxt else ""))
        ctx.status("Registering an App ID for %s" % main.name)
        try:
            app_id = ctx.portal.add_app_id(team, main_new, main.name)
        except portal_mod.PortalError as e:
            if e.code in (9120, 9401) or "maximum" in e.message.lower():
                raise InstallError("Apple has no App ID left for %s this week (%s). Wait for one to expire."
                                   % (main.name, e))
            raise refused(e, "Apple refused the App ID %s (%s)." % (main_new, e))
        log("install: new App ID %s" % app_id.identifier)
        sh.app_ids.append(app_id)

    # Increased Memory Limit, then the app group, then the profile.
    if memory != OFF:
        ctx.status("Turning on Increased Memory Limit")
        try:
            ctx.portal.add_capability(team, app_id, INCREASED_MEMORY)
            log("install: Increased Memory Limit on %s" % app_id.identifier)
        except portal_mod.PortalError as e:
            if memory == REQUIRED or isinstance(e, portal_mod.Lost):
                raise refused(e, "Apple refused Increased Memory Limit, which %s needs (%s)." % (main.name, e))
            log("install: Increased Memory Limit left out: %s" % e)
    group = None if madeira else (
        "group.com.SideStore.SideStore.%s" % team if special == SIDESTORE_LC else "group.%s" % main_new)
    grouped = False
    if group:
        ctx.status("Setting up the app group")
        try:
            group_id = ctx.portal.group_id(team, group)
            if group_id:
                grouped = ctx.portal.assign_group(team, app_id, group_id)
            else:
                log("install: the team refuses app groups")
        except portal_mod.Lost:
            raise           # not without its group, for a connection that dropped
        except portal_mod.PortalError as e:
            log("install: app group %s: %s" % (group, e))
    ctx.status("Getting the profile for %s" % main.name)
    try:
        profile = ctx.portal.profile(team, app_id)
    except portal_mod.PortalError as e:
        raise refused(e, "Apple wouldn't issue a provisioning profile for %s (%s)." % (main.name, e))
    p = bundle.profile_plist(profile)
    expires = _unix(p.get("ExpirationDate"))
    entitlements = p.get("Entitlements")
    if not isinstance(entitlements, dict):
        raise InstallError("Apple's provisioning profile has no entitlements")
    entitlements = dict(entitlements)
    increased_memory = entitlements.get(INCREASED_MEMORY_ENTITLEMENT) is True
    entitlements["application-identifier"] = "%s.%s" % (team, main_new)
    entitlements["com.apple.developer.team-identifier"] = team
    if special in (SIDESTORE_LC, LIVECONTAINER):
        entitlements["keychain-access-groups"] = ["%s.com.kdt.livecontainer.shared" % team] + [
            "%s.com.kdt.livecontainer.shared.%d" % (team, n) for n in range(1, 128)]

    # Every app and extension bundle: the app's profile and entitlements.
    planned = {}
    for b in bundles:
        if b.kind == bundle.FRAMEWORK:
            continue
        new_id = main_new if b.dir == main.dir else extension_identifier(b.id, main.id, main_new)
        planned[b.dir] = bundle.Signing(new_id, profile, dict(entitlements))

    # What AltServer gives AltStore-family apps.
    cert = sh.cert
    info_edits, add_files = {}, []
    if grouped and group and special in (SIDESTORE, SIDESTORE_LC, ALTSTORE):
        for b in bundles:
            if b.kind != bundle.FRAMEWORK:
                info_edits.setdefault(b.dir, {})["ALTAppGroups"] = [group]
    if special == ALTSTORE:
        info_edits.setdefault(main.dir, {})["ALTDeviceID"] = ctx.udid
    if special in (SIDESTORE, SIDESTORE_LC, ALTSTORE, STIKSTORE):
        target = main
        if special == SIDESTORE_LC:
            target = next((b for b in bundles if b.kind == bundle.FRAMEWORK and b.id == "com.SideStore.SideStore"),
                          None)
        if target is not None and cert.machine_id and cert.serial:
            key, name = ("MachineID", "Certificate.p12") if special == STIKSTORE else (
                "ALTCertificateID", "ALTCertificate.p12")
            info_edits.setdefault(target.dir, {})[key] = cert.serial
            add_files.append(("%s/%s" % (target.dir, name), p12.pkcs12(cert.der, cert.key, cert.machine_id, "siboot")))
        if special == ALTSTORE and cert.machine_id and record is not None:
            add_files.append(("%s/ALTPairingFile.dat" % main.dir, seal_pairing(record.handed_over(),
                                                                                cert.machine_id)))

    leaf_info = der.cert_info(cert.der)
    common_name = der.name_value(leaf_info.subject, "2.5.4.3") or ""
    plan = bundle.Plan(codesign.Identity(cert.der, chain(cert.der), cert.key, team, common_name),
                       planned, info_edits, add_files)
    ctx.status("Signing")
    started = time.monotonic()
    out = signed_path()
    try:
        packing = bundle.sign(ipa, plan, out,
                              lambda n, t: ctx.progress("Signing %d of %d" % (n, t), n * 100 // max(t, 1)))
        ctx.status("Packing the app")
        size = ipa.write(packing)
    except BaseException:
        discard_signed()
        raise
    log("install: signed and packed in %.1f s (%.1f MB%s)" % (time.monotonic() - started, size / 1e6,
                                                             ", Increased Memory Limit" if increased_memory else ""))
    framework = next((b for b in bundles if b.kind == bundle.FRAMEWORK and b.id == "com.SideStore.SideStore"), None)
    return Prepared(ipa=out, source=ipa_path, bundle_id=main_new, original_id=main.id, name=main.name,
                    version=main.version, build=build, expires=expires, cert_serial=cert.serial,
                    info=dict(main.info), executable="%s/%s" % (main.dir, main.executable),
                    sidestore_executable="%s/%s" % (framework.dir, framework.executable) if framework else None,
                    watch_apps=list(ipa.watch_apps))


def signed_path():
    """Where a task's signed IPA is written (one task at a time), removed once
    it's installed, or once it won't be (`discard_signed`)."""
    return state.path("signed.ipa")


def discard_signed():
    """Removes the signed copy of an install that stopped before iOS had it:
    it's as big as the app."""
    try:
        os.remove(signed_path())
    except OSError:
        pass


def install(session, prepared, status):
    """Installs the signed IPA, and removes it."""
    try:
        services.install(session, prepared.ipa, status)
    except (services.ServiceError, OSError, Exception) as e:
        m = str(e).lower()
        if "maximum number of installed apps" in m or "maximum number of apps for free" in m:
            raise TooManyApps()
        if "applicationverificationfailed" in m:
            raise InstallError("iOS refused the app's signature (%s). Try again." % e)
        raise InstallError("iOS wouldn't install the app (%s)." % e)
    finally:
        try:
            os.remove(prepared.ipa)
        except OSError:
            pass


# Installed: what siboot remembers about an app it installed, for a refresh
# (installed.json): `build` which of SideInstaller's builds it is ("" for
# another app), `ipa` the IPA it was signed from, kept for signing it again.
# `jit_requests`: the kinds of JIT request found in its code (bundle.jit_requests), read once at its first JIT
# (`jit_read`).
FIELDS = {"bundle_id": "", "original_id": "", "name": "", "version": "", "build": "", "channel": "", "ipa": "",
          "team": "", "cert_serial": "", "expires": 0, "installed_at": 0, "jit_requests": [], "jit_read": False}


class Installed:
    def __init__(self, **kw):
        for k, default in FIELDS.items():
            v = kw.get(k)
            if isinstance(default, bool):
                ok = isinstance(v, bool)
            elif isinstance(default, int):
                ok = isinstance(v, int) and not isinstance(v, bool)
            elif isinstance(default, list):
                ok, v = isinstance(v, list), sorted(x for x in v if isinstance(x, str)) if isinstance(v, list) else v
            else:
                ok = isinstance(v, str)
            setattr(self, k, v if ok else (list(default) if isinstance(default, list) else default))

    def json(self):
        return {k: getattr(self, k) for k in FIELDS}


def _registry():
    return state.path("installed.json")


def installed():
    try:
        with open(_registry(), "rb") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    return [Installed(**d) for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []


def remember(entry):
    save([e for e in installed() if e.bundle_id != entry.bundle_id] + [entry])


def save(entries):
    try:
        state.write_private(_registry(), json.dumps([e.json() for e in entries], indent=2))
    except OSError:
        pass


def now():
    return int(time.time())


def _app_id_of(profile):
    """A profile's App ID without its team in front."""
    v = (profile.get("Entitlements") or {}).get("application-identifier")
    return v.split(".", 1)[1] if isinstance(v, str) and "." in v else ""


def profiles_on(session):
    """The profiles on the iPhone, read; one that can't be is left out."""
    out = []
    for p in services.profiles(session):
        try:
            out.append(bundle.profile_plist(p))
        except bundle.BundleError as e:
            log("install: a profile on the iPhone wasn't read (%s)" % e)
    return out


def current_profile(session, bundle_id):
    """The profile an installed app runs under: its App ID's, the one that
    lasts longest when the iPhone keeps several. None when there's none, or
    the iPhone doesn't say."""
    try:
        kept = profiles_on(session)
    except Exception as e:
        log("refresh: the iPhone's profiles weren't read (%s)" % e)
        return None
    return max((p for p in kept if _app_id_of(p) == bundle_id), key=lambda p: _unix(p.get("ExpirationDate")),
               default=None)


def _grants(new, old):
    """Whether an entitlement's value in a new profile covers the old one's:
    the same, or a list with everything the old one had."""
    if isinstance(old, list) and isinstance(new, list):
        return all(v in new for v in old)
    return new == old


def replacement_problem(old, new, bundle_id, udid, at):
    """Why the profile `new` Apple just issued can't stand in for `old`, the
    one the app runs under (None: not known), or None when it can: the app
    would be refused, or stop opening days later. SideInstaller 2.7.0's
    checks (ProfileRefresh.replacementProblem); an app they turn away is
    signed and installed again. Two are left out: siboot knows which
    certificate the app is signed with, so another one gone from the team
    changes nothing, and for a profile that lasts no longer, signing again
    would only get the same one."""
    if _app_id_of(new) != bundle_id:
        return "the new profile is for another App ID"
    if _unix(new.get("ExpirationDate")) <= at:
        return "the new profile has run out already"
    listed = [d.lower() for d in new.get("ProvisionedDevices") or [] if isinstance(d, str)]
    if udid and new.get("ProvisionsAllDevices") is not True and udid.lower() not in listed:
        return "the new profile doesn't list this iPhone"
    if old is None:
        return None
    granted = new.get("Entitlements") or {}
    for key, value in (old.get("Entitlements") or {}).items():
        if key not in granted or not _grants(granted[key], value):
            return "the new profile doesn't grant %s as the current one does" % key
    return None


def refresh_profile(ctx, session, sh, entry):
    """The quick refresh AltStore and SideStore do: an app signed with the
    certificate siboot still signs with only needs a new profile for its App
    ID, which misagent installs; nothing is signed or uploaded. The profile's
    expiry; InstallError says why it needs signing again."""
    if entry.cert_serial != sh.cert.serial:
        raise InstallError("it's signed with another certificate")
    app_id = next((a for a in sh.app_ids if a.identifier == entry.bundle_id), None)
    if app_id is None:
        raise InstallError("its App ID expired")
    try:
        profile = ctx.portal.profile(ctx.team.id, app_id)
    except portal_mod.PortalError as e:
        raise refused(e, str(e))
    p = bundle.profile_plist(profile)
    if not any(c == sh.cert.der for c in p.get("DeveloperCertificates") or []):
        raise InstallError("the new profile doesn't list its certificate")
    problem = replacement_problem(current_profile(session, entry.bundle_id), p, entry.bundle_id, ctx.udid, now())
    if problem:
        raise InstallError(problem)
    try:
        services.install_profile(session, profile)
    except services.ServiceError as e:
        raise InstallError(str(e))
    return _unix(p.get("ExpirationDate"))
