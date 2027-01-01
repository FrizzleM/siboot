"""Developer services (developerservices2.apple.com, protocol QH65B2): teams,
devices, development certificates, App IDs, app groups, profiles, and the
v1 bundleIds PATCH that turns a capability on (Increased Memory Limit and
the others Tools › Entitlements offers). What Settings › Developer portal
changes there is in the calls SideStore's own portal page makes (its library
SideSign)."""

import base64
import calendar
import datetime
import json
import os
import plistlib
import time
import uuid

from .. import crypto, der, http, state
from ..log import line as log
from . import anisette

MACHINE_NAME = "siboot"
CERTS_FULL = 7460           # submitDevelopmentCSR's code when the team has no room for a certificate
FREE_APP_IDS = 10           # App IDs a free team may hold at once (they expire 7 days after creation)

# An App ID's capabilities, by the keys Apple's `features` has them under
# (fastlane's spaceship, AppService).
APP_GROUPS = "APG3427HIY"
WATCH, TV = "watchos", "tvos"      # a request's platform (Portal.call)
FEATURES = {
    APP_GROUPS: "App Groups", "SKC3T5S89Y": "Associated Domains", "CPEQ28MX4E": "AutoFill Credential Provider",
    "AWEQ28MY3E": "Access Wi-Fi Information", "OM633U5T5G": "Apple Pay", "PKTJAN2017": "ClassKit",
    "dataProtection": "Data Protection", "gameCenter": "Game Center", "HK421J6T7P": "HealthKit", "homeKit": "HomeKit",
    "HSC639VEI8": "Hotspot", "iCloud": "iCloud", "inAppPurchase": "In-App Purchase", "IAD53UNK2F": "Inter-App Audio",
    "MP49FN762P": "Multipath", "NWEXT04537": "Network Extensions", "NFCTRMAY17": "NFC Tag Reading",
    "V66P55NK2I": "Personal VPN", "push": "Push Notifications", "SI015DKUHP": "Siri", "passbook": "Wallet",
    "WC421J6T7P": "Wireless Accessory Configuration",
}


class PortalError(Exception):
    def __init__(self, message, code=0):
        super().__init__(message)
        self.message, self.code = message, code

    def __str__(self):
        return self.message if self.code == 0 else "%s (Apple code %d)" % (self.message, self.code)


class Lost(PortalError):
    """A request that got no answer: no connection, or none in time. Apple
    refused nothing, and trying again is the fix."""

    def __str__(self):
        return self.words("")

    def words(self, doing):
        return ("siboot lost the connection to Apple%s. Nothing is wrong with %syour Apple ID: check the internet "
                "connection, then try again. On mobile data, Wi-Fi is more reliable. (%s)"
                % (doing, "the app or " if doing else "", self.message))


class DevCert:
    """A development certificate: DER, its key, the serial AltStore-family
    apps match ALTCertificateID against, and the machineId sent with the CSR
    (the password of ALTCertificate.p12)."""

    def __init__(self, der_bytes, key, serial, machine_id):
        self.der, self.key, self.serial, self.machine_id = der_bytes, key, serial, machine_id

    @classmethod
    def listed(cls, c, content, key):
        return cls(content, key, _s(c, "serialNumber") or _s(c, "serialNum"), _s(c, "machineId"))


def made_from(key, listed):
    """The certificate made from `key` among those Apple `listed`, or None: of
    several the one that lasts longest. One that has run out, or that Apple
    says is revoked, is passed over, as iOS refuses what it signs."""
    modulus, best, until = crypto.rsa_public_pkcs1(key), None, 0
    for c in listed:
        content = c.get("certContent")
        if not isinstance(content, bytes):
            continue
        try:
            info = der.cert_info(content)
            if not spki_matches(info.spki, modulus):
                continue
        except ValueError:
            continue
        cert, status = DevCert.listed(c, content, key), _s(c, "status").lower()
        # An unreadable date, or a status nobody has seen yet, is no reason to ask for another one.
        if 0 < info.not_after <= time.time() or "revoked" in status or "expired" in status:
            log("portal: certificate %s has siboot's key, but it has run out or is revoked: not signing with it" % cert.serial)
        elif best is None or info.not_after > until:
            best, until = cert, info.not_after
    return best


