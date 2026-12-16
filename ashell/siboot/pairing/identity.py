"""Our long-term host identity and the RemotePairing record: an XML plist with
`public_key`, `private_key` (the 32-byte Ed25519 seed), `identifier` and
`alt_irk`, the layout jkcoxson/idevice reads (StikDebug, SideStore... import
it); `peer_*` keys about the paired device are added, readers skip them."""

import base64
import os
import plistlib
import uuid

from .. import crypto
from .siphash import siphash24

MODEL = "Mac17,7"
WIRE_VERSION = 26
SERVICE_TYPE = "_remotepairing-pairable-host._tcp"
# Every RemotePairing key a pairing file may hold (alt_irk is optional).
REMOTE_KEYS = ("public_key", "private_key", "identifier", "alt_irk")


class HostIdentity:
    def __init__(self, seed, identifier, alt_irk):
        self.seed = seed
        self.identifier = identifier
        self.alt_irk = alt_irk
        self._public = None

    @classmethod
    def generate(cls):
        return cls(os.urandom(32), str(uuid.uuid4()).upper(), os.urandom(16))

    def public_key(self):
        if self._public is None:
            self._public = crypto.ed25519_public(self.seed)
        return self._public

    def sign(self, message):
        return crypto.ed25519_sign(self.seed, message)

    def auth_tag(self):
        """SipHash-2-4(altIRK, identifier): the first six bytes of the
        little-endian result, in reverse order."""
        tag = siphash24(self.alt_irk, self.identifier.encode()).to_bytes(8, "little")
        return bytes(tag[5 - i] for i in range(6))

    def txt(self, name):
        """The TXT keys idevice's pairable host publishes."""
        return [("name", name), ("identifier", self.identifier),
                ("authTag", base64.b64encode(self.auth_tag()).decode()),
                ("model", MODEL), ("flags", "1"), ("ver", str(WIRE_VERSION)), ("minVer", "17")]

    def base_dict(self):
        return {"public_key": self.public_key(), "private_key": self.seed,
                "identifier": self.identifier, "alt_irk": self.alt_irk}

    @classmethod
    def from_dict(cls, d):
        try:
            seed, identifier = bytes(d["private_key"]), d["identifier"]
        except (KeyError, TypeError):
            return None
        if len(seed) != 32:
            return None
        irk = bytes(d.get("alt_irk") or os.urandom(16))
        identity = cls(seed, identifier, irk)
        if d.get("public_key") is not None and bytes(d["public_key"]) != identity.public_key():
            return None
        return identity


class Peer:
    def __init__(self, udid="", identifier="", name="", model="", alt_irk=b"", public_key=b""):
        self.udid, self.identifier, self.name, self.model = udid, identifier, name, model
        self.alt_irk, self.public_key = alt_irk, public_key


class PairingRecord:
    """Our host identity and the device it paired with (pairing.plist), or a
    pairing file made on a computer and imported (imported.py): its
    RemotePairing keys as `host` (None without them), its lockdown record as
    `lockdown` (a dictionary; None without one), `imported` the file's name
    and `raw` its bytes."""

    def __init__(self, host, peer, lockdown=None, imported=None, raw=None):
        self.host, self.peer = host, peer
        self.lockdown, self.imported, self.raw = lockdown, imported, raw

    @classmethod
    def from_bytes(cls, data):
        try:
            d = plistlib.loads(data)
        except Exception:
            return None
        host = HostIdentity.from_dict(d) if isinstance(d, dict) else None
        if host is None:
            return None
        text = lambda k: d.get(k) if isinstance(d.get(k), str) else ""
        raw = lambda k: bytes(d.get(k)) if isinstance(d.get(k), bytes) else b""
        return cls(host, Peer(text("peer_udid"), text("peer_identifier"), text("peer_name"), text("peer_model"),
                              raw("peer_alt_irk"), raw("peer_public_key")))

    def to_xml(self):
        return record_xml(self.host, self.peer)

    def remote_only_xml(self):
        return remote_only_xml(self.host)

    def handed_over(self, udid=""):
        """The pairing file apps are given and Export saves. siboot's own
        pairing: the RemotePairing keys alone. An imported file: as it came,
        each app reading the record it knows (SideInstaller's
        CompositePairingFile), with the device's UDID put in when its
        lockdown record has none, which minimuxer needs (pymobiledevice3 and
        idevicepair leave it out; SideInstaller's placementPairingFile)."""
        if self.raw is None:
            return self.remote_only_xml()
        udid = udid or self.peer.udid
        if self.lockdown is None or self.lockdown.get("UDID") or not udid:
            return self.raw
        d = plistlib.loads(self.raw)
        d["UDID"] = udid
        return plistlib.dumps(d, fmt=plistlib.FMT_XML)

    def split(self, udid=""):
        """(lockdown, remote): each record alone as an XML plist, or None
        without it. SideStore nightlies keep one file per protocol and reject
        a file holding both (SideInstaller's SideStorePairingHandoff)."""
        if self.raw is None:
            return None, self.remote_only_xml()
        d = plistlib.loads(self.raw)
        remote = {k: d[k] for k in REMOTE_KEYS if k in d} if self.host is not None else None
        lockdown = None
        if self.lockdown is not None:
            lockdown = dict(self.lockdown)
            udid = udid or self.peer.udid
            if udid and not lockdown.get("UDID"):
                lockdown["UDID"] = udid
        xml = lambda v: plistlib.dumps(v, fmt=plistlib.FMT_XML) if v is not None else None
        return xml(lockdown), xml(remote)


def record_xml(identity, peer):
    d = identity.base_dict()
    d.update({"peer_udid": peer.udid, "peer_identifier": peer.identifier, "peer_name": peer.name,
              "peer_model": peer.model, "peer_alt_irk": peer.alt_irk, "peer_public_key": peer.public_key})
    return plistlib.dumps(d, fmt=plistlib.FMT_XML)


def remote_only_xml(identity):
    """Only the RemotePairing keys: what apps import (SideStore rejects a file
    that looks like it holds a second, lockdown record)."""
    return plistlib.dumps(identity.base_dict(), fmt=plistlib.FMT_XML)
