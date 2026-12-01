"""Makes the probe's binary files, which rootshell's shell can't write itself.

    /usr/bin/python3 -I rootshell/probe/make-files.py

* query.bin: a lockdown QueryType request (4-byte big-endian length, then an
  XML plist), what `nc` sends to lockdownd.
* bytes.bin: the bytes 0 to 255, one each. probe.sh takes the four bytes of
  the iPhone's Wi-Fi address from it (`tail -c +N | head -c 1`): rootshell's
  printf writes text, so it can't write a byte above 127.
* announce-head.bin, goodbye-head.bin: siboot's "Pair with" announcement
  (src/mdns.rs: PTR, SRV, TXT, then the A record), with TTL 600 and 0, all but
  the A record's 4 address bytes, which come last. The identity is made here,
  once; its authTag is siboot's (src/pairing/record.rs).
"""
import base64
import os
import plistlib
import struct
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "siboot probe"
PORT = 50731
SERVICE = "_remotepairing-pairable-host._tcp.local"
MASK = (1 << 64) - 1


def rotl(x, b):
    return ((x << b) | (x >> (64 - b))) & MASK


def siphash24(key, data):
    k0, k1 = struct.unpack("<QQ", key)
    v = [k0 ^ 0x736F6D6570736575, k1 ^ 0x646F72616E646F6D,
         k0 ^ 0x6C7967656E657261, k1 ^ 0x7465646279746573]

    def rnd():
        v[0] = (v[0] + v[1]) & MASK; v[1] = rotl(v[1], 13) ^ v[0]; v[0] = rotl(v[0], 32)
        v[2] = (v[2] + v[3]) & MASK; v[3] = rotl(v[3], 16) ^ v[2]
        v[0] = (v[0] + v[3]) & MASK; v[3] = rotl(v[3], 21) ^ v[0]
        v[2] = (v[2] + v[1]) & MASK; v[1] = rotl(v[1], 17) ^ v[2]; v[2] = rotl(v[2], 32)

    full = len(data) // 8 * 8
    for i in range(0, full, 8):
        m = struct.unpack("<Q", data[i:i + 8])[0]
        v[3] ^= m; rnd(); rnd(); v[0] ^= m
    last = (len(data) & 0xFF) << 56
    for i, byte in enumerate(data[full:]):
        last |= byte << (8 * i)
    v[3] ^= last; rnd(); rnd(); v[0] ^= last
    v[2] ^= 0xFF
    for _ in range(4):
        rnd()
    return v[0] ^ v[1] ^ v[2] ^ v[3]


# SipHash paper, Appendix A; siboot's src/siphash.rs checks the same.
assert siphash24(bytes(range(16)), bytes(range(15))) == 0xA129CA6149BE45E5


def name(n):
    out = b""
    for label in n.rstrip(".").split("."):
        out += bytes([len(label)]) + label.encode()
    return out + b"\0"


def record(owner, kind, rdata, ttl, unique):
    return name(owner) + struct.pack(">HHIH", kind, 1 | (0x8000 if unique else 0), ttl, len(rdata)) + rdata


def head(identifier, alt_irk, ttl):
    tag = struct.pack("<Q", siphash24(alt_irk, identifier.encode()))
    auth_tag = bytes(tag[5 - i] for i in range(6))
    txt = [("name", NAME), ("identifier", identifier), ("authTag", base64.b64encode(auth_tag).decode()),
           ("model", "Mac17,7"), ("flags", "1"), ("ver", "26"), ("minVer", "17")]
    host = "siboot-" + identifier.lower().replace("-", "")[:8] + ".local"
    full = identifier + "." + SERVICE
    srv = struct.pack(">HHH", 0, 0, PORT) + name(host)
    txt_rdata = b"".join(bytes([len(f"{k}={v}")]) + f"{k}={v}".encode() for k, v in txt)
    records = [record(SERVICE, 12, name(full), ttl, False),
               record(full, 33, srv, ttl, True),
               record(full, 16, txt_rdata, ttl, True),
               record(host, 1, b"", ttl, True)]
    packet = struct.pack(">HHHHHH", 0, 0x8400, 0, len(records), 0, 0) + b"".join(records)
    # The A record's length says 4; its 4 bytes are the address probe.sh adds.
    assert packet.endswith(b"\x00\x00")
    return packet[:-2] + b"\x00\x04"


def write(fname, data):
    with open(os.path.join(HERE, fname), "wb") as f:
        f.write(data)
    print(f"{fname}: {len(data)} bytes")


query = plistlib.dumps({"Label": "siboot-probe", "Request": "QueryType"}, fmt=plistlib.FMT_XML)
write("query.bin", struct.pack(">I", len(query)) + query)
write("bytes.bin", bytes(range(256)))
identifier = str(uuid.uuid4()).upper()
alt_irk = os.urandom(16)
for fname, ttl in (("announce-head.bin", 600), ("goodbye-head.bin", 0)):
    data = head(identifier, alt_irk, ttl)
    # nc sends at most 1024 bytes in one datagram.
    assert len(data) + 4 <= 1024
    write(fname, data)
