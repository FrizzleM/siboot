"""RemotePairing client: pair-verify with our saved record, then ask the
device for a TCP tunnel listener. Message shapes and key derivation follow
jkcoxson/idevice (wire version 19, one sequence counter for plain and
encrypted messages, the X25519 secret as TLS-PSK).

An Apple TV is paired from here too (`Control.pair`): it shows a code, and
this side is the controller of pair-setup, the opposite of pairing/host.py.
After BariStore (MIT)."""

import base64
import json
import socket
from time import sleep

from .. import crypto, srp
from ..log import line as log
from ..pairing import opack, tlv8
from ..pairing.identity import MODEL, HostIdentity, PairingRecord, Peer

# In a VerifyError when nothing answered at all (session.py tells it apart).
NO_ANSWER = "is the loopback on?"

WIRE_VERSION = 19
DIAL = 8                # seconds a device has to take the connection
# Pair-setup's answer to a code that isn't the one shown, and to a pairing that comes too soon after one that came to
# nothing (5: too many tries, 6: unavailable, 7: busy).
WRONG_CODE, TOO_SOON = b"\x02", b"\x03"
LONGEST_PAUSE = 30      # seconds of pauses a device may ask for before it takes a pairing


class NotPaired(Exception):
    """The device no longer knows this host: pair again."""

    def __str__(self):
        return "this device no longer accepts siboot's pairing; pair again"


class VerifyError(Exception):
    pass


class Refused(VerifyError):
    """Nothing listens on the RemotePairing service's port any more."""


class WrongPin(VerifyError):
    """The code that was typed isn't the one the device shows."""


class TooSoon(VerifyError):
    """The device takes no pairing for `wait` seconds."""

    def __init__(self, wait):
        super().__init__("the device takes no pairing for %d s" % wait)
        self.wait = wait


class Stranger(VerifyError):
    """What answered didn't prove to be the paired device: it's told nothing
    more."""

    def __str__(self):
        return "another device answered"


def frame(envelope):
    body = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode()
    return b"RPPairing" + len(body).to_bytes(2, "big") + body


def handshake():
    """The handshake a host opens with."""
    return {"request": {"_0": {"handshake": {"_0": {
        "hostOptions": {"attemptPairVerify": True}, "wireProtocolVersion": WIRE_VERSION}}}}}


def answers_handshake(reply):
    """Whether `reply` is the device's answer to the handshake (not a host's
    request: our own, come back)."""
    return isinstance(_at(reply, "message", "plain", "_0", "response"), dict)


def read_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise VerifyError("the device closed the connection")
        buf += chunk
    return bytes(buf)


def _at(value, *path):
    for p in path:
        if not isinstance(value, dict):
            return None
        value = value.get(p)
    return value