class Team:
    """`free`: a free Apple ID's team (the Xcode free provisioning
    membership): 10 App IDs a week, 7-day profiles, 3 apps on a device. Paid
    teams (the Apple Developer Program) have none of these limits."""

    def __init__(self, id, name, kind, free):
        self.id, self.name, self.kind, self.free = id, name, kind, free


def is_free(t):
    """Whether listTeams describes a free team, as AltSign reads it: a company
    is paid; an individual is free when its only membership is the free one
    (no memberships at all: treated as free, the stricter case)."""
    if _s(t, "type") in ("Company/Organization", "In-House"):
        return False
    names = [_s(m, "name").lower() for m in _list(t, "memberships")]
    return not names or (len(names) == 1 and "free" in names[0])


class AppId:
    """`expires`: unix seconds; 0 when Apple gives none (paid teams)."""

    def __init__(self, id, identifier, name, features, expires):
        self.id, self.identifier, self.name, self.features, self.expires = id, identifier, name, features, expires


def _s(d, k):
    v = d.get(k) if isinstance(d, dict) else None
    return v if isinstance(v, str) else ""


def _list(d, k):
    v = d.get(k) if isinstance(d, dict) else None
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _unix(v):
    if isinstance(v, str):          # listProvisioningProfiles' dates come either way (SideSign)
        try:
            v = datetime.datetime.fromisoformat(v)
        except ValueError:
            return 0
    if isinstance(v, datetime.datetime):
        return calendar.timegm(v.utctimetuple()) if v.tzinfo else calendar.timegm(v.timetuple())
    return 0


def capabilities(features):
    """The names of the capabilities an App ID's `features` have on."""
    on = lambda v: v is True or isinstance(v, str) and v.lower() not in ("", "false", "off")
    return [name for key, name in FEATURES.items() if on(features.get(key))]


def _device(d):
    """How the calls that change a device name it."""
    return {"deviceNumber": d["udid"], "deviceId": d["id"]} if d["id"] else {"deviceNumber": d["udid"]}


def to_app_id(d):
    features = d.get("features") if isinstance(d.get("features"), dict) else {}
    return AppId(_s(d, "appIdId"), _s(d, "identifier"), _s(d, "name"), dict(features), _unix(d.get("expirationDate")))


def clean_name(name):
    """Apple accepts letters, digits and spaces in App ID names."""
    cleaned = "".join(c if (c.isascii() and c.isalnum()) or c == " " else " " for c in name)
    trimmed = " ".join(cleaned.split())
    return trimmed[:60] if trimmed else "siboot App"


def spki_matches(spki, pkcs1_public):
    return pkcs1_public in spki


def _key_path(home, name="signing-key.der"):
    """Each Apple ID has its own key (accounts.py)."""
    return state.path(os.path.join(home, name))


def load_key(home=""):
    try:
        with open(_key_path(home), "rb") as f:
            return crypto.rsa_from_der(f.read())
    except (OSError, ValueError, TypeError):
        return None


def load_or_create_key(home=""):
    key = load_key(home)
    if key is not None:
        return key
    log("portal: generating a 2048-bit signing key")
    key = crypto.rsa_generate(2048)
    state.write_private(_key_path(home), crypto.rsa_to_der(key))
    return key


