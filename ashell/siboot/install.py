"""From an IPA to an app on the iPhone, signed the way SideInstaller signs
(its vendored isideload, `Engine.performSign`):

* One App ID per app: the app's identifier with the team after it, made only
  when the team lacks it. Every extension is signed with the app's profile
  and entitlements, under the app's identifier plus its own suffix, so it
  costs no App ID of its own, unless iOS refuses the app that way
  (Customize's `own_ids`). With all 10 of a free Apple ID used, the app can
  take the App ID of one that's no longer on the iPhone (BariStore's).
* Increased Memory Limit on the App ID, where it's safe: not for an app
  store that renews its own App ID (SideStore, AltStore), which would
  register the next one without it. Madeira needs it.
* An app group, `group.<App ID>` (SideStore's inside LiveContainer), and
  every group the app came signed with, under this team, for every app but
  Madeira, which can't restore one on a new App ID.
* What AltServer gives AltStore-family apps: `ALTAppGroups`, the certificate
  as `ALTCertificate.p12` with `ALTCertificateID`, AltStore's `ALTDeviceID`
  and the pairing sealed as `ALTPairingFile.dat`; StikStore's
  `Certificate.p12`; LiveContainer's keychain groups.
* An Apple Watch app only when it's asked for, with App IDs of its own that
  list the paired Watch: device/watch.py puts it there.

With a certificate and profile of the user's own (owncert.py), Apple isn't
asked: the app is signed with that profile, under the identifier it allows.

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

from . import catalog, customize, der, state
from .apple import portal as portal_mod
from .device import services, watch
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

LIVECONTAINER_ID = "com.kdt.livecontainer"

# What the user answers to stop rather than revoke a certificate.
KEEP_IT = "Don't revoke anything"


class InstallError(Exception):
    pass


class TooManyApps(InstallError):
    """iOS (or tvOS) refused a fourth app signed with a free Apple ID."""

    def __init__(self, tv=False):
        super().__init__("This Apple TV already has three apps signed with a free Apple ID, the most tvOS allows, counting "
                         "expired ones. Delete one of them, then try again." if tv else
                         "iOS allows three apps signed with a free Apple ID on an iPhone at a time, and it refused a "
                         "fourth.")


def refused(e, message):
    """What to raise for a PortalError `e`: `message`, which says what Apple
    refused, or a lost connection as it is, since then it refused nothing."""
    return e if isinstance(e, portal_mod.Lost) else InstallError(message)


def livecontainer(main):
    """Which LiveContainer the app is: 1 for the first, 2 or 3 for one of its
    copies, 0 for any other app. The link it opens tells, as it tells them to
    LiveContainer, so one under a changed identifier is known too."""
    types = main.info.get("CFBundleURLTypes")
    schemes = {s.lower() for t in (types if isinstance(types, list) else []) if isinstance(t, dict)
               for s in t.get("CFBundleURLSchemes") or [] if isinstance(s, str)}
    for number, name in enumerate(("LiveContainer",) + bundle.COPIES, 1):
        if main.id.lower() == "com.kdt." + name.lower() or name.lower() in schemes:
            return number
    return 0


def special_of(main, bundles):
    if main.id == "com.rileytestut.AltStore":
        return ALTSTORE
    if main.id == "com.SideStore.SideStore":
        return SIDESTORE
    if main.id == "app.stik.store":
        return STIKSTORE
    if any(b.kind == bundle.FRAMEWORK and b.id == "com.SideStore.SideStore" for b in bundles):
        return SIDESTORE_LC
    return LIVECONTAINER if livecontainer(main) else None


class Shared:
    """What one install, or one refresh pass, asks Apple once for every app:
    the certificate, and the team's App IDs (ones the task makes join them)."""

    def __init__(self, cert, app_ids):
        self.cert, self.app_ids = cert, app_ids


# What an install signs for (Context.what).
THIS_IPHONE, THEIR_IPHONE, APPLE_TV = "this iPhone", "their iPhone", "the Apple TV"


class Context:
    """`ask(title, message, options)`: the user's pick (None cancels);
    `status(text)`, `progress(text, pct)` for the page. `portal` and `team`
    are None where a certificate of the user's own signs. `what`: the device
    it signs for: this iPhone, someone else's (Side by Side) or an Apple TV,
    whose profiles are tvOS's (`platform`). `apps()`: the apps on it
    (services.installed_apps; None when they can't be read), and those of the
    user's other devices, which use App IDs too; `watches()`: the UDIDs of
    the Apple Watches paired with it. Both are asked for only when they're
    needed."""

    def __init__(self, portal, team, udid, device_name, ask, status, progress, what=THIS_IPHONE, apps=None, watches=None):
        self.portal, self.team, self.udid, self.device_name = portal, team, udid, device_name
        self.ask, self.status, self.progress, self.what = ask, status, progress, what
        self.apps, self.watches = apps or (lambda: None), watches or (lambda: [])
        self.platform = (portal_mod.TV,) if what == APPLE_TV else ()       # Portal's last argument, if any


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


def renew_certificate(ctx, sh):
    """Has `sh` sign with a new certificate in place of the one iOS refused,
    which is revoked if Apple still lists it."""
    team, old = ctx.team.id, sh.cert.serial
    if any(c.serial == old for c in ctx.portal.certificate_list(team)):
        ctx.status("Revoking the certificate")
        log("install: revoking certificate %s, which iOS refused" % old)
        ctx.portal.revoke(team, old)
    sh.cert = certificate(ctx)


