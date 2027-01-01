"""Side by Side (sidebyside.py): the Trust-prompt pairing (pairing/trust.py)
against a stand-in for another iPhone's lockdownd, which opens a tunnel with
nothing but what it was sent; then the run around it: which way it pairs, whose
Apple ID signs, what the app gets, and that nothing of theirs stays.

    python3 -I tests/test_sidebyside.py"""

import os
import plistlib
import socket
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402,F401  (a scratch SIBOOT_HOME)
from siboot import app as app_mod, catalog, crypto, handoff, install, sidebyside, state  # noqa: E402
from siboot.apple import accounts, gsa, portal  # noqa: E402
from siboot.device import lockdown, services, session  # noqa: E402
from siboot.pairing import flow, identity, imported, netinfo, trust  # noqa: E402
from siboot.sign import bundle  # noqa: E402
from test_import import Frames, MockLockdownd, _key, first_packet  # noqa: E402
from test_tools import Apple  # noqa: E402

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding  # noqa: E402

INSTALL = install.install       # the runs below stand in for it
THEIR_UDID = "00008120-00AA11BB22CC33DD"
THEIRS = "192.168.1.42"


class Phone(MockLockdownd):
    """Someone else's iPhone: a lockdownd that pairs, answering each Pair
    request with the next of `answers` ("" for yes), then opens sessions with
    what it was paired with. `hang_up`: iOS 27's, which resets instead."""

    def __init__(self, answers=("",), **kw):
        super().__init__(None, **kw)
        self.answers, self.asked = list(answers), []
        self.device_key = _key()

    def session(self, conn):
        head = b""
        while len(head) < 4 or len(head) < 4 + int.from_bytes(head[:4], "big"):
            head = conn.recv(65536, socket.MSG_PEEK)
            if not head:
                return
        if self.hang_up or plistlib.loads(head[4:])["Request"] not in ("GetValue", "Pair"):
            return super().session(conn)
        frames = Frames(conn)
        while True:
            q = frames.recv()
            if q["Request"] == "GetValue":
                frames.send({"Request": "GetValue", "Key": q["Key"], "Value": {
                    "DevicePublicKey": self.device_key.public_key().public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.PKCS1),
                    "WiFiAddress": "a4:c3:61:00:00:02"}[q["Key"]]})
                continue
            self.asked.append(q)
            answer = self.answers.pop(0)
            if answer:
                frames.send({"Request": "Pair", "Error": answer})
                continue
            r = q["PairRecord"]
            load = lambda k: x509.load_pem_x509_certificate(r[k], crypto.BACKEND)
            self.trust(types.SimpleNamespace(device=load("DeviceCertificate"), device_key=self.device_key,
                                             root=load("RootCertificate"), host_id=r["HostID"], buid=r["SystemBUID"]))
            frames.send({"Request": "Pair", "EscrowBag": b"bag" * 10})