def build_csr(key):
    """PKCS#10 request, PEM, subject CN/O/C as Xcode's."""
    rdn = lambda o, v: der.set_of(der.seq(der.oid(o), v))
    subject = der.seq(rdn("2.5.4.6", der.printable("US")), rdn("2.5.4.10", der.utf8("siboot")),
                      rdn("2.5.4.3", der.utf8("siboot")))
    spki = der.seq(der.seq(der.oid("1.2.840.113549.1.1.1"), der.null()), der.bits(crypto.rsa_public_pkcs1(key)))
    info = der.seq(der.integer(0), subject, spki, der.ctx(0, b""))
    signature = crypto.rsa_sign_sha256(key, info)
    csr = der.seq(info, der.seq(der.oid("1.2.840.113549.1.1.11"), der.null()), der.bits(signature))
    b64 = base64.b64encode(csr).decode()
    lines = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
    return "-----BEGIN CERTIFICATE REQUEST-----\n%s\n-----END CERTIFICATE REQUEST-----\n" % lines


class CertSummary:
    """A development certificate as Options › Apple ID › Certificates lists
    it: serial, the machine name the tool that made it gave, expiry (unix
    seconds), whether siboot signs with it."""

    def __init__(self, serial, name, expires, current):
        self.serial, self.name, self.expires, self.current = serial, name, expires, current

    def json(self):
        return {"serial": self.serial, "name": self.name, "expires": self.expires, "current": self.current}


class CertList(list):
    """`certificate_list`'s certificates, and how many it left out because
    siboot can't revoke them (`apple_development`)."""

    apple_development = 0


def ios_certificate(c):
    """Whether a certificate from listAllDevelopmentCerts is an iOS one, which
    revokeDevelopmentCert takes. The list has the cross-platform "Apple
    Development" certificates Xcode makes too, whose type names no platform,
    and Apple refuses to revoke those by serial ("There is no 'ios' certificate
    with serial number …", code 7252), so they're left out as isideload does
    since aa13fec (2026-12-14). One that says nothing either way stays."""
    platform = c.get("certificatePlatform")
    if isinstance(platform, str):
        return platform.lower() == "ios"
    kind = c.get("certificateType")
    if isinstance(kind, dict):
        platform = kind.get("platform")
        return isinstance(platform, str) and platform.lower() == "ios"
    return True