def shared(ctx):
    """The certificate, the iPhone registered with the team, and the team's
    App IDs, at the same time."""
    ctx.status("Registering %s and getting the certificate" % ctx.what)
    team = ctx.team.id
    with ThreadPoolExecutor(3) as pool:
        cert = pool.submit(certificate, ctx)
        device = pool.submit(ctx.portal.ensure_device, team, ctx.udid, ctx.device_name, *ctx.platform)
        app_ids = pool.submit(ctx.portal.app_ids, team)
        try:
            device.result()
        except portal_mod.PortalError as e:
            raise refused(e, "Apple wouldn't register %s (%s)." % (ctx.what, e))
        return Shared(cert.result(), app_ids.result())


class Prepared:
    """A signed IPA ready to install, and what it is: `bundle_id` as
    installed (with the team), `version` the app's own, `shown_version` the
    one it says it is, `build` which of SideInstaller's builds it is,
    `expires` when its signing runs out (unix seconds; 0 unknown), `info` the
    app's Info.plist, `executable` / `sidestore_executable` the zip entries
    of the main executable and SideStore's inside LiveContainer, for the
    hand-off, `watch_apps` the Apple Watch apps signing left out, `for_watch`
    whether one was signed for a paired Watch. `number`: its build number,
    `ids` the identifiers of its extensions and Watch app that have an App ID
    of their own (by folder), `sharing` how many extensions were signed with
    the app's profile instead, `groups` its app groups, `copy` which copy of
    LiveContainer it is, `reused` whether it took another app's App ID, `tv`
    whether it's for an Apple TV."""

    def __init__(self, **kw):
        self.watch_apps, self.shown_version, self.number, self.copy = [], "", "", ""
        self.ids, self.groups, self.sharing, self.for_watch, self.reused, self.tv = {}, [], 0, False, False, False
        self.__dict__.update(kw)


def new_identifier(original, team):
    """The identifier the app gets: its own with the team after it."""
    return original if original.endswith("." + team) else "%s.%s" % (original, team)


def extension_identifier(ext, main_old, main_new):
    """Each extension's identifier under the app's new one."""
    if ext.startswith(main_old + "."):
        return "%s.%s" % (main_new, ext[len(main_old) + 1:])
    return "%s.%s" % (main_new, ext.rsplit(".", 1)[-1] or "extension")


def identifiers(bundles, main, main_new, before=None):
    """The identifier each app and extension bundle gets, by folder: the one it
    has already (`before`), else its own under the app's; never the same one
    twice, which iOS refuses."""
    out = {main.dir: main_new}
    for b in sorted(bundles, key=lambda b: b.depth()):
        if b.dir == main.dir or b.kind == bundle.FRAMEWORK:
            continue
        name = (before or {}).get(b.dir) or ""
        if not name.startswith(main_new + "."):
            name = extension_identifier(b.id, main.id, main_new)
        n, wanted = 2, name
        while name in out.values():
            name, n = "%s%d" % (wanted, n), n + 1
        out[b.dir] = name
    return out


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


def app_id_cost(sh, original_id, team, identifier="", parts=()):
    """What the App IDs signing makes would leave a free team with, for the
    question before a custom IPA is signed: (new, left, next expiry), or
    None when it makes none. `identifier`: the App ID it takes, when that
    isn't its own. `parts`: the identifiers its extensions and Apple Watch
    apps have in the IPA, for those that get an App ID each
    (bundle.part_ids)."""
    main, known = identifier or new_identifier(original_id, team.id), {a.identifier for a in sh.app_ids}
    new = {main, *(extension_identifier(p, original_id, main) for p in parts)} - known
    if not team.free or not new:
        return None
    return len(new), max(portal_mod.FREE_APP_IDS - len(sh.app_ids), 0), next_free(sh.app_ids)


def next_free(app_ids):
    """When the next App ID expires, which makes room for another; None when
    Apple gave no dates."""
    return min((a.expires for a in app_ids if a.expires > 0), default=None)


def team_of(app):
    """The team an installed app is signed for, "" when iOS doesn't say."""
    v = (app.get("Entitlements") or {}).get("application-identifier")
    return v.split(".", 1)[0] if isinstance(v, str) and "." in v else ""


def signed_for(apps, team):
    """The identifiers of the installed `apps` that `team` signed: only those
    can use one of its App IDs."""
    return [a["CFBundleIdentifier"] for a in apps if isinstance(a.get("CFBundleIdentifier"), str) and
            team_of(a) == team]


def as_apps(entries):
    """The apps siboot remembers (`Installed`) as a device lists them: for the
    App IDs in use on one that isn't asked."""
    return [{"CFBundleIdentifier": e.bundle_id, "CFBundleDisplayName": e.name, "Entitlements": {
        "application-identifier": "%s.%s" % (e.team, e.bundle_id)}} for e in entries if not e.signed_by]


def user_of(identifier, installed_ids):
    """Which of these installed apps an App ID belongs to: the one under that
    identifier, or the one it's an extension of; None when it's free."""
    return next((i for i in installed_ids if identifier == i or identifier.startswith(i + ".")), None)


