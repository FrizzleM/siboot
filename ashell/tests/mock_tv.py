"""An Apple TV on this computer's own address: it says who is there as
mDNSResponder does, shows a code and pairs, proves who it is and opens the
tunnel, as the device's RemotePairing service does. What's behind the tunnel is
the tests' (test_appletv.py). After BariStore's mock_other_device.py (MIT)."""

import base64
import json
import socket
import struct
import threading

import helpers  # noqa: F401
from siboot import crypto
from siboot.device import rppairing, session, tls_psk
from siboot.pairing import host, identity, mdns, tlv8

# Its network: this device's Wi-Fi address is made up, as a Mac has none but 127.0.0.1 here.
NETWORK = {"addr": "127.0.0.9", "mask": "255.255.255.0", "broadcast": None}
MANUAL = "_remotepairing-manual-pairing._tcp.local"


def stop(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    sock.close()


class Names:
    """mDNSResponder, for every one of `tvs` that's on."""

    def __init__(self):
        self.tvs, self.asked = [], 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                packet, who = self.sock.recvfrom(9000)
            except OSError:
                return
            for owner, _, _ in mdns.parse(packet)[1] if packet else []:
                self.asked += 1
                for tv in list(self.tvs):
                    for service in (session.SERVICE, *([MANUAL] if tv.code else [])):
                        if owner == service or owner == "%s.%s" % (tv.identity.identifier.lower(), service):
                            self.sock.sendto(mdns.Announcement(
                                service, tv.identity.identifier, "x.local", ["127.0.0.1"], tv.port,
                                [("name", tv.name)]).packet(120), who)

    def close(self):
        stop(self.sock)


class TV:
    def __init__(self, names, name="Living Room", udid="00008110-TV", tvos="26.1", code="123456"):
        self.names, self.name, self.udid, self.code = names, name, udid, code
        self.properties = {"UniqueDeviceID": udid, "ProductType": "AppleTV14,1", "OSVersion": tvos}
        self.identity = identity.HostIdentity.generate()
        self.known = []             # the public keys of the hosts it paired with
        self.asked = 0              # connections to its pairing service
        self.shown = []             # the codes it has shown
        self.identified = True      # False: it answers as it should, but proves nothing
        self.told = 0               # hosts that said who they are
        self.refuses = b""          # the error it answers a new pairing with, instead of a code
        self.pauses = []            # the seconds it wants to wait first, one for each pairing
        self.sockets = []
        self.start()

    def start(self):
        """On, at another port than before."""
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._pairing, args=(self.server,), daemon=True).start()
        self.names.tvs.append(self)
        return self

    def stop(self):
        """Off, or gone from the network."""
        if self in self.names.tvs:
            self.names.tvs.remove(self)
        for s in [self.server] + self.sockets:
            stop(s)
        self.sockets = []

    def _pairing(self, server):
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            self.asked += 1
            self.sockets.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            self._talk(conn)
        except (OSError, rppairing.VerifyError, host.PairError, EOFError):
            pass                    # the other side left, or typed another code
        finally:
            conn.close()

    # The frames are PairableHost's; what is said is the device's.
    def _talk(self, conn):
        at = host.PairableHost(conn, self.identity, self.name)
        at.recv()
        at.send({"response": {"_1": {"handshake": {"_0": {"peerDeviceInfo": {
            "name": self.name, "udid": self.udid, "identifier": self.identity.identifier,
            "model": self.properties["ProductType"]}}}}}})
        asked = at.recv()["event"]["_0"]["pairingData"]["_0"]
        if asked["kind"] != "verifyManualPairing":
            return              # it was told that pair-verify comes first
        m1 = tlv8.decode(base64.b64decode(asked["data"]))
        private, public = crypto.x25519_pair()
        secret = crypto.x25519_shared(private, m1[tlv8.PUBLIC_KEY])
        key = crypto.hkdf_sha512(secret, b"Pair-Verify-Encrypt-Salt", b"Pair-Verify-Encrypt-Info")
        own = self.identity.identifier.encode()
        signer = self.identity if self.identified else identity.HostIdentity.generate()
        inner = tlv8.encode([(tlv8.IDENTIFIER, own),
                             (tlv8.SIGNATURE, signer.sign(public + own + m1[tlv8.PUBLIC_KEY]))])

        def tlv(*entries):
            at.send({"event": {"_0": {"pairingData": {"_0": {
                "data": base64.b64encode(tlv8.encode(entries)).decode(), "kind": "verifyManualPairing"}}}}})
        tlv((tlv8.STATE, b"\x02"), (tlv8.PUBLIC_KEY, public),
            (tlv8.ENCRYPTED_DATA, crypto.chacha_seal(key, b"\0\0\0\0PV-Msg02", inner)))
        m3 = tlv8.decode(base64.b64decode(at.recv()["event"]["_0"]["pairingData"]["_0"]["data"]))
        said = tlv8.decode(crypto.chacha_open(key, b"\0\0\0\0PV-Msg03", m3[tlv8.ENCRYPTED_DATA]))
        self.told += 1
        if not any(crypto.ed25519_valid(k, said[tlv8.SIGNATURE], m1[tlv8.PUBLIC_KEY] + said[tlv8.IDENTIFIER] + public)
                   for k in self.known):
            tlv((tlv8.STATE, b"\x04"), (tlv8.ERROR, b"\x02"))
            return self._pair(at)
        tlv((tlv8.STATE, b"\x04"))
        rppairing.read_exact(conn, int.from_bytes(rppairing.read_exact(conn, 11)[9:], "big"))      # createListener
        tunnel = socket.create_server(("127.0.0.1", 0))
        answer = {"response": {"_1": {"createListener": {"port": tunnel.getsockname()[1]}}}}
        server = crypto.hkdf_sha512(secret, b"\0" * 64, b"ServerEncrypt-main")
        body = json.dumps({"message": {"streamEncrypted": {"_0": base64.b64encode(crypto.chacha_seal(
            server, bytes(12), json.dumps(answer).encode())).decode()}}, "originatedBy": "device",
            "sequenceNumber": 3}).encode()
        conn.sendall(b"RPPairing" + struct.pack(">H", len(body)) + body)
        raw, _ = tunnel.accept()
        tunnel.close()
        self.sockets.append(raw)
        head = rppairing.read_exact(raw, 10)
        rppairing.read_exact(raw, int.from_bytes(head[8:], "big"))
        # The RSD port says which device this is, for what stands in for RSD.
        reply = json.dumps({"clientParameters": {"address": "fd00::2", "mtu": 1280}, "serverAddress": "fd00::1",
                            "serverRSDPort": self.port}).encode()
        raw.sendall(b"CDTunnel" + struct.pack(">H", len(reply)) + reply)
        while raw.recv(4096):
            pass

    def _pair(self, at):
        """A host it does not know, once that host has said so too: the code,
        on the same connection."""
        if "pairVerifyFailed" not in at.recv()["event"]["_0"]:
            return
        asked = at.recv()["event"]["_0"]["pairingData"]["_0"]
        if self.pauses:
            return at.send_tlv([(tlv8.STATE, b"\x02"), (tlv8.ERROR, rppairing.TOO_SOON),
                                (tlv8.RETRY_DELAY, self.pauses.pop(0).to_bytes(2, "little"))])
        if self.refuses:
            return at.send_tlv([(tlv8.STATE, b"\x02"), (tlv8.ERROR, self.refuses)])
        if asked["kind"] == "setupManualPairing" and asked["startNewSession"] and self.code:
            self.shown.append(self.code)
            self.known.append(at.pair_setup(self.code).public_key)


class Plain:
    """TLS-PSK is test_device.py's: here its records go as they are."""

    def __init__(self, sock):
        self.sock = sock

    def read(self):
        try:
            data = self.sock.recv(65536)
        except OSError as e:
            raise tls_psk.TlsError(str(e)) from e
        if not data:
            raise tls_psk.TlsError("the connection closed")
        return data

    def write(self, data):
        try:
            self.sock.sendall(data)
        except OSError as e:
            raise tls_psk.TlsError(str(e)) from e
