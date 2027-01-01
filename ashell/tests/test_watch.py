"""An app's Apple Watch app sent to the paired Watch (device/watch.py), with
BariStore's stand-in for one: its lockdownd and streaming_zip_conduit behind
companion_proxy, both in real TLS that takes only the certificate it was paired
with."""

import os
import socket
import ssl
import struct
import sys
import threading
import unittest
import zipfile
import zlib
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402

from siboot import crypto  # noqa: E402
from siboot.device import services, watch  # noqa: E402


class SocketConn:
    """A socket with TcpConn's methods."""

    def __init__(self, sock):
        self.sock = sock

    def write_all(self, data, timeout=30):
        self.sock.sendall(data)

    def read_exact(self, n, timeout=30):
        out = b""
        while len(out) < n:
            try:
                piece = self.sock.recv(n - len(out))
            except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError):
                piece = b""
            if not piece:
                raise watch.TcpError("closed")
            out += piece
        return out

    def close(self):
        self.sock.close()


class FakeWatch:
    """A watch behind companion_proxy: lockdown and streaming_zip_conduit, both behind real TLS that takes only the
    host certificate it was paired with."""

    def __init__(self, results):
        self.key, self.results, self.record = crypto.rsa_generate(), results, None
        self.public = watch.pem(b"RSA PUBLIC KEY", crypto.rsa_public_pkcs1(self.key))
        self.pairs, self.received, self.errors, self.open = 0, [], [], set()
        self.model = "Watch7,5"
        self.tunnel = self.stack = self

    def companion(self, _, request):
        port = request["GizmoRemotePortNumber"]
        if request["Command"] == "StopForwardingServicePort":
            self.open.discard(port)
            return {"Command": "ComandSuccess"}
        self.open.add(port)
        return {"CompanionProxyServicePort": port + 1}

    def connect(self, port):
        assert port - 1 in self.open
        ours, theirs = socket.socketpair()
        ours.settimeout(20)
        theirs.settimeout(20)
        threading.Thread(target=self.serve, args=(theirs, port), daemon=True).start()
        return SocketConn(ours)

    def serve(self, sock, port):
        try:
            (self.lockdown if port == watch.LOCKDOWN_PORT + 1 else self.conduit)(sock)
        except watch.TcpError:
            pass
        except Exception as e:
            self.errors.append(e)
        finally:
            sock.close()

    def secure(self, sock):
        folder = helpers.scratch("fake-watch")
        os.makedirs(folder, exist_ok=True)
        mine, root = os.path.join(folder, "device.pem"), os.path.join(folder, "root.pem")
        with open(mine, "wb") as f:
            f.write(watch.pem(b"PRIVATE KEY", crypto.rsa_to_der(self.key)) + self.record["DeviceCertificate"])
        with open(root, "wb") as f:
            f.write(self.record["RootCertificate"])
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(mine)
        context.load_verify_locations(root)
        context.verify_mode = ssl.CERT_REQUIRED
        return services.ServiceConn(SocketConn(context.wrap_socket(sock, server_side=True)))

    def lockdown(self, sock):
        c = services.ServiceConn(SocketConn(sock))
        while True:
            r = c.recv()
            if r["Request"] == "GetValue":
                said = {"DevicePublicKey": self.public, "ProductType": self.model}.get(r["Key"])
                c.send({"Value": said} if said else {"Error": "PasswordProtected"})
            elif r["Request"] == "Pair":
                self.pairs += 1
                self.record = r["PairRecord"]
                c.send({"Error": "PairingDialogResponsePending"} if self.pairs == 1 else {})
            elif r["Request"] == "StartSession":
                if self.record is None or r["HostID"] != self.record["HostID"]:
                    c.send({"Error": "InvalidHostID"})
                else:
                    c.send({"EnableSessionSSL": True, "SessionID": "1"})
                    c = self.secure(sock)
            elif r["Request"] == "StartService":
                c.send({"Port": 5000, "EnableServiceSSL": True})

    def conduit(self, sock):
        c = self.secure(sock)
        c.recv()
        files = {}
        while True:
            if c.conn.read_exact(4) == b"PK\x01\x02":
                break
            head = struct.unpack("<HHHHHIIIHH", c.conn.read_exact(26))
            name = c.conn.read_exact(head[8]).decode()
            c.conn.read_exact(head[9])
            files[name] = c.conn.read_exact(head[7])
            assert zlib.crc32(files[name]) == head[5]
        self.received.append(files)
        c.send({"InstallProgressDict": {"Status": "CreatingStagingDirectory", "PercentComplete": 5}})
        c.send(self.results.pop(0))