def fit_app_ids(ctx, sh, main, own, ids, may_move):
    """Makes the App IDs of the bundles `own` fit the 10 of a free team. When
    the app needs a new one and there's none left, the user picks one of an
    app that's gone from the iPhone (`may_move`: not when it's on the iPhone
    under its identifier already), which is returned; extensions and Watch
    apps take unused ones under the app's. InstallError when that isn't
    enough. A paid team has no such limit."""
    known = {a.identifier for a in sh.app_ids}
    missing = [b for b in own if ids[b.dir] not in known]
    left = max(portal_mod.FREE_APP_IDS - len(sh.app_ids), 0)
    if not ctx.team.free or len(missing) <= left:
        return None
    nxt, apps = next_free(sh.app_ids), ctx.apps()
    when = " Another frees up on %s." % date(nxt) if nxt else ""
    here = signed_for(apps or [], ctx.team.id)
    free = [a for a in sh.app_ids if "*" not in a.identifier and user_of(a.identifier, here) is None and
            a.identifier not in ids.values()] if apps is not None else []
    needs_one = any(b.dir == main.dir for b in missing)
    if left:
        short = "%s needs %d App IDs, and %d of the %d for this week %s left.%s" % (
            main.name, len(missing), left, portal_mod.FREE_APP_IDS, "is" if left == 1 else "are", when)
    else:
        short = "This Apple Account has used all %d App IDs for this week.%s" % (portal_mod.FREE_APP_IDS, when)
    if needs_one and may_move and free:
        labels = ["%s (%s)" % (a.name, a.identifier) for a in free]
        pick = ctx.ask("Not enough App IDs", "%s %s can take the App ID of an app that's no longer on %s. "
                       "Which one?" % (short, main.name, ctx.what), labels)
        if pick not in labels:
            raise InstallError("Install cancelled.")
        return free[labels.index(pick)].identifier
    for b in missing:
        at = next((a for a in free if a.identifier.startswith(ids[main.dir] + ".")), None)
        if at is not None and b.dir != main.dir:
            free.remove(at)
            log("install: %s takes the App ID %s, which nothing uses" % (b.name, at.identifier))
            ids[b.dir] = at.identifier
    if sum(1 for b in own if ids[b.dir] not in known) > left:
        raise InstallError(short)
    return None


def _unix(v):
    if isinstance(v, datetime.datetime):
        return calendar.timegm(v.utctimetuple())
    return 0


def app_groups(ipa, identifier, team, build, special, copy=()):
    """The app groups the app `ipa` holds gets as `identifier`, in the order an
    app looks through them: siboot's own for it (`group.<App ID>`, SideStore's
    in LiveContainer), then every one it came signed with, with the team after
    it as AltStore and SideStore write them. An app that has several finds no
    container for the ones it isn't given (BariStore 1.7.4). `copy`: those of
    the LiveContainer it's a copy of, alone.

    LiveContainer looks for the apps it shares, and the certificate it was
    given, in SideStore's or AltStore's group when it has one, else in the
    first it has. It comes signed with both, but only gets its own, as ever:
    with another it would find neither again. A copy that LiveContainer made
    comes signed with the groups the two have in common."""
    if copy:
        return list(copy)
    if build == catalog.MADEIRA:
        return []
    own = "group.com.SideStore.SideStore.%s" % team if special == SIDESTORE_LC else "group.%s" % identifier
    theirs = [new_identifier(g, team) for g in ipa.signed_app_groups()]
    if special == LIVECONTAINER and theirs and livecontainer(ipa.main_app()) > 1:
        return list(dict.fromkeys(theirs))
    if special in (SIDESTORE, ALTSTORE, LIVECONTAINER):
        return [own]
    return list(dict.fromkeys([own] + theirs))


def livecontainer_groups(ctx):
    """The app groups of the LiveContainer on the iPhone, in its order, through
    which its copies share its apps (LCSharedUtils.appGroupID)."""
    team = ctx.team.id
    for a in ctx.apps() or []:
        if str(a.get("CFBundleIdentifier")).lower().startswith("com.kdt.livecontainer.") and team_of(a) == team:
            groups = (a.get("Entitlements") or {}).get(bundle.APP_GROUPS)
            groups = [g for g in groups if isinstance(g, str)] if isinstance(groups, list) else []
            if groups:
                return groups
    lc = next((e for e in installed() if e.team == team and not e.signed_by and not e.copy and (
        e.build == catalog.LIVECONTAINER or e.original_id == LIVECONTAINER_ID)), None)
    if lc is None:
        raise InstallError("Install LiveContainer with this Apple ID first: its copies share its apps.")
    return list(lc.groups) or ["group.com.SideStore.SideStore.%s" % team if lc.build == catalog.LIVECONTAINER else
                               "group.%s" % lc.bundle_id]


def on_watch(b):
    """Whether the bundle `b` runs on the Apple Watch."""
    return bundle.watch_app(b.dir + "/") is not None


def wants_memory(ipa, bundles):
    """The extensions of `bundles` that came signed with a memory entitlement:
    with an App ID of their own they need Increased Memory Limit on it too
    (LiveContainer's LiveProcess, which runs apps in their own windows)."""
    with bundle.archive(ipa.path) as reader:
        return {b.dir for b in bundles if not on_watch(b) and any(
            ipa.signed_entitlements(b.dir + "/" + b.executable, reader).get(k) is True
            for k in (INCREASED_MEMORY_ENTITLEMENT, "com.apple.developer.kernel.extended-virtual-addressing"))}


def app_id_of(ctx, sh, b, identifier):
    """The team's App ID `identifier`, registered for the bundle `b` when it
    doesn't have it."""
    app_id = next((a for a in sh.app_ids if a.identifier == identifier), None)
    if app_id is not None:
        return app_id
    ctx.status("Registering an App ID for %s" % b.name)
    try:
        app_id = ctx.portal.add_app_id(ctx.team.id, identifier, b.name)
    except portal_mod.PortalError as e:
        if e.code in (9120, 9401) or "maximum" in e.message.lower():
            raise InstallError("Apple has no App ID left for %s this week (%s). Wait for one to expire."
                               % (b.name, e))
        raise refused(e, "Apple refused the App ID %s (%s)." % (identifier, e))
    log("install: new App ID %s" % app_id.identifier)
    sh.app_ids.append(app_id)
    return app_id


