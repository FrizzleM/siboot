"""A stand-in for the device's side of pairing (Settings › Pair with
siboot): connects to the host's port, does the handshake and pair-setup
M1-M6 with a given code, and checks what the host sends back (its M6
signature included). The SRP client is checked against the rootshell build's src/srp.rs
(tests/test_pairing.py)."""

import base64
import json
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from siboot import crypto, srp  # noqa: E402
from siboot.pairing import opack, tlv8  # noqa: E402


def ed25519_verify(public, signature, message):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
        return True
    except Exception:
        return False


class Device:
    def __init__(self, host, port, timeout=20):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.seq = 0

    def send(self, value):
        body = json.dumps({"message": {"plain": {"_0": value}}, "originatedBy": "host", "sequenceNumber": self.seq},
                          separators=(",", ":")).encode()
        self.seq += 1
        self.sock.sendall(b"RPPairing" + len(body).to_bytes(2, "big") + body)

    def recv(self):
        def exact(n):
            buf = b""
            while len(buf) < n:
                chunk = self.sock.recv(n - len(buf))
                if not chunk:
                    raise EOFError("host closed")
                buf += chunk
            return buf
        assert exact(9) == b"RPPairing"
        return json.loads(exact(int.from_bytes(exact(2), "big")))["message"]["plain"]["_0"]

    def send_tlv(self, entries):
        self.send({"event": {"_0": {"pairingData": {"_0": {
            "data": base64.b64encode(tlv8.encode(entries)).decode(), "startNewSession": True,
            "kind": "setupManualPairing"}}}}})

    def recv_tlv(self):
        return tlv8.decode(base64.b64decode(self.recv()["event"]["_0"]["pairingData"]["_0"]["data"]))

    def handshake(self):
        self.send({"request": {"_0": {"handshake": {"_0": {
            "wireProtocolVersion": 26, "hostOptions": {"attemptPairVerify": False}}}}}})
        return self.recv()["response"]["_1"]["handshake"]["_0"]

    def start(self):
        info = self.handshake()
        self.send_tlv([(tlv8.STATE, b"\x01"), (0, b"\x00")])
        return info

    def finish(self, code):
        """From M2 on. Returns the host's M6 as a dict, or raises."""
        m2 = self.recv_tlv()
        salt, big_b = m2[tlv8.SALT], m2[tlv8.PUBLIC_KEY]
        x = srp.x_with_user(srp.PAIR_SETUP, salt, b"Pair-Setup", code.encode())
        client = srp.Client(srp.PAIR_SETUP)
        session = client.process(b"Pair-Setup", salt, big_b, x)
        self.send_tlv([(tlv8.STATE, b"\x03"), (tlv8.PUBLIC_KEY, client.public()), (tlv8.PROOF, session.client_proof)])
        m4 = self.recv_tlv()
        if tlv8.ERROR in m4:
            return {"error": m4[tlv8.ERROR]}
        assert srp.same(m4[tlv8.PROOF], session.server_proof), "host's proof does not verify"
        key = crypto.hkdf_sha512(session.key, b"Pair-Setup-Encrypt-Salt", b"Pair-Setup-Encrypt-Info")
        seed = os.urandom(32)
        device_x = crypto.hkdf_sha512(session.key, b"Pair-Setup-Controller-Sign-Salt",
                                      b"Pair-Setup-Controller-Sign-Info")
        ident = b"11111111-2222-3333-4444-555555555555"
        public = crypto.ed25519_public(seed)
        info = opack.encode({"altIRK": bytes(range(16)), "name": "Test device", "model": "iPhone17,1",
                             "accountID": ident.decode(), "remotepairing_udid": "00008140-TEST"})
        plain = tlv8.encode([(tlv8.IDENTIFIER, ident), (tlv8.PUBLIC_KEY, public),
                             (tlv8.SIGNATURE, crypto.ed25519_sign(seed, device_x + ident + public)),
                             (tlv8.INFO, info)])
        self.send_tlv([(tlv8.STATE, b"\x05"),
                       (tlv8.ENCRYPTED_DATA, crypto.chacha_seal(key, b"\0\0\0\0PS-Msg05", plain))])
        m6 = self.recv_tlv()
        opened = tlv8.decode(crypto.chacha_open(key, b"\0\0\0\0PS-Msg06", m6[tlv8.ENCRYPTED_DATA]))
        accessory_x = crypto.hkdf_sha512(session.key, b"Pair-Setup-Accessory-Sign-Salt",
                                         b"Pair-Setup-Accessory-Sign-Info")
        signed = accessory_x + opened[tlv8.IDENTIFIER] + opened[tlv8.PUBLIC_KEY]
        assert ed25519_verify(opened[tlv8.PUBLIC_KEY], opened[tlv8.SIGNATURE], signed), "host's M6 signature"
        return {"identifier": opened[tlv8.IDENTIFIER].decode(), "public_key": opened[tlv8.PUBLIC_KEY],
                "info": opack.decode(opened[tlv8.INFO])}

    def close(self):
        self.sock.close()


def pair(host, port, code_fn, timeout=20):
    d = Device(host, port, timeout)
    try:
        info = d.start()
        result = d.finish(code_fn())
        result["handshake"] = info
        return result
    finally:
        d.close()

