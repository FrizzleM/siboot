"""The tunnel's TCP against smoltcp, an independent TCP/IPv6 implementation
playing the device (tests/peers/smolpeer: it listens on port 5000 and echoes
everything back): a large transfer arrives intact both ways. Build it with
`cargo build --release` in tests/peers/smolpeer and set SMOLPEER to the
binary; without it these skip. Also the checksum, the packet splitter, and what
the stack answers to segments made by hand (BariStore's)."""

import os
import socket
import struct
import sys
import subprocess
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402,F401  (a scratch home)

from siboot.device import tcp

SMOLPEER = os.environ.get("SMOLPEER")


class Pieces(unittest.TestCase):
    def test_checksum(self):
        whole = bytes([0x12, 0x34, 0x56, 0x78, 0x9a, 0xbc, 0xde])
        self.assertEqual(tcp.checksum(whole), 0x1e96)
        self.assertEqual(tcp.checksum(bytes([0x00, 0x01, 0xf2, 0x03, 0xf4, 0xf5, 0xf6, 0xf7])), 0x220d)

    def test_reassembler(self):
        p1 = bytes([0x60, 0, 0, 0, 0, 2, 6, 64]) + bytes(32) + bytes([1, 2])
        r = tcp.Reassembler()
        self.assertEqual(len(r.push(p1 + p1[:10])), 1)
        self.assertEqual(len(r.push(p1[10:])), 1)

    def test_options(self):
        opts = bytes([1, 2, 4, 0x1f, 0x40, 1, 3, 3, 7, 0])
        self.assertEqual(tcp.tcp_option(opts, 2), b"\x1f\x40")
        self.assertEqual(tcp.tcp_option(opts, 3), b"\x07")
        self.assertIsNone(tcp.tcp_option(opts, 8))


class Segments(unittest.TestCase):
    """The stack against segments made by hand, as iOS's own TCP sends them."""

    def setUp(self):
        self.ours, self.theirs = (socket.inet_pton(socket.AF_INET6, a) for a in ("fd00::2", "fd00::1"))
        self.sent = []
        self.stack = tcp.Stack(self.ours, self.theirs, 16000, self.sent.append)
        out = {}
        t = threading.Thread(target=lambda: out.update(conn=self.stack.connect(5000)))
        t.start()
        while not self.sent:
            time.sleep(0.01)
        self.port, _, iss = struct.unpack_from(">HHI", self.sent[0], 40)
        self.ack = (iss + 1) & 0xFFFFFFFF
        self.deliver(tcp.SYN | tcp.ACK, 999)
        t.join(5)
        self.conn = out["conn"]
        self.sent.clear()

    def tearDown(self):
        self.stack.link_down("test over")

    def deliver(self, flags, seq, payload=b""):
        t = struct.pack(">HHIIBBHHH", 5000, self.port, seq, self.ack, 5 << 4, flags, 65535, 0, 0) + payload
        self.stack.deliver(struct.pack(">IHBB", 0x60000000, len(t), 6, 64) + self.theirs + self.ours + t)

    def acks(self):
        """The acknowledgment number of every segment sent since the last ask."""
        out = [struct.unpack_from(">I", p, 48)[0] for p in self.sent]
        self.sent.clear()
        return out

    def test_a_keepalive_probe_is_answered(self):
        """iOS asks an idle connection whether it's still there with an empty segment one below the next byte, and
        resets it when nothing comes back: an install iOS said nothing about for 31 s failed (BariStore's issues 87 and 94)."""
        self.deliver(tcp.ACK, 999)
        self.assertEqual(self.acks(), [1000])
        self.deliver(tcp.ACK | tcp.PSH, 1000, b"hello")
        self.assertEqual(self.acks(), [1005])
        self.deliver(tcp.ACK, 1004)
        self.assertEqual(self.acks(), [1005])
        self.assertEqual(self.conn.read_exact(5), b"hello")

    def test_a_plain_acknowledgment_is_not(self):
        self.deliver(tcp.ACK, 1000)
        self.assertEqual(self.acks(), [], "two stacks would answer each other for ever")

    def test_a_repeated_syn_ack_or_fin_is_answered(self):
        """Our answer to it was lost: without another one the device sends it again until it gives up."""
        self.deliver(tcp.SYN | tcp.ACK, 999)
        self.assertEqual(self.acks(), [1000])
        for _ in range(2):
            self.deliver(tcp.FIN | tcp.ACK, 1000)
            self.assertEqual(self.acks(), [1001])


@unittest.skipUnless(SMOLPEER, "SMOLPEER (tests/peers/smolpeer) not built")
class AgainstSmoltcp(unittest.TestCase):
    def echo(self, mtu, buffer, total):
        peer = subprocess.Popen([SMOLPEER, str(mtu), str(buffer)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        write_lock = threading.Lock()

        def send(packet):
            with write_lock:
                peer.stdin.write(struct.pack(">I", len(packet)) + packet)
                peer.stdin.flush()

        ours = socket.inet_pton(socket.AF_INET6, "fd00::2")
        theirs = socket.inet_pton(socket.AF_INET6, "fd00::1")
        stack = tcp.Stack(ours, theirs, 16000, send)

        def link():
            while True:
                head = peer.stdout.read(4)
                if len(head) < 4:
                    return
                stack.deliver(peer.stdout.read(struct.unpack(">I", head)[0]))

        threading.Thread(target=link, daemon=True).start()
        try:
            conn = stack.connect(5000)
            data = bytes((i * 7) % 251 for i in range(total))
            got = bytearray()

            def reader():
                while len(got) < total:
                    got.extend(conn.read_exact(min(65536, total - len(got)), timeout=30))

            t = threading.Thread(target=reader)
            t.start()
            for at in range(0, total, 16384):
                conn.write_all(data[at:at + 16384])
            t.join(60)
            self.assertEqual(len(got), total)
            self.assertTrue(bytes(got) == data, "echoed bytes differ")
            conn.close()
        finally:
            stack.link_down("test over")
            peer.kill()
            peer.wait()
            peer.stdin.close()
            peer.stdout.close()

    def test_echo(self):
        self.echo(1500, 65536, 300000)

    def test_big_segments_and_scaled_window(self):
        """Jumbo segments (the tunnel's MTU) and a peer window above 64 KiB,
        which only works when window scaling is honoured."""
        self.echo(9000, 1 << 20, 3000000)


if __name__ == "__main__":
    unittest.main()