def apple_profiles(ctx, sh, ipa, main, own, ids, build, special, groups, watches):
    """Has Apple allow the bundles `own` (the app first, then any other with an
    App ID of its own) under their `ids`: App IDs, what those may do, and the
    profiles, which list the `watches` for what runs there. ({folder:
    profile}, the app groups they have)"""
    team = ctx.team.id
    if build == catalog.MADEIRA:
        memory = REQUIRED
    elif special in (SIDESTORE, SIDESTORE_LC, ALTSTORE, STIKSTORE):
        memory = OFF        # stores that register their App ID again each week without it
    else:
        memory = PREFERRED

    app_ids = {b.dir: app_id_of(ctx, sh, b, ids[b.dir]) for b in own}
    for udid in watches:
        # watchOS refuses an app whose profile doesn't list the Watch. The iPhone's app installs all the same.
        try:
            ctx.portal.ensure_device(team, udid, "Apple Watch", portal_mod.WATCH)
        except portal_mod.Lost:
            raise
        except portal_mod.PortalError as e:
            log("install: an Apple Watch wasn't registered: %s" % e)

    # Increased Memory Limit, then the app groups, then the profile.
    if memory != OFF:
        ctx.status("Turning on Increased Memory Limit")
        too = wants_memory(ipa, own[1:]) if own[1:] else ()
        for b in own:
            if b.dir != main.dir and b.dir not in too:
                continue
            app_id = app_ids[b.dir]
            try:
                ctx.portal.add_capability(team, app_id, INCREASED_MEMORY)
                log("install: Increased Memory Limit on %s" % app_id.identifier)
            except portal_mod.PortalError as e:
                if memory == REQUIRED or isinstance(e, portal_mod.Lost):
                    raise refused(e, "Apple refused Increased Memory Limit, which %s needs (%s)." % (main.name, e))
                log("install: Increased Memory Limit left out: %s" % e)
    grouped = []
    if groups:
        ctx.status("Setting up the app group")
        try:
            portal_ids = ctx.portal.group_ids(team, groups)
            if not portal_ids:
                log("install: the team refuses app groups")
            elif all([ctx.portal.assign_groups(team, a, list(portal_ids.values())) for a in app_ids.values()]):
                grouped = list(portal_ids)
        except portal_mod.Lost:
            raise           # not without its groups, for a connection that dropped
        except portal_mod.PortalError as e:
            log("install: app groups %s: %s" % (", ".join(groups), e))
    ctx.status("Getting the profile for %s" % main.name)

    def profile(b):
        try:
            return ctx.portal.profile(team, app_ids[b.dir], *([portal_mod.WATCH] if on_watch(b) else ctx.platform))
        except portal_mod.PortalError as e:
            raise refused(e, "Apple wouldn't issue a provisioning profile for %s (%s)." % (b.name, e))

    with ThreadPoolExecutor(min(len(own), 4)) as pool:
        return dict(zip([b.dir for b in own], pool.map(profile, own))), grouped


def in_order(entitlements, groups):
    """A profile's entitlements with its app groups in siboot's order: an app
    that takes the first one it has goes on finding what it kept there."""
    has = entitlements.get(bundle.APP_GROUPS)
    if groups and isinstance(has, list):
        entitlements[bundle.APP_GROUPS] = [g for g in groups if g in has] + [g for g in has if g not in groups]
    return entitlements