class WatchInstall(unittest.TestCase):
    def test_sends_the_watch_app_over_a_pairing_it_keeps(self):
        folder = helpers.scratch("watch-install")
        os.makedirs(folder, exist_ok=True)
        ipa = os.path.join(folder, "a.ipa")
        big = os.urandom(70000)
        with zipfile.ZipFile(ipa, "w") as z:
            for name, data in (("Payload/A.app/Info.plist", b"phone"), ("Payload/A.app/Watch/W.app/W", big),
                               ("Payload/A.app/Watch/W.app/Info.plist", b"watch"),
                               ("Payload/A.app/Watch/W.app/PlugIns/X.appex/X", b"")):
                z.writestr(name, data)
        done = {"Status": "DataComplete"}
        busy = {"InstallProgressDict": {"Error": "E", "ErrorDescription": "IXErrorDomain Code=48"}}
        refused = {"InstallProgressDict": {"Error": "ApplicationVerificationFailed", "ErrorDescription": "why"}}
        fake, said = FakeWatch([busy, done, refused, done]), []
        send = lambda: watch.install(fake, ipa, lambda: said.append("trust"), lambda: said.append("installing"))
        with patch.object(watch, "companion", fake.companion), patch.object(watch.time, "sleep"):
            send()
            self.assertEqual(said, ["trust", "installing"])
            self.assertEqual((fake.pairs, len(fake.received), fake.open), (2, 2, set()))
            got = {k: v for k, v in fake.received[1].items() if k.startswith("Payload/")}
            self.assertEqual(got, {"Payload/W.app/W": big, "Payload/W.app/Info.plist": b"watch",
                                   "Payload/W.app/PlugIns/X.appex/X": b""})
            with self.assertRaisesRegex(services.ServiceError, "ApplicationVerificationFailed: why"):
                send()
            self.assertEqual((fake.pairs, fake.open), (2, set()))       # the kept pairing was used
            fake.record = None                                          # the watch forgot us
            send()
            self.assertEqual(fake.pairs, 3)
            self.assertEqual(said, ["trust", "installing", "installing", "trust", "installing"])
            fake.model = "Watch6,18"        # runs arm64_32 alone, which this app has not: told before it is asked to trust
            with self.assertRaises(watch.TooOld):
                send()
            self.assertEqual((fake.pairs, len(said), fake.open), (3, 5, set()))
            for code in (helpers.watch_macho(0x8000), helpers.fat(helpers.watch_macho(0x8000), helpers.macho(0x8000))):
                with zipfile.ZipFile(ipa, "w") as z:
                    z.writestr("Payload/A.app/Watch/W.app/W", code)
                fake.results.append(done)
                send()
                self.assertEqual(fake.received[-1]["Payload/W.app/W"], code)
            fake.model = "Watch3,4"
            with self.assertRaises(watch.TooOld):
                send()
        self.assertEqual(fake.errors, [])

    def test_paired_watches(self):
        with patch.object(services.ServiceConn, "open") as conn:
            conn.return_value.request.side_effect = [{"PairedDevicesArray": ["W-1", "W-2"]}]
            self.assertEqual(services.paired_watches(None), ["W-1", "W-2"])
            conn.return_value.request.side_effect = [{"Error": "NoPairedWatches"}]
            self.assertEqual(services.paired_watches(None), [])
            conn.return_value.request.side_effect = [{"Error": "Denied"}]
            with self.assertRaisesRegex(services.ServiceError, "Denied"):
                services.paired_watches(None)
            self.assertEqual(conn.return_value.close.call_count, 3)


if __name__ == "__main__":
    unittest.main()