class Trust(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(trust, "time", mock.Mock(sleep=lambda s: None, time=time.time))
        p.start()
        self.addCleanup(p.stop)

    def pair(self, phone, check=lambda: None):
        phone.start()
        self.addCleanup(phone.stop)
        said = []
        return trust.pair(lockdown.Dial("127.0.0.1"), phone.port, "siboot", said.append, check), said

    def test_a_tunnel_opens_with_what_the_prompt_gave(self):
        phone = Phone([trust.LOCKED, trust.PROMPTED, trust.PROMPTED, ""])
        record, said = self.pair(phone)
        self.assertEqual(phone.errors, [])
        self.assertEqual(said, [trust.LOCKED, trust.PROMPTED], "each said once")
        self.assertEqual((record["EscrowBag"], record["WiFiMACAddress"]), (b"bag" * 10, "a4:c3:61:00:00:02"))
        r = trust.as_record(record, sidebyside.RECORD_NAME)
        # What apps are handed is a pairing file like any other a computer makes.
        k = imported.kind_of(r.raw)
        self.assertEqual((k.lockdown, k.remote, k.usable), (True, False, True))
        self.assertIsNone(r.host)
        t = session.Tunnel(r, session.LockdownAt("127.0.0.1", phone.port))
        try:
            self.assertIsNotNone(first_packet(t, phone))
            self.assertEqual(phone.errors, [])
        finally:
            t.close()

    def test_no_private_key_is_sent(self):
        phone = Phone()
        record, _ = self.pair(phone)
        sent = phone.asked[0]
        self.assertEqual(sorted(sent["PairRecord"]), ["DeviceCertificate", "DevicePublicKey", "HostCertificate", "HostID",
                                                      "RootCertificate", "SystemBUID", "WiFiMACAddress"])
        self.assertNotIn(b"PRIVATE", plistlib.dumps(sent))
        self.assertEqual((sent["HostName"], sent["ProtocolVersion"], sent["PairingOptions"]),
                         ("siboot", "2", {"ExtendedPairingErrors": True}))
        self.assertIn(b"BEGIN PRIVATE KEY", record["HostPrivateKey"])

    def test_the_certificates(self):
        """Read by another X.509 implementation: a host certificate that signs
        itself, and one for the iPhone's own key by the same signer."""
        phone = Phone()
        record, _ = self.pair(phone)
        host, device = (x509.load_pem_x509_certificate(record[k], crypto.BACKEND) for k in ("HostCertificate", "DeviceCertificate"))
        self.assertEqual(record["HostCertificate"], record["RootCertificate"])
        spki = lambda k: k.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.assertEqual(spki(device.public_key()), spki(phone.device_key.public_key()))
        private = serialization.load_pem_private_key(record["HostPrivateKey"], None, crypto.BACKEND)
        self.assertEqual(spki(host.public_key()), spki(private.public_key()))
        for c in (host, device):
            private.public_key().verify(c.signature, c.tbs_certificate_bytes, padding.PKCS1v15(), hashes.SHA256())
            self.assertEqual((c.version, c.serial_number, c.issuer), (x509.Version.v3, 1, c.subject))
            self.assertTrue(c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
            self.assertGreater(c.not_valid_after.timestamp(), time.time() + 9 * 365 * 86400)

    def test_each_pairing_has_its_own_host_id(self):
        a, b = (self.pair(Phone())[0] for _ in range(2))
        self.assertNotEqual(a["HostID"], b["HostID"])
        self.assertEqual(a["SystemBUID"], b["SystemBUID"])

    def test_dont_trust(self):
        with self.assertRaises(trust.Declined):
            self.pair(Phone([trust.PROMPTED, "UserDeniedPairing"]))

    def test_an_iphone_that_pairs_over_usb_alone(self):
        with self.assertRaises(lockdown.HungUp):
            self.pair(Phone(hang_up=True))
        with self.assertRaisesRegex(lockdown.LockdownError, "refused to pair: InvalidPairRecord"):
            self.pair(Phone(["InvalidPairRecord"]))

    def test_cancel_stops_asking(self):
        phone, n = Phone([trust.PROMPTED] * 50), []

        def check():
            n.append(1)
            if len(n) == 3:
                raise app_mod.Cancelled("Cancelled.")

        with self.assertRaises(app_mod.Cancelled):
            self.pair(phone, check)
        self.assertEqual(len(phone.asked), 2)


class Reach(unittest.TestCase):
    def test_what_answers_there(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
            self.assertEqual(session.reach("127.0.0.1", port), session.ANSWERED)
        self.assertEqual(session.reach("127.0.0.1", port), session.CLOSED)
        with mock.patch.object(session.socket, "create_connection", side_effect=socket.timeout()):
            self.assertEqual(session.reach("192.0.2.1", port), session.SILENT)

    def test_their_pairing_service(self):
        answers = {}
        ports = []
        with mock.patch.object(session, "knock", lambda host, port, answer=0: answers.get(port, session.CLOSED)), \
                mock.patch.object(session, "advertised_ports", lambda wait=1, at=None: ports if at == THEIRS else None):
            with self.assertRaises(session.NoService):
                session.service_at(THEIRS)
            ports.append(50123)
            answers[50123] = session.ANSWERED
            self.assertEqual(session.service_at(THEIRS), (THEIRS, 50123))
            answers[session.PAIRING_PORT] = session.ANSWERED
            self.assertEqual(session.service_at(THEIRS), (THEIRS, session.PAIRING_PORT))
            answers.clear()
            ports.clear()
            answers[session.PAIRING_PORT] = session.SILENT
            with self.assertRaises(session.NoRoute):
                session.service_at(THEIRS)


class Run(Apple):
    """The run with another iPhone, Apple and the signer stood in for."""

    def setUp(self):
        super().setUp()
        self.ios, self.devmode, self.paired_from = "26.3", True, THEIRS
        self.calls, self.opened, self.signed_as, self.handed = [], [], [], []
        self.lockdownd = session.ANSWERED
        self.install_error = self.open_error = None
        host = identity.HostIdentity.generate()

        self.patch(netinfo, "links", lambda: mock.Mock(wifi=True, known=True))
        self.patch(netinfo, "is_own", lambda a: a == "192.168.1.20")
        self.patch(netinfo, "direct_addresses", lambda: [("en0", "192.168.1.20")])
        self.patch(session, "reach", lambda host, port=0, timeout=0: self.lockdownd)
        self.patch(session, "service_at", lambda host: (host, 49152))
        self.patch(sidebyside, "BETWEEN", 0)

        def ask_to_trust(way, port, name, waiting, check):
            self.calls.append("trust")
            waiting(trust.PROMPTED)
            if self.ios.startswith("27"):
                raise lockdown.HungUp("lockdownd hung up")
            return {"HostID": "H"}

        def from_settings(on_event, cancelled=None, address=""):
            self.calls.append("settings")
            on_event("waiting", None)
            on_event("code", ("123456", 1))
            self.in_settings()
            return identity.PairingRecord(host, identity.Peer(udid=THEIR_UDID, name="Their iPhone")), self.paired_from

        self.in_settings = lambda: None
        self.patch(trust, "pair", ask_to_trust)
        self.patch(flow, "run_theirs", from_settings)

        def opened(record, where):
            self.opened.append(where)
            if self.open_error:
                raise self.open_error
            return mock.Mock(udid=THEIR_UDID, properties={}, record=record)

        self.patch(session, "Session", opened)
        self.patch(services, "device_values", lambda s: {"DeviceName": "Ada's iPhone", "ProductVersion": self.ios,
                                                         "UniqueDeviceID": THEIR_UDID})
        self.patch(services, "developer_mode", lambda s: self.devmode)

        def login(email, password, ask, status, client, home=""):
            self.calls.append("login %s" % email)
            account = gsa.Account(email, xcode_token="t", xcode_expiry_ms=(time.time() + 3600) * 1000)
            account.home = home
            os.makedirs(state.path(home), exist_ok=True)
            return mock.Mock(), account

        self.patch(gsa, "login", login)
        self.patch(app_mod.App, "get_build", lambda a, build, c, ios, blocked="": self.calls.append(
            ("build", build, c["channel"], ios)) or ("/tmp/a.ipa", None))
        self.patch(bundle, "peek", lambda path: mock.Mock(minimum_os="17.4"))

        def shared(ctx):
            self.signed_as.append((ctx.udid, ctx.device_name, ctx.what, ctx.portal is not None))
            return mock.Mock(cert=portal.DevCert("S", b"der", None, "machine"))

        def sign(ctx, sh, ipa, build, record, kept=None, own=None):
            self.calls.append("sign")
            return install.Prepared(build=build, name=catalog.NAMES.get(build, "App"), bundle_id="com.example.TEAM", info={},
                                    source=ipa, executable="x", sidestore_executable=None)

        self.patch(install, "shared", shared)
        self.patch(install, "sign", sign)

        def install_it(s, prepared, status, landed=None):
            self.calls.append("install")
            if self.install_error:
                raise self.install_error

        self.patch(install, "install", install_it)
        self.patch(handoff, "hand_over", lambda s, build, bid, record, signed, sign_in=None: self.handed.append(
            (build, record, sign_in)) or handoff.Handed())
        self.patch(app_mod, "certificate_only", lambda team, cert: "certificate")
        self.patch(app_mod.App, "sign_in_handoff", lambda a, apple, team, cert: "sign-in")

    def go(self, sign_in=("ada@example.com", "pw"), **picked):
        r = self.act("side", do="start", **dict({"by_ip": True, "ip": THEIRS, "own_account": False}, **picked))
        self.assertTrue(r["ok"], r)
        if sign_in:
            q = self.until(lambda: self.siboot.snapshot()["question"], "the sign-in")
            self.assertTrue(q["theirs"])
            self.siboot.answer(q["id"], {"email": sign_in[0], "password": sign_in[1]})
        return self.ended()

    @property
    def run_(self):
        return self.siboot.snapshot()["side"]["run"]

    def states(self):
        return {s["key"]: s["state"] for s in self.run_["steps"]}

    def nothing_kept(self):
        s = self.siboot.side
        self.assertEqual((s.record, s.address, s.apple, s.home, s.ip), (None, "", None, "", ""))
        self.assertEqual(os.listdir(state.path(sidebyside.FOLDER)) if os.path.isdir(state.path(sidebyside.FOLDER)) else [], [])

    def test_their_apple_id_on_ios_26(self):
        before = [a.email for a in accounts.saved()]
        t = self.go(app="sideinstaller")
        self.assertEqual((t["error"], t["result"]), ("", "SideInstaller is on their iPhone."))
        self.assertEqual(self.calls, ["trust", "login ada@example.com", ("build", "sideinstaller", "stable", "26.3"),
                                      "sign", "install"])
        self.assertEqual(self.opened, [session.LockdownAt(THEIRS, lockdown.PORT)])
        self.assertEqual(self.signed_as, [(THEIR_UDID, "Ada's iPhone", "their iPhone", True)])
        build, record, sign_in = self.handed[0]
        self.assertEqual((build, record.imported, sign_in), ("sideinstaller", sidebyside.RECORD_NAME, "certificate"))
        self.assertEqual(set(self.states().values()), {"done"})
        done = self.run_["done"]
        self.assertIn("Keep their iPhone on Wi-Fi: SideInstaller works over it.", done["steps"])
        self.assertEqual(done["left_out"], "")
        self.nothing_kept()
        self.assertEqual([a.email for a in accounts.saved()], before)
        self.assertEqual(self.siboot.snapshot()["account"]["email"], "old@example.com")

    def test_ios_27_pairs_from_its_settings(self):
        self.ios = "27.1"
        seen = []
        self.in_settings = lambda: seen.append((self.run_["asks"], self.run_["code"], self.states()["pair"]))
        self.go(app="sidestore", channel="nightly")
        self.assertEqual(self.calls[:2], ["trust", "settings"])
        self.assertEqual(seen, [("settings", "123456", "waiting")])
        self.assertEqual(self.opened, [(THEIRS, 49152)])
        self.assertEqual(self.calls[3], ("build", "sidestore", "nightly", "27.1"))
        self.assertEqual(self.handed[0][2], "sign-in")
        self.assertIsNotNone(self.handed[0][1].host)
        self.nothing_kept()

    def test_sideinstaller_with_an_ios_27_pairing_needs_loopback(self):
        self.ios = "27.1"
        self.go(app="sideinstaller")
        self.assertTrue(any("add Loopback" in s for s in self.run_["done"]["steps"]))
        self.assertFalse(any("Keep their iPhone on Wi-Fi" in s for s in self.run_["done"]["steps"]))

    def test_without_an_address_only_its_settings(self):
        self.ios, self.paired_from = "27.1", "192.168.1.77"
        self.go(app="altstore", by_ip=False, ip="")
        self.assertEqual(self.calls[0], "settings")
        self.assertEqual(self.opened, [("192.168.1.77", 49152)])
        self.assertEqual(self.handed[0][0], "altstore")
        self.assertTrue(self.run_["done"]["steps"][-1].endswith("so the setup skips pairing."))

    def test_an_iphone_that_never_connects_is_told_to_type_its_address(self):
        self.patch(sidebyside, "UNSEEN", 0.05)
        hint = []

        def wait_long(on_event, cancelled=None, address=""):
            on_event("waiting", None)
            self.until(lambda: self.run_["unseen"], "the hint")
            hint.append(True)
            raise flow.Failed("Settings did not connect within 10 minutes")

        self.patch(flow, "run_theirs", wait_long)
        t = self.go(sign_in=None, by_ip=False, ip="")
        self.assertEqual(hint, [True])
        self.assertEqual(t["error"], "Pairing with their iPhone didn't finish: Settings did not connect within 10 minutes")
        self.assertFalse(self.run_["unseen"])

    def test_try_again_uses_what_is_left(self):
        self.install_error = install.TooManyApps()
        t = self.go()
        self.assertEqual(t["error"], sidebyside.THREE_APPS)
        self.assertEqual((self.states()["sign"], self.states()["install"]), ("done", "failed"))
        side = self.siboot.snapshot()["side"]
        self.assertEqual((side["paired"], side["signed_in"]), (True, "ada@example.com"))
        self.assertTrue(os.path.isdir(state.path(self.siboot.side.home)))
        self.install_error, self.calls = None, []
        t = self.go(sign_in=None)
        self.assertEqual((t["error"], self.calls), ("", [("build", "sideinstaller", "stable", "26.3"), "sign", "install"]))
        self.nothing_kept()

    def lost(self, there):
        """A run whose install gets no answer: the connection goes with it, or only the one that asked (`there`: what
        their iPhone has after it)."""
        apps, ipa = [], state.path("signed.ipa")
        self.patch(app_mod, "CONFIRM_FOR", 0.1)
        self.patch(app_mod, "CONFIRM_EVERY", 0.01)
        self.patch(services, "installed_apps", lambda s: list(apps))
        self.patch(services, "clear_staging", lambda s: self.calls.append("cleared"))

        def sign(ctx, sh, source, build, record, kept=None, own=None):
            with open(ipa, "wb") as f:
                f.write(b"signed")
            return install.Prepared(build=build, name="SideInstaller", bundle_id="com.example.TEAM", info={}, source=source,
                                    executable="x", sidestore_executable=None, ipa=ipa, shown_version="2.0", number="5")

        def no_answer(s, path, status):
            self.calls.append("install")
            apps.extend(there)
            raise services.InstallUnconfirmed("no answer")

        self.patch(install, "sign", sign)
        self.patch(install, "install", INSTALL)
        self.patch(services, "install", no_answer)
        return self.go()

    APP = {"CFBundleIdentifier": "com.example.TEAM", "CFBundleShortVersionString": "2.0", "CFBundleVersion": "5",
           "ProfileValidated": True, "Path": "/x/1/A.app"}

    def test_a_lost_answer_is_looked_up_on_their_iphone(self):
        t = self.lost([self.APP])
        self.assertEqual((t["error"], t["result"]), ("", "SideInstaller is on their iPhone."))
        self.assertEqual((self.calls.count("install"), self.calls[-1]), (1, "cleared"))
        self.assertEqual(len(self.opened), 1, "the tunnel still answers")
        self.assertEqual(len(self.handed), 1)
        self.nothing_kept()

    def test_a_lost_tunnel_is_opened_again_for_it(self):
        gone = []

        def devmode(s):
            if "install" in self.calls and not gone:
                gone.append(s)
                raise OSError("gone")
            return True

        self.patch(services, "developer_mode", devmode)
        self.assertEqual(self.lost([self.APP])["error"], "")
        self.assertEqual((len(self.opened), len(self.handed)), (2, 1))
        gone[0].close.assert_called()

    def test_a_lost_answer_and_no_app(self):
        self.assertIn("The connection to the iPhone was lost while iOS installed SideInstaller, and it isn't there yet.",
                      self.lost([])["error"])
        self.assertEqual((self.calls.count("install"), self.handed), (1, []))
        self.assertTrue(self.siboot.snapshot()["side"]["paired"], "for the next try")

    def test_the_pairing_of_another_address_isnt_used(self):
        self.install_error = install.InstallError("iOS wouldn't install the app (no).")
        self.go()
        self.install_error, self.calls = None, []
        self.go(sign_in=None, ip="192.168.1.43")
        self.assertEqual(self.calls[0], "trust")
        self.assertEqual(self.opened[-1], session.LockdownAt("192.168.1.43", lockdown.PORT))

    def test_my_apple_id_signs_without_handing_its_certificate_over(self):
        t = self.go(sign_in=None, own_account=True)
        self.assertEqual(t["error"], "")
        self.assertNotIn("login", " ".join(map(str, self.calls)))
        self.assertIsNone(self.handed[0][2])

    def test_an_apple_id_saved_here_signs_in_where_it_always_does(self):
        self.go(sign_in=("old@example.com", "pw"))
        self.assertIsNone(self.handed[0][2])
        self.assertFalse(os.path.isdir(state.path(sidebyside.FOLDER)) and os.listdir(state.path(sidebyside.FOLDER)))
        self.assertEqual([a.email for a in accounts.saved()], ["old@example.com"])

    def test_a_lockdown_pairing_from_ios_26_4_on(self):
        self.ios = "26.5"
        t = self.go(sign_in=None, app="sidestore")
        self.assertEqual(t["error"], sidebyside.NOT_FOR_IT % ("26.5", "SideStore"))
        self.assertEqual(self.calls, ["trust"], "stopped before anything was signed")
        self.siboot.side.clear()
        self.go(app="sideinstaller")
        self.assertEqual((self.handed, self.run_["done"]["left_out"]), ([], "26.5"))
        self.assertIn("Open SideInstaller and import a pairing file made on a computer.", self.run_["done"]["steps"])
        self.siboot.side.again()
        self.go(app="altstore")
        self.assertEqual(self.handed, [])
        self.assertTrue(self.run_["done"]["steps"][-1].endswith("and follow its steps."))

    def test_this_iphone_isnt_theirs(self):
        self.ios, self.paired_from = "27.1", "192.168.1.20"
        self.assertEqual(self.go(sign_in=None, by_ip=False, ip="")["error"], sidebyside.THIS_ONE)
        self.assertFalse(self.siboot.snapshot()["side"]["paired"])
        self.paired_from = THEIRS
        with self.siboot.lock:
            self.siboot.i["device"]["udid"] = THEIR_UDID
        self.assertEqual(self.go(sign_in=None, by_ip=False, ip="")["error"], sidebyside.THIS_ONE)
        self.assertFalse(self.siboot.snapshot()["side"]["paired"])

    def test_developer_mode_off(self):
        self.devmode, asked = False, []
        self.patch(services, "developer_mode_request", lambda s, what: asked.append(what))
        self.assertEqual(self.go(sign_in=None)["error"], sidebyside.DEVMODE_OFF)
        self.assertEqual(asked, [services.SHOW_DEVELOPER_MODE])
        self.assertTrue(self.siboot.snapshot()["side"]["paired"], "for the next try")

    def test_an_ios_too_old_for_the_app(self):
        self.ios = "17.2"
        self.assertEqual(self.go()["error"], "SideInstaller needs iOS 17.4 or later. Their iPhone runs iOS 17.2.")

    def test_what_cannot_be_reached(self):
        self.lockdownd = session.SILENT
        self.assertIn("Couldn't reach their iPhone at %s. Check the address" % THEIRS, self.go(sign_in=None)["error"])
        self.lockdownd = session.CLOSED
        for error, says in ((session.NoRoute("x"), "Couldn't reach their iPhone at 192.168.1.42. Check that both"),
                            (session.NoService("x"), "refused the connection. It only accepts one while Developer Mode"),
                            (session.NotPaired(), "didn't come up: it didn't take the pairing it just gave")):
            self.open_error, self.opened = error, []
            self.assertIn(says, self.go(sign_in=None)["error"])
            # The pairing left by the try before goes first; refused, their iPhone is asked again.
            self.assertEqual(len(self.opened), 2 if isinstance(error, session.NotPaired) else sidebyside.TRIES)

    def test_dont_trust(self):
        def declined(*args):
            raise trust.Declined("no")

        self.patch(trust, "pair", declined)
        self.assertEqual(self.go(sign_in=None)["error"], sidebyside.DECLINED)

    def test_checked_before_it_starts(self):
        says = lambda **r: self.act("side", do="start", **r)["message"]
        self.assertEqual(says(by_ip=True, ip=""), "Type their iPhone's IP address.")
        self.assertEqual(says(ip="192.168.1"), sidebyside.NOT_AN_ADDRESS % "192.168.1")
        self.assertEqual(says(ip="192.168.1.20"), sidebyside.OWN_ADDRESS % "192.168.1.20")
        self.assertEqual(says(ip=THEIRS, app="custom"), "Choose an IPA first.")
        self.patch(netinfo, "links", lambda: mock.Mock(wifi=False, known=True))
        self.assertEqual(says(app="sidestore"), sidebyside.WIFI_OFF)
        self.assertEqual((self.siboot.snapshot()["task"], self.run_["app"]), (None, ""))

    def test_an_address_typed_with_commas(self):
        # An iPhone set to Italian has only a comma on its number keyboard.
        self.assertEqual(self.go(ip="192,168,1,42")["error"], "")
        self.assertEqual(self.opened, [session.LockdownAt(THEIRS, lockdown.PORT)])

    def test_cancel_goes_back_to_the_choices(self):
        self.ios, going = "27.1", threading.Event()
        self.in_settings = lambda: going.wait(5)
        self.assertTrue(self.act("side", do="start", by_ip=True, ip=THEIRS)["ok"])
        self.until(lambda: self.run_["code"], "the code")
        self.siboot.cancel_task()
        self.assertEqual((self.run_["app"], self.run_["code"], self.siboot.snapshot()["task"]), ("", None, None))
        # What the cancelled run brings late isn't kept, and its details can't be cleared under it.
        self.assertEqual(self.act("side", do="clear")["message"], app_mod.BUSY)
        going.set()
        self.until(lambda: not self.siboot.busy(), "the thread's end")
        self.assertFalse(self.siboot.snapshot()["side"]["paired"])
        self.assertEqual((self.run_["app"], self.opened), ("", []))

    def test_cancelling_their_sign_in(self):
        self.assertTrue(self.act("side", do="start", by_ip=True, ip=THEIRS)["ok"])
        q = self.until(lambda: self.siboot.snapshot()["question"], "the sign-in")
        self.siboot.answer(q["id"], None)
        self.ended()
        self.assertEqual((self.run_["error"], self.states()["signin"]), ("Sign-in cancelled.", "pending"))

    def test_clear(self):
        self.install_error = install.InstallError("no")
        self.go()
        folder = state.path(self.siboot.side.home)
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(self.act("side", do="clear"), {"ok": True, "message": "Cleared."})
        self.nothing_kept()
        self.assertFalse(os.path.exists(folder))
        self.assertEqual((self.run_["app"], self.siboot.snapshot()["task"]), ("", None))

    def test_a_sign_in_left_by_a_closed_siboot_goes(self):
        os.makedirs(state.path(os.path.join(sidebyside.FOLDER, "ab12")))
        with open(state.path(os.path.join(sidebyside.FOLDER, "ab12", "key.pem")), "w") as f:
            f.write("x")
        sidebyside.sweep()
        self.assertFalse(os.path.exists(state.path(sidebyside.FOLDER)))
        sidebyside.sweep()

    def test_the_page(self):
        self.assertEqual(self.act("side", do="look"), {"wifi": True, "here": "192.168.1.20", "ok": True})
        self.act("side", do="choose", app="altstore", channel="nightly", by_ip=False, own_account=True, ip=" 10.0.0.2 ")
        s = self.siboot.snapshot()["side"]
        self.assertEqual([s[k] for k in ("app", "channel", "by_ip", "own_account", "ip")],
                         ["altstore", "nightly", False, True, "10.0.0.2"])
        self.act("side", do="choose", app="madeira", channel="beta", by_ip="yes")
        self.assertEqual(self.siboot.snapshot()["side"]["app"], "altstore")
        self.assertEqual(app_mod.App().side.build, "altstore", "remembered")

    def test_an_ipa_of_ones_own(self):
        path = state.path("Custom.ipa")
        open(path, "wb").close()
        custom = {"name": "Game", "version": "1", "bundle_id": "com.game", "path": path, "size": 0, "recognized": None,
                  "minimum_os": "26.4"}
        with self.siboot.lock:
            self.siboot.i["custom"] = custom
        self.assertEqual(self.go(sign_in=None, app="custom")["error"], "Game needs iOS 26.4 or later. Their iPhone runs iOS 26.3.")
        custom["minimum_os"] = ""
        self.go(app="custom")
        self.assertEqual([s["key"] for s in self.run_["steps"]], ["pair", "signin", "download", "sign", "install"])
        self.assertEqual((self.handed, self.run_["done"]["steps"][-1]), ([], "Open App."))


if __name__ == "__main__":
    unittest.main()