def sign(ctx, sh, ipa_path, build, record, kept=None, own=None, entry=None):
    """Signs the IPA at `ipa_path` for this iPhone. `record` is the pairing,
    which AltStore 2.3 takes sealed in its bundle; `kept` what the user
    changes in the app first (customize.Kept); `own` the certificate and
    profile of theirs that sign it (owncert.Pair), with no `sh`: Apple isn't
    asked then. `entry`: the app on the iPhone it takes the place of
    (`Installed`), whose identifiers it keeps."""
    choices = kept.choices() if kept is not None else customize.clean({})
    watches = ctx.watches() if choices["watch"] and own is None else []
    ctx.status("Reading the app")
    shown = [-1]

    def reading(done, total):
        pct = done * 100 // max(total, 1)
        if pct != shown[0]:
            shown[0] = pct
            ctx.progress("Reading the app", pct)

    ipa = bundle.Ipa(ipa_path, reading, watch=bool(watches))
    main = ipa.main_app()
    bundles = ipa.bundles()
    for_watch = bool(watches and ipa.watch_apps)
    if ipa.watch_apps and not for_watch:
        log("install: %s's Apple Watch app left out (%s)" % (main.name, ", ".join(ipa.watch_apps)))
    if ipa.stray_links:
        log("install: links that lead out of the app left out (%s)" % ", ".join(ipa.stray_links[:5]))
    if ipa.leftovers:
        log("install: %d file(s) macOS added to the IPA left out (__MACOSX, ._ files)" % ipa.leftovers)
    special = special_of(main, bundles)
    build = build or catalog.recognize(main.id, special == SIDESTORE_LC)
    original, extra, shared_groups = main, None, []
    copy = choices["copy"] if main.id == LIVECONTAINER_ID else ""
    if copy and own is not None:
        raise InstallError("siboot makes copies of LiveContainer with an Apple ID only. Pick yours under Settings › Signing.")
    if copy:
        # A copy of LiveContainer: no SideStore in it, and nothing to hand over.
        shared_groups = livecontainer_groups(ctx)
        ctx.status("Changing %s" % main.name)
        bundle.livecontainer_copy(ipa, copy, ctx.team.id)
        build, special = None, LIVECONTAINER
        original = main = ipa.main_app()
        bundles = ipa.bundles()
    if kept is not None:
        # What the app is was read before: another identifier doesn't change how it's set up.
        ctx.status("Changing %s" % main.name)
        changes, extra = customize.apply(ipa, kept, copy)
        if changes:
            log("install: customized: %s" % "; ".join(changes))
            main, bundles = ipa.main_app(), ipa.bundles()
    if for_watch and ipa.drop_unmatched_watch_siri():
        log("install: Siri intents the app doesn't have were taken out of its Apple Watch app")
        bundles = ipa.bundles()
    signed, profiles, reused = [b for b in bundles if b.kind != bundle.FRAMEWORK], {}, False
    if own is not None:
        leaf, issuers, key, serial, machine_id = own.cert, own.chain(), own.key, own.serial, ""
        team, prefix = own.cert_team or own.team, own.prefix
        main_new, profile, expires = own.identifier(main.id), own.der, own.expires
        ids = identifiers(signed, main, main_new)
        entitlements, groups = dict(own.entitlements), own.groups() or []
        log("install: signing %s as %s with the imported certificate %s and the profile “%s” (App ID %s.%s)" % (
            main.id, main_new, own.name, own.profile_name, prefix, own.pattern))
    else:
        cert, team = sh.cert, ctx.team.id
        leaf, issuers, key, serial, machine_id = cert.der, chain(cert.der), cert.key, cert.serial, cert.machine_id
        stays = catalog.renews_itself(original.id, special == SIDESTORE_LC)
        prefix, usual = team, new_identifier(main.id, team)
        # The App ID picked for it is one that's free on the user's devices.
        picked = choices["app_id"] if ctx.what != THEIR_IPHONE and not stays else ""
        main_new = entry.bundle_id if entry is not None else picked or usual
        ids = identifiers(signed, main, main_new, entry.ids if entry is not None else None)
        # The app first: any other bundle that has an App ID of its own comes after it.
        mine = [main] + [b for b in signed if b.dir != main.dir and (choices["own_ids"] or on_watch(b))]
        taken = fit_app_ids(ctx, sh, main, mine, ids, entry is None and not stays)
        if taken:
            log("install: %s takes the App ID %s, whose app is gone" % (main.name, taken))
            main_new, ids = taken, identifiers(signed, main, taken)
            fit_app_ids(ctx, sh, main, mine, ids, False)
        reused = main_new != usual
        profiles, groups = apple_profiles(ctx, sh, ipa, main, mine, ids, build, special, app_groups(
            ipa, main_new, team, build, special, shared_groups), watches if for_watch else [])
        profile, expires, granted_by = profiles[main.dir], 0, {}
        for d, data in profiles.items():
            p = bundle.profile_plist(data)
            if not isinstance(p.get("Entitlements"), dict):
                raise InstallError("Apple's provisioning profile has no entitlements")
            until = _unix(p.get("ExpirationDate"))
            expires = min(expires, until) if expires and until else expires or until
            granted_by[d] = in_order(dict(p["Entitlements"], **{
                "application-identifier": "%s.%s" % (team, ids[d]), "com.apple.developer.team-identifier": team}), groups)
        entitlements = granted_by[main.dir]
    increased_memory = entitlements.get(INCREASED_MEMORY_ENTITLEMENT) is True
    if special in (SIDESTORE_LC, LIVECONTAINER):
        if own is None or own.keeps_keychains_apart():
            for rights in [entitlements] if own is not None else granted_by.values():
                rights["keychain-access-groups"] = ["%s.com.kdt.livecontainer.shared" % prefix] + [
                    "%s.com.kdt.livecontainer.shared.%d" % (prefix, n) for n in range(1, 128)]
        else:
            log("install: the profile doesn't allow LiveContainer's keychain groups, so its apps share one")
    if extra:
        entitlements = customize.merge_entitlements(entitlements, extra, prefix)

    # Every app and extension bundle: the app's profile and entitlements, or those of an App ID of its own.
    planned = {}
    for b in signed:
        granted = dict(entitlements)
        if own is not None and own.wildcard:
            granted["application-identifier"] = "%s.%s" % (prefix, ids[b.dir])
        if b.dir in profiles and b.dir != main.dir:
            granted = granted_by[b.dir]
        planned[b.dir] = bundle.Signing(ids[b.dir], profiles.get(b.dir, profile), granted)

    # What AltServer gives AltStore-family apps. A certificate of the user's own isn't put in them: they only sign with
    # one of their Apple ID's.
    info_edits, add_files = {}, []
    if groups and special != LIVECONTAINER:
        # As AltStore and SideStore list them for the app. One that takes the first finds its own there, not siboot's.
        listed = groups if special else groups[1:] + groups[:1]
        for b in signed:
            info_edits.setdefault(b.dir, {})["ALTAppGroups"] = list(listed)
    if special == ALTSTORE:
        info_edits.setdefault(main.dir, {})["ALTDeviceID"] = ctx.udid
    if special in (SIDESTORE, SIDESTORE_LC, ALTSTORE, STIKSTORE):
        target = main
        if special == SIDESTORE_LC:
            target = next((b for b in bundles if b.kind == bundle.FRAMEWORK and b.id == "com.SideStore.SideStore"),
                          None)
        if target is not None and machine_id and serial:
            names, file = ("MachineID", "Certificate.p12") if special == STIKSTORE else (
                "ALTCertificateID", "ALTCertificate.p12")
            info_edits.setdefault(target.dir, {})[names] = serial
            add_files.append(("%s/%s" % (target.dir, file), p12.pkcs12(leaf, key, machine_id, "siboot")))
        if special == ALTSTORE and machine_id and record is not None:
            add_files.append(("%s/ALTPairingFile.dat" % main.dir, seal_pairing(record.handed_over(), machine_id)))

    common_name = der.name_value(der.cert_info(leaf).subject, "2.5.4.3") or ""
    plan = bundle.Plan(codesign.Identity(leaf, issuers, key, team, common_name), planned, info_edits, add_files)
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
    return Prepared(ipa=out, source=ipa_path, bundle_id=main_new, original_id=original.id, name=main.name,
                    version=original.version, shown_version=main.version, build=build, expires=expires,
                    cert_serial=serial,
                    info=dict(main.info), executable="%s/%s" % (main.dir, main.executable),
                    sidestore_executable="%s/%s" % (framework.dir, framework.executable) if framework else None,
                    watch_apps=[] if for_watch else list(ipa.watch_apps), for_watch=for_watch,
                    number=main.info.get("CFBundleVersion") if isinstance(main.info.get("CFBundleVersion"), str) else "",
                    ids={d: ids[d] for d in profiles if d != main.dir}, groups=list(groups), copy=copy, reused=reused,
                    sharing=0 if own is not None else len(signed) - len(profiles), tv=ctx.what == APPLE_TV)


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