class Control:
    def __init__(self, sock):
        self.sock = sock
        self.sequence = 0
        self.encrypted_sequence = 0
        self.client = self.server = None
        self.psk = b""
        self.peer_info = None
        self.proven = False         # whether the device signed with the key it paired with (`_proven`)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _send_raw(self, message):
        envelope = {"message": message, "originatedBy": "host", "sequenceNumber": self.sequence}
        self.sequence += 1
        try:
            self.sock.sendall(frame(envelope))
        except OSError as e:
            raise VerifyError(str(e)) from e

    def _send_plain(self, value):
        self._send_raw({"plain": {"_0": value}})

    def _recv(self):
        try:
            head = read_exact(self.sock, 11)
            if head[:9] != b"RPPairing":
                raise VerifyError("the device did not answer with RPPairing framing")
            return json.loads(read_exact(self.sock, int.from_bytes(head[9:], "big")))
        except (OSError, ValueError) as e:
            raise VerifyError(str(e)) from e

    def _pairing_data(self, data, new_session, kind="verifyManualPairing", **more):
        self._send_plain({"event": {"_0": {"pairingData": {"_0": dict({
            "data": base64.b64encode(data).decode(), "kind": kind, "startNewSession": new_session}, **more)}}}})

    def _recv_pairing_data(self):
        reply = self._recv()
        while _at(reply, "message", "plain", "_0", "event", "_0", "awaitingUserConsent") is not None:
            reply = self._recv()        # whoever is at the device is asked first
        data = _at(reply, "message", "plain", "_0", "event", "_0", "pairingData", "_0", "data")
        if not isinstance(data, str):
            raise VerifyError("no pairing data in %s" % json.dumps(reply)[:300])
        try:
            return tlv8.decode(base64.b64decode(data))
        except Exception as e:
            raise VerifyError(str(e)) from e

    @classmethod
    def open(cls, host, port, record, identified=False):
        """Raises NotPaired, Refused (nothing listens there) or VerifyError;
        with `identified`, Stranger for a device that doesn't prove it's the
        one of `record`."""
        c = cls.dial(host, port)
        try:
            c._verify(record, identified)
        except BaseException:
            c.close()
            raise
        return c

    @classmethod
    def dial(cls, host, port):
        """A connection greeted: `peer_info` is what the device says it is."""
        try:
            sock = socket.create_connection((host, port), timeout=DIAL)
        except socket.timeout:
            raise VerifyError("%s:%d did not answer (%s)" % (host, port, NO_ANSWER))
        except ConnectionRefusedError:
            raise Refused("%s:%d refused" % (host, port))
        except OSError as e:
            raise VerifyError("%s:%d: %s (%s)" % (host, port, e.strerror or e, NO_ANSWER))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(30)
        c = cls(sock)
        try:
            c._send_plain(handshake())
            reply = c._recv()
            c.peer_info = _at(reply, "message", "plain", "_0", "response", "_1", "handshake", "_0", "peerDeviceInfo")
        except BaseException:
            c.close()
            raise
        return c

    @classmethod
    def pair(cls, host, port, name, pin):
        """Pairs with a device that shows a code: an Apple TV on its Remote App
        and Devices page. `pin(its name)`: the code read there, None to stop.
        The PairingRecord, with an identity made for that device alone;
        WrongPin for another code. After each pairing that came to nothing a
        device wants a longer pause, 1 s, 2, 4 and so on: it's waited for."""
        left = LONGEST_PAUSE
        while True:
            try:
                return cls._pair_once(host, port, name, pin)
            except TooSoon as e:
                if e.wait > left:
                    raise
                log("device: it wants a pause of %d s before a pairing" % e.wait)
                left -= e.wait
                sleep(e.wait)

    @classmethod
    def _pair_once(cls, host, port, name, pin):
        """The hello said that pair-verify comes first, and the device waits
        for it: only once it has refused the new identity does it take
        pair-setup, on the same connection."""
        c = cls.dial(host, port)
        identity = HostIdentity.generate()
        try:
            try:
                c._verify(PairingRecord(identity, Peer()))
            except NotPaired:
                pass
            return c._setup(identity, name, pin)
        finally:
            c.close()

    def _setup(self, identity, name, pin):
        """Pair-setup M1 to M6."""
        about = self.peer_info if isinstance(self.peer_info, dict) else {}
        said = lambda k, *places: next((d[k] for d in places if isinstance(d.get(k), str) and d[k]), "")
        send = lambda new, *entries: self._pairing_data(tlv8.encode(entries), new, "setupManualPairing",
                                                        sendingHost=name)
        send(True, (tlv8.METHOD, b"\x00"), (tlv8.STATE, b"\x01"))
        m2 = self._recv_pairing_data()
        if m2.get(tlv8.ERROR) == TOO_SOON:
            raise TooSoon(max(1, int.from_bytes(m2.get(tlv8.RETRY_DELAY, b""), "little")))
        if tlv8.ERROR in m2:
            raise VerifyError("the device didn't start pairing: error %s" % m2[tlv8.ERROR].hex())
        if tlv8.SALT not in m2 or tlv8.PUBLIC_KEY not in m2:
            raise VerifyError("the device didn't start pairing")
        code = pin(said("name", about))
        if code is None:
            raise VerifyError("cancelled")
        client, salt = srp.Client(srp.PAIR_SETUP), m2[tlv8.SALT]
        try:
            session = client.process(b"Pair-Setup", salt, m2[tlv8.PUBLIC_KEY],
                                     srp.x_with_user(srp.PAIR_SETUP, salt, b"Pair-Setup", code.encode()))
        except ValueError as e:
            raise VerifyError(str(e)) from e
        send(False, (tlv8.STATE, b"\x03"), (tlv8.PUBLIC_KEY, client.public()), (tlv8.PROOF, session.client_proof))
        m4 = self._recv_pairing_data()
        if tlv8.ERROR in m4:
            if m4[tlv8.ERROR] == WRONG_CODE:
                raise WrongPin("wrong code")
            raise VerifyError("the device refused the code: error %s" % m4[tlv8.ERROR].hex())
        if not srp.same(m4.get(tlv8.PROOF, b""), session.server_proof):
            raise VerifyError("the device's proof is wrong")
        key = crypto.hkdf_sha512(session.key, b"Pair-Setup-Encrypt-Salt", b"Pair-Setup-Encrypt-Info")
        signed = crypto.hkdf_sha512(session.key, b"Pair-Setup-Controller-Sign-Salt",
                                    b"Pair-Setup-Controller-Sign-Info")
        own, public = identity.identifier.encode(), identity.public_key()
        info = opack.encode({
            "altIRK": identity.alt_irk, "btAddr": "11:22:33:44:55:66",
            "mac": bytes((0x11, 0x22, 0x33, 0x44, 0x55, 0x66)), "remotepairing_serial_number": "AAAAAAAAAAAA",
            "accountID": identity.identifier, "model": MODEL, "name": name})
        inner = tlv8.encode([(tlv8.IDENTIFIER, own), (tlv8.PUBLIC_KEY, public),
                             (tlv8.SIGNATURE, identity.sign(signed + own + public)), (tlv8.INFO, info)])
        send(False, (tlv8.ENCRYPTED_DATA, crypto.chacha_seal(key, b"\0\0\0\0PS-Msg05", inner)), (tlv8.STATE, b"\x05"))
        m6 = self._recv_pairing_data()
        try:
            device = tlv8.decode(crypto.chacha_open(key, b"\0\0\0\0PS-Msg06", m6[tlv8.ENCRYPTED_DATA]))
            known_by = device[tlv8.PUBLIC_KEY]
        except (KeyError, ValueError) as e:
            raise VerifyError("the device didn't finish pairing") from e
        try:
            info = opack.decode(device[tlv8.INFO]) if tlv8.INFO in device else {}
        except ValueError as e:         # paired all the same: only what it says of itself is missing
            log("device: what it says of itself can't be read: %s" % e)
            info = {}
        info = info if isinstance(info, dict) else {}
        irk = info.get("altIRK")
        return PairingRecord(identity, Peer(
            said("udid", about) or said("remotepairing_udid", info),
            said("identifier", about) or said("accountID", info), said("name", about, info),
            said("model", about, info), irk if isinstance(irk, bytes) else b"", known_by))

    def _refused(self):
        """The device doesn't know this host. It's told that pair-verify ended
        so: it waits for that before it takes a new pairing."""
        try:
            self._send_plain({"event": {"_0": {"pairVerifyFailed": {}}}})
        except VerifyError:
            pass
        raise NotPaired()

    @staticmethod
    def _proven(m2, key, record, public, device):
        """Whether M2 is signed by the device of `record`. This iPhone's own
        answers come through the loopback and need no proof; whatever answers
        on the Wi-Fi does."""
        try:
            inner = tlv8.decode(crypto.chacha_open(key, b"\0\0\0\0PV-Msg02", m2[tlv8.ENCRYPTED_DATA]))
            return crypto.ed25519_valid(record.peer.public_key, inner[tlv8.SIGNATURE],
                                        device + inner[tlv8.IDENTIFIER] + public)
        except (KeyError, ValueError):
            return False

    def _verify(self, record, identified=False):
        private, public = crypto.x25519_pair()
        self._pairing_data(tlv8.encode([(tlv8.STATE, b"\x01"), (tlv8.PUBLIC_KEY, public)]), True)
        m2 = self._recv_pairing_data()
        if tlv8.ERROR in m2:
            self._refused()
        device = m2.get(tlv8.PUBLIC_KEY)
        if not device or len(device) != 32:
            raise VerifyError("pair-verify M2 without a 32-byte key")
        self.psk = crypto.x25519_shared(private, device)
        key = crypto.hkdf_sha512(self.psk, b"Pair-Verify-Encrypt-Salt", b"Pair-Verify-Encrypt-Info")
        self.proven = self._proven(m2, key, record, public, device)
        if identified and not self.proven:
            raise Stranger()
        identifier = record.host.identifier.encode()
        signature = record.host.sign(public + identifier + device)
        inner = tlv8.encode([(tlv8.IDENTIFIER, identifier), (tlv8.SIGNATURE, signature)])
        sealed = crypto.chacha_seal(key, b"\0\0\0\0PV-Msg03", inner)
        self._pairing_data(tlv8.encode([(tlv8.STATE, b"\x03"), (tlv8.ENCRYPTED_DATA, sealed)]), False)
        m4 = self._recv_pairing_data()
        if tlv8.ERROR in m4:
            self._refused()
        # HKDF without a salt: a zero-filled one of the hash's length.
        self.client = crypto.hkdf_sha512(self.psk, b"\0" * 64, b"ClientEncrypt-main")
        self.server = crypto.hkdf_sha512(self.psk, b"\0" * 64, b"ServerEncrypt-main")

    def _encrypted(self, request):
        if self.client is None:
            raise VerifyError("not verified")
        nonce = self.encrypted_sequence.to_bytes(8, "little") + b"\0" * 4
        sealed = crypto.chacha_seal(self.client, nonce, json.dumps(request, separators=(",", ":"),
                                                                   sort_keys=True).encode())
        self._send_raw({"streamEncrypted": {"_0": base64.b64encode(sealed).decode()}})
        reply = self._recv()
        data = _at(reply, "message", "streamEncrypted", "_0")
        if not isinstance(data, str):
            raise VerifyError("no encrypted reply: %s" % json.dumps(reply)[:300])
        try:
            opened = crypto.chacha_open(self.server, nonce, base64.b64decode(data))
        except ValueError:
            raise VerifyError("cannot decrypt the device's reply")
        self.encrypted_sequence += 1
        value = json.loads(opened)
        answer = _at(value, "response", "_1")
        if answer is None:
            raise VerifyError("the device refused the request: %s" % json.dumps(value)[:300])
        return answer

    def create_tcp_listener(self):
        reply = self._encrypted({"request": {"_0": {"createListener": {
            "key": base64.b64encode(self.psk).decode(), "transportProtocolType": "tcp"}}}})
        port = _at(reply, "createListener", "port")
        try:
            port = int(port)
            if 0 < port < 65536:
                return port
        except (TypeError, ValueError):
            pass
        raise VerifyError("no tunnel port in %s" % json.dumps(reply)[:300])