class Portal:
    def __init__(self, gs, account):
        self.gs, self.account = gs, account
        self.home = account.home if account else ""

    def _headers(self):
        try:
            a = self.gs.portal_headers()
        except anisette.AnisetteError as e:
            raise (PortalError if e.reached else Lost)(str(e)) from e
        except Exception as e:
            raise PortalError(str(e)) from e
        h = self.gs.base_headers(False)
        h.update(dict(a.pairs()))
        h["X-Apple-GS-Token"] = self.account.xcode_token
        h["X-Apple-I-Identity-Id"] = self.account.adsid
        return h

    def call(self, endpoint, team=None, body=None, platform=""):
        """`platform`: what the request is about when it isn't an iPhone or
        iPad: "watchos" or "tvos". It's the iOS service all the same."""
        url = "https://developerservices2.apple.com/services/QH65B2/%s%s.action?clientId=XABBG36SBA" % (
            "" if endpoint == "listTeams" else "ios/", endpoint)
        body = dict(body or {})
        body.update({"clientId": "XABBG36SBA", "protocolVersion": "QH65B2",
                     "requestId": str(uuid.uuid4()).upper(), "userLocale": ["en_US"]})
        if team:
            body["teamId"] = team
        if platform:
            body["DTDK_Platform"] = platform
        if platform == TV:
            body["subPlatform"] = "tvOS"
        try:
            r = self.gs.http.post(url, headers=self._headers(), body=plistlib.dumps(body, fmt=plistlib.FMT_XML))
            text = r.read()
        except http.HttpError as e:
            raise Lost("developerservices2.apple.com: %s" % e) from e
        try:
            reply = plistlib.loads(text)
            if not isinstance(reply, dict):
                raise ValueError
        except Exception:
            raise PortalError("developer services answered HTTP %d: %s" % (r.status, text[:160].decode(
                "utf-8", "replace")))
        code = reply.get("resultCode", 0)
        if isinstance(code, int) and code != 0:
            message = _s(reply, "userString") or _s(reply, "resultString") or "refused"
            log("portal: %s -> %d %s" % (endpoint, code, message))
            raise PortalError(message, code)
        return reply

    def teams(self):
        r = self.call("listTeams")
        return [Team(_s(t, "teamId"), _s(t, "name"), _s(t, "type"), is_free(t)) for t in _list(r, "teams")]

    def devices(self, team):
        """The team's devices. `status` is Apple's: "c" for one in use, "r"
        ("d" in SideSign) for a disabled one."""
        return [{"id": _s(d, "deviceId"), "udid": _s(d, "deviceNumber"), "name": _s(d, "name"),
                 "kind": _s(d, "deviceClass"), "status": _s(d, "status"), "disabled": _s(d, "status") in ("r", "d")}
                for d in _list(self.call("listDevices", team), "devices")]

    def ensure_device(self, team, udid, name, platform=""):
        """Registers the device unless the team already has it (Apple lists
        every kind at once)."""
        norm = lambda u: u.replace("-", "").lower()
        if any(norm(d["udid"]) == norm(udid) for d in self.devices(team)):
            return
        self.call("addDevice", team, {"deviceNumber": udid, "name": name}, platform)

    def add_device(self, team, udid, name, tv=False):
        self.call("addDevice", team, {"deviceNumber": udid, "name": name}, TV if tv else "ios")

    def rename_device(self, team, device, name):
        body = dict(_device(device), name=name)
        if device["status"]:
            body["status"] = device["status"]
        self.call("updateDevice", team, body)

    def delete_device(self, team, device):
        """Takes a device off the team. Apple may keep it listed as disabled:
        its portal's Disable is this call too (fastlane)."""
        self.call("deleteDevice", team, _device(device))

    def certificates(self, team):
        return _list(self.call("listAllDevelopmentCerts", team), "certificates")

    def certificate_list(self, team, key=None):
        """The team's iOS development certificates (`ios_certificate`), newest
        expiry last; `current` on the one made from `key` (siboot's own when
        None)."""
        key = key if key is not None else load_key(self.home)
        modulus = crypto.rsa_public_pkcs1(key) if key is not None else None
        out = CertList()
        for c in self.certificates(team):
            if not ios_certificate(c):
                out.apple_development += 1
                continue
            content = c.get("certContent") if isinstance(c.get("certContent"), bytes) else b""
            try:
                info = der.cert_info(content)
            except ValueError:
                info = None
            expires = _unix(c.get("expirationDate")) or (info.not_after if info else 0)
            current = bool(info and modulus and spki_matches(info.spki, modulus))
            name = _s(c, "machineName") or _s(c, "name") or "Unnamed"
            out.append(CertSummary(_s(c, "serialNumber") or _s(c, "serialNum"), name, expires, current))
        out.sort(key=lambda c: c.expires)
        return out

    def certificate_with_key(self, team, key):
        """The certificate Apple lists for the team that was made from `key`
        (SideStore's, say), or None."""
        return next((c for c in self.certificate_list(team, key) if c.current), None)

    def own_certificate(self, team):
        """The certificate siboot signs with, while Apple still lists it;
        never makes one (Tools › Certificates › Export)."""
        key = load_key(self.home)
        if key is None:
            return None
        return made_from(key, self.certificates(team))

    def revoke(self, team, serial):
        self.call("revokeDevelopmentCert", team, {"serialNumber": serial})

    def certificate(self, team):
        """Our development certificate and its key, reused while Apple still
        lists it; a new one otherwise. When the team has no room (7460),
        nothing is revoked here: a certificate siboot cannot sign with is
        another tool's, or siboot's on another device with this Apple ID,
        and revoking it stops that one's apps; the caller asks (CERTS_FULL)."""
        key = load_or_create_key(self.home)
        listed = made_from(key, self.certificates(team))
        if listed is not None:
            return listed
        machine_id = str(uuid.uuid4()).upper()
        submitted = self.call("submitDevelopmentCSR", team, {"csrContent": build_csr(key),
                                                             "machineName": MACHINE_NAME, "machineId": machine_id})
        request = submitted.get("certRequest") if isinstance(submitted.get("certRequest"), dict) else {}
        request_id = _s(request, "certRequestId")
        listed = self.certificates(team)
        cert = next((DevCert.listed(c, c["certContent"], key) for c in listed
                     if request_id and _s(c, "certificateId") == request_id and isinstance(c.get("certContent"), bytes)),
                    None) or made_from(key, listed)
        if cert is not None:
            cert.machine_id = cert.machine_id or machine_id
            log("portal: new certificate %s" % cert.serial)
            return cert
        raise PortalError("Apple issued a certificate but does not list it yet; try again in a minute")

    def app_ids(self, team):
        return self.app_ids_and_room(team)[0]

    def app_ids_and_room(self, team):
        """The team's App IDs, and how many more Apple lets it register now
        (None: it didn't say)."""
        r = self.call("listAppIds", team)
        left = r.get("availableQuantity")
        return [to_app_id(d) for d in _list(r, "appIds")], max(left, 0) if type(left) is int else None

    def add_app_id(self, team, identifier, name):
        r = self.call("addAppId", team, {"identifier": identifier, "name": clean_name(name)})
        if not isinstance(r.get("appId"), dict):
            raise PortalError("addAppId answered without an App ID")
        return to_app_id(r["appId"])

    def update_features(self, team, app, features):
        body = dict(features)
        body["appIdId"] = app.id
        r = self.call("updateAppId", team, body)
        return to_app_id(r["appId"]) if isinstance(r.get("appId"), dict) else app

    def delete_app_id(self, team, app_id):
        self.call("deleteAppId", team, {"appIdId": app_id})

    def groups(self, team):
        """The team's app groups. `id` is the portal's, `identifier` the one apps use (group.…)."""
        return [{"id": _s(g, "applicationGroup"), "identifier": _s(g, "identifier"), "name": _s(g, "name")}
                for g in _list(self.call("listApplicationGroups", team), "applicationGroupList")]

    def add_group(self, team, identifier, name):
        """The new group's portal id, or None when Apple gave none."""
        r = self.call("addApplicationGroup", team, {"identifier": identifier, "name": clean_name(name)})
        return _s(r["applicationGroup"], "applicationGroup") if isinstance(r.get("applicationGroup"), dict) else None

    def rename_group(self, team, group, name):
        self.call("updateApplicationGroup", team, {"applicationGroup": group["id"], "identifier": group["identifier"],
                                                   "name": clean_name(name)})

    def delete_group(self, team, group_id):
        self.call("deleteApplicationGroup", team, {"applicationGroup": group_id})

    def set_groups(self, team, app, group_ids):
        """The app groups an App ID may use: these, in place of the ones it
        had (fastlane's docs: assigning "overwrites any previous")."""
        if group_ids and app.features.get(APP_GROUPS) is not True:
            self.update_features(team, app, {APP_GROUPS: True})
        self.call("assignApplicationGroupToAppId", team, {"appIdId": app.id, "applicationGroups": list(group_ids)})

    def group_ids(self, team, groups):
        """The portal's id of each of these app groups, created when missing:
        {group: id}, in their order, without those the team refuses."""
        have = {g["identifier"]: g["id"] for g in self.groups(team)}
        out = {}
        for group in groups:
            if not have.get(group):
                try:
                    have[group] = self.add_group(team, group, "siboot %s" % group)
                except Lost:
                    raise
                except PortalError as e:
                    log("portal: cannot create group %s: %s" % (group, e))
            if have.get(group):
                out[group] = have[group]
        return out

    def assign_groups(self, team, app, group_ids):
        """Gives the App ID these app groups (`set_groups`). False when the
        team refuses."""
        try:
            self.set_groups(team, app, group_ids)
            return True
        except Lost:
            raise
        except PortalError as e:
            log("portal: no app groups for %s: %s" % (app.identifier, e))
            return False

    def profile(self, team, app, platform=""):
        """The App ID's profile, which Apple keeps for the team as Xcode has
        it: made or renewed as it's asked for."""
        return self._profile("downloadTeamProvisioningProfile", team, {"appIdId": app.id}, platform)

    def _profile(self, endpoint, team, body, platform=""):
        r = self.call(endpoint, team, body, platform)
        p = r.get("provisioningProfile") if isinstance(r.get("provisioningProfile"), dict) else {}
        if not isinstance(p.get("encodedProfile"), bytes):
            raise PortalError("Apple sent no provisioning profile")
        return bytes(p["encodedProfile"])

    def profiles(self, team):
        """The team's provisioning profiles, those Apple keeps for Xcode
        (`managed`) and those made by hand."""
        out = []
        for p in _list(self.call("listProvisioningProfiles", team, {"includeTeamProfiles": True}),
                       "provisioningProfiles"):
            app = p.get("appId")
            out.append({"id": _s(p, "provisioningProfileId"), "name": _s(p, "name"), "uuid": _s(p, "UUID"),
                        "identifier": _s(app, "identifier"), "kind": _s(p, "type"),
                        "managed": p.get("isTeamProfile") is True, "expires": _unix(p.get("dateExpire"))})
        return out

    def profile_by_id(self, team, profile_id):
        return self._profile("downloadProvisioningProfile", team, {"provisioningProfileId": profile_id})

    def delete_profile(self, team, profile_id):
        self.call("deleteProvisioningProfile", team, {"provisioningProfileId": profile_id})

    def add_capability(self, team, app, capability):
        """Turns `capability` (Apple's id: INCREASED_MEMORY_LIMIT, …) on for an
        App ID, through the JSON:API route Xcode uses (as GetMoreRam and
        SideInstaller do; free teams too). Profiles issued after it carry it;
        the app has to be signed and installed again to take it."""
        body = {"data": {
            "type": "bundleIds", "id": app.id,
            "attributes": {"hasExclusiveManagedCapabilities": False, "teamId": team, "bundleType": "bundle",
                           "identifier": app.identifier, "seedId": team, "name": app.name},
            "relationships": {"bundleIdCapabilities": {"data": [{
                "type": "bundleIdCapabilities",
                "attributes": {"settings": [], "enabled": True},
                "relationships": {"capability": {"data": {"id": capability, "type": "capabilities"}}},
            }]}},
        }}
        h = self._headers()
        h["Content-Type"] = "application/vnd.api+json"
        h["Accept"] = "application/vnd.api+json"
        try:
            r = self.gs.http.patch("https://developerservices2.apple.com/services/v1/bundleIds/" + app.id, headers=h,
                                   body=json.dumps(body, separators=(",", ":")))
            text = r.read()
        except http.HttpError as e:
            raise Lost("developerservices2.apple.com: %s" % e) from e
        if r.ok:
            return
        # Apple's own words, from the JSON:API errors when it sends some.
        detail = text[:200].decode("utf-8", "replace")
        try:
            detail = json.loads(text)["errors"][0]["detail"]
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        raise PortalError("Apple refused %s (HTTP %d): %s" % (capability, r.status, detail))


def signs_with(key, home=""):
    """Whether siboot signs with `key` already."""
    own = load_key(home)
    return own is not None and crypto.rsa_public_pkcs1(own) == crypto.rsa_public_pkcs1(key)


def use_key(key, home=""):
    """Signs with `key` from now on: the key of a certificate Apple lists for
    the team (Tools › Certificates › Use SideStore's certificate), so siboot
    stops making a certificate of its own. The key it had is kept beside it."""
    path = _key_path(home)
    try:
        with open(path, "rb") as f:
            state.write_private(_key_path(home, "signing-key.previous.der"), f.read())
    except OSError:
        pass
    state.write_private(path, crypto.rsa_to_der(key))