class SharedProfileRefused(InstallError):
    """iOS refused an app for something its extensions can cause, signed with
    the app's own profile: with an App ID each, it may take them."""


class CertificateRefused(InstallError):
    """iOS (or tvOS) takes nothing signed with this certificate any more."""

    def __init__(self, tv=False):
        super().__init__("tvOS says the certificate that signed it is no longer valid: it was revoked or has run out. In "
                         "Tools, under Certificates, revoke siboot's, then try again: siboot makes a new one." if tv else
                         "iOS says the certificate that signed it is no longer valid: it was revoked or has run out. In "
                         "Tools, under Certificates, revoke siboot's, then try again: siboot makes a new one.")


class ProfileBanned(InstallError):
    """iOS (or tvOS) takes no app signed with this provisioning profile: Apple
    has banned it. Another certificate or more App IDs don't change that."""

    def __init__(self, tv=False):
        super().__init__("tvOS says the provisioning profile that signed it is banned (0xe8008024). Trying again probably "
                         "won't help: sign it with another Apple ID." if tv else
                         "iOS says the provisioning profile that signed it is banned (0xe8008024). Trying again probably "
                         "won't help: sign it with another Apple ID.")


# What iOS says of a refusal that extensions signed with the app's profile can cause.
SIGNING_WORDS = ("verif", "entitlement", "identifier", "profile", "signature", "plugin", "extension", "appex")


def install(session, prepared, status, landed=None):
    """Installs the signed IPA, and removes it, unless its Apple Watch app is
    still to go to the Watch. `landed()`: whether the app is on the iPhone
    after all, asked when iOS's answer was lost: a second install would only
    get in the first one's way."""
    tv = prepared.tv
    try:
        try:
            services.install(session, prepared.ipa, status)
        except services.InstallUnconfirmed:
            if landed is None or not landed():
                raise
            log("install: it was installed, though the answer was lost")
    except (services.ServiceError, OSError, Exception) as e:
        m = str(e).lower()
        if "maximum number of installed apps" in m or "maximum number of apps for free" in m:
            raise TooManyApps(tv)
        if "0xe8008018" in m or "identity used to sign the executable is no longer valid" in m:
            log("install: refused for its certificate: %s" % e)
            raise CertificateRefused(tv)
        if "0xe8008024" in m or "provisioning profile is banned" in m:
            log("install: refused for its profile: %s" % e)
            raise ProfileBanned(tv)
        if isinstance(e, services.InstallUnconfirmed):
            raise InstallError(("The connection to the Apple TV was lost while it installed %s, and it isn't there yet. "
                                "Look for it on its Home Screen before you try again." if tv else
                                "The connection to the iPhone was lost while iOS installed %s, and it isn't there yet. "
                                "Look for it on the Home Screen before you try again.") % prepared.name)
        kind = SharedProfileRefused if prepared.sharing and any(w in m for w in SIGNING_WORDS) else InstallError
        if "applicationverificationfailed" in m:
            raise kind(("tvOS refused the app's signature (%s). Try again." if tv else
                        "iOS refused the app's signature (%s). Try again.") % e)
        raise kind(("tvOS wouldn't install the app (%s)." if tv else "iOS wouldn't install the app (%s).") % e)
    finally:
        if not prepared.for_watch:
            try:
                os.remove(prepared.ipa)
            except OSError:
                pass


def landed(prepared, before, apps):
    """Whether `apps`, the iPhone's now, have the app `prepared` was signed as,
    put there since `before`. Its version alone doesn't tell a refresh from
    the copy that was there; its folder does, a new one at every install."""
    of = lambda listed: next((a for a in listed if a.get("CFBundleIdentifier") == prepared.bundle_id), None)
    old, new = of(before), of(apps)
    return bool(new and new.get("ProfileValidated") is True and
                (new.get("CFBundleShortVersionString") or "", new.get("CFBundleVersion") or "") ==
                (prepared.shown_version, prepared.number) and
                (old is None or bool(old.get("Path") and new.get("Path")) and old["Path"] != new["Path"]))


WATCH_TOO_OLD = "Its Apple Watch app doesn't run on this Watch."


def put_on_watch(session, prepared, ask_trust, installing):
    """Sends the signed IPA's Apple Watch app to the paired Watch, once the
    app is on the iPhone, and removes the IPA. Why it isn't there, in words;
    "" when it is."""
    try:
        watch.install(session, prepared.ipa, ask_trust, installing)
        return ""
    except watch.TooOld as e:
        log("watch: not installed: %s" % e)
        return WATCH_TOO_OLD
    except Exception as e:          # the iPhone's app is in place all the same
        log("watch: not installed: %s: %s" % (type(e).__name__, e))
        return "Its Apple Watch app wasn't installed. Unlock the Watch, keep it close and refresh the app to try again."
    finally:
        discard_signed()


# Installed: what siboot remembers about an app it installed, for a refresh
# (installed.json): `build` which of SideInstaller's builds it is ("" for
# another app), `ipa` the IPA it was signed from, kept for signing it again.
# `jit_requests`: the kinds of JIT request found in its code (bundle.jit_requests), read once at its first JIT
# (`jit_read`). `shown_version`: the version it says it is, when that was
# changed on the Customize page. `signed_by`: the imported certificate that
# signs it (owncert.Pair.id), which its identifier depends on; "" for the Apple ID.
# `number`, `path`: its build number, and its folder on the iPhone, a new one at every install: they tell when another
# tool installed it since. `ids`, `groups`, `copy`, `reused`: as Prepared's. `watch_until`: when its Apple Watch app
# stops opening. `url`, `sha256`: where its IPA was downloaded, to get it again.
FIELDS = {"bundle_id": "", "original_id": "", "name": "", "version": "", "shown_version": "", "build": "",
          "channel": "", "ipa": "", "team": "", "cert_serial": "", "signed_by": "", "expires": 0, "installed_at": 0,
          "jit_requests": [], "jit_read": False, "number": "", "path": "", "ids": {}, "groups": [], "copy": "",
          "reused": False, "watch_until": 0, "url": "", "sha256": ""}


class Installed:
    def __init__(self, **kw):
        for k, default in FIELDS.items():
            v = kw.get(k)
            if isinstance(default, bool):
                ok = isinstance(v, bool)
            elif isinstance(default, int):
                ok = isinstance(v, int) and not isinstance(v, bool)
            elif isinstance(default, list):
                ok, v = isinstance(v, list), [x for x in v if isinstance(x, str)] if isinstance(v, list) else v
                if k == "jit_requests" and ok:
                    v = sorted(v)
            elif isinstance(default, dict):
                ok, v = isinstance(v, dict), {a: b for a, b in v.items() if isinstance(a, str) and isinstance(b, str)} \
                    if isinstance(v, dict) else v
            else:
                ok = isinstance(v, str)
            setattr(self, k, v if ok else type(default)(default))

    def json(self):
        return {k: getattr(self, k) for k in FIELDS}

    def source_id(self):
        """The identifier its sources list it under: LiveContainer's for a copy
        of it."""
        return LIVECONTAINER_ID if self.copy else self.original_id

    def now_as(self, prepared, signed_by=""):
        """What signing it again and installing it changed."""
        self.version, self.number, self.path = prepared.version, prepared.number, ""
        self.shown_version = prepared.shown_version if prepared.shown_version != prepared.version else ""
        self.ids, self.groups = dict(prepared.ids), list(prepared.groups)
        self.cert_serial, self.signed_by, self.expires = prepared.cert_serial, signed_by, prepared.expires


def _registry():
    return state.path("installed.json")


def installed():
    return installed_in(_registry())


def installed_in(path):
    """The apps siboot remembers in the file at `path`."""
    try:
        with open(path, "rb") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    return [Installed(**d) for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []


def remember(entry):
    save([e for e in installed() if e.bundle_id != entry.bundle_id] + [entry])


def under_another(original_id, team):
    """The app `original_id` where siboot installed it under another app's App
    ID, so that installing it again updates that one; None when it's under its
    own, or not here."""
    here = [e for e in installed() if e.original_id == original_id and e.team == team and not e.signed_by]
    if any(e.bundle_id == new_identifier(original_id, team) for e in here):
        return None
    return next((e for e in here if e.reused), None)


def places_seen(apps):
    """Keeps the folder each app siboot installed has on the iPhone (`apps`),
    for those it isn't known of yet."""
    entries = installed()
    if places_in(entries, apps):
        save(entries)


def places_in(entries, apps):
    """Gives each of `entries` its folder on the device whose `apps` these are,
    where it isn't known yet: whether there was one."""
    at = {a.get("CFBundleIdentifier"): a["Path"] for a in apps if isinstance(a.get("Path"), str)}
    new = [e for e in entries if not e.path and at.get(e.bundle_id)]
    for e in new:
        e.path = at[e.bundle_id]
    return bool(new)


def save(entries, path=None):
    try:
        state.write_private(path or _registry(), json.dumps([e.json() for e in entries], indent=2))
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


def current_profile(session, bundle_id, team=None, kept=None):
    """The profile an installed app runs under: its App ID's, the one that
    lasts longest when the iPhone keeps several. `team`: that team's only, as
    a wildcard App ID (`*`) can be anyone's. `kept`: the iPhone's profiles,
    when they were read already. None when there's none, or the iPhone doesn't
    say."""
    try:
        kept = profiles_on(session) if kept is None else kept
    except Exception as e:
        log("refresh: the iPhone's profiles weren't read (%s)" % e)
        return None
    return max((p for p in kept if _app_id_of(p) == bundle_id and
                (team is None or team in (p.get("TeamIdentifier") or []))),
               key=lambda p: _unix(p.get("ExpirationDate")), default=None)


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


def replaced(entry, app):
    """Why a new profile alone won't do for `entry`, by the app the iPhone has
    now (`app`): another tool installed it again, so it may be signed with
    another certificate. None when siboot's install is still the one there,
    or when the other tool put another version there: the IPA siboot has would
    take its place."""
    if not entry.path or not app.get("Path") or app["Path"] == entry.path:
        return None
    same = (app.get("CFBundleShortVersionString"), app.get("CFBundleVersion")) == (
        entry.shown_version or entry.version, entry.number)
    log("refresh: %s was installed again by another tool%s" % (entry.name, "" if same else ", as another version"))
    return "another tool installed it again" if same else None


def lacks(app, profile):
    """What an installed app is signed to do that a new profile doesn't grant,
    so that iOS wouldn't open it any more; [] for none, or when iOS doesn't
    say what it's signed with."""
    signed, given = app.get("Entitlements") or {}, profile.get("Entitlements") or {}
    groups = signed.get(bundle.APP_GROUPS)
    return sorted(k for k, v in signed.items() if k.startswith("com.apple.developer.") and v and k not in given) + [
        g for g in (groups if isinstance(groups, list) else []) if g not in (given.get(bundle.APP_GROUPS) or [])]


def refresh_profile(ctx, session, sh, entry, own=None, app=None):
    """The quick refresh AltStore and SideStore do: an app signed with the
    certificate siboot still signs with only needs a new profile for its App
    ID (and one for each its extensions have), which misagent installs;
    nothing is signed or uploaded. With `own`, the user's certificate, that's
    the profile imported with it, a renewed one since maybe. `app`: the app
    as the iPhone has it, looked at first. When the app then expires;
    InstallError says why it needs signing again."""
    if entry.cert_serial != (own or sh.cert).serial or entry.signed_by != (own.id if own else ""):
        raise InstallError("it's signed with another certificate")
    why = replaced(entry, app or {})
    if why:
        raise InstallError(why)
    new = []        # (identifier, profile, what it says)
    if own is not None:
        new.append((own.pattern, own.der, bundle.profile_plist(own.der)))
    else:
        # Not the Watch app's: watchOS takes no new profile without the app.
        for identifier in [entry.bundle_id] + [i for d, i in entry.ids.items() if bundle.watch_app(d + "/") is None]:
            app_id = next((a for a in sh.app_ids if a.identifier == identifier), None)
            if app_id is None:
                raise InstallError("its App ID expired")
            try:
                profile = ctx.portal.profile(ctx.team.id, app_id, *ctx.platform)
            except portal_mod.PortalError as e:
                raise refused(e, str(e))
            p = bundle.profile_plist(profile)
            if not any(c == sh.cert.der for c in p.get("DeveloperCertificates") or []):
                raise InstallError("the new profile doesn't list its certificate")
            new.append((identifier, profile, p))
    try:
        kept = profiles_on(session)
    except Exception as e:
        log("refresh: the iPhone's profiles weren't read (%s)" % e)
        kept = []
    for identifier, _, p in new:
        problem = replacement_problem(current_profile(session, identifier, own and own.team, kept), p, identifier,
                                      ctx.udid, now())
        if problem:
            raise InstallError(problem)
    missing = lacks(app or {}, new[0][2])
    if missing:
        raise InstallError("the new profile lacks %s" % ", ".join(missing))
    try:
        for _, profile, _ in new:
            services.install_profile(session, profile)
    except services.ServiceError as e:
        raise InstallError(str(e))
    return own.expires if own is not None else min(_unix(p.get("ExpirationDate")) for _, _, p in new)


def superseded(profiles, team):
    """The UUIDs of the profiles of the free `team` that a newer one on the
    iPhone replaces whole: the same App ID, with every certificate and every
    entitlement of the old one. iOS keeps each until it runs out, and dozens
    make Settings › VPN & Device Management slow to open (BariStore's)."""
    by_app, out = {}, []
    for p in profiles:
        rights, uuid = p.get("Entitlements"), p.get("UUID")
        app = rights.get("application-identifier") if isinstance(rights, dict) else None
        if p.get("LocalProvision") is True and isinstance(app, str) and app.startswith(team + ".") and \
                isinstance(uuid, str):
            by_app.setdefault(app, []).append(p)
    for same in by_app.values():
        same.sort(key=lambda p: (_unix(p.get("ExpirationDate")), _unix(p.get("CreationDate"))))
        newest = same.pop()
        certs, rights = newest.get("DeveloperCertificates") or [], newest["Entitlements"]
        out += [p["UUID"] for p in same if p["UUID"] != newest["UUID"] and
                all(c in certs for c in p.get("DeveloperCertificates") or []) and
                all(k in rights and _grants(rights[k], v) for k, v in p["Entitlements"].items())]
    return out


def tidy_profiles(session, team):
    """Removes the profiles a newer one replaced (`superseded`), once that one
    is in place. What fails here is only logged."""
    if not team:
        return
    try:
        old = superseded(profiles_on(session), team)
        for uuid in old:
            services.remove_profile(session, uuid)
        if old:
            log("profiles: %d old one%s removed" % (len(old), "" if len(old) == 1 else "s"))
    except Exception as e:
        log("profiles: the old ones weren't removed: %s" % e)
