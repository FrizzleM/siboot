"""The way to this iPhone with no VPN (a pairing file with a lockdown record,
on Wi-Fi or Personal Hotspot): which of its addresses are used, the tunnel
over the real socket (an IPv6 one bound to lo0) against a stand-in lockdownd,
what gives up when, and what the app dials first, falls back to and asks
for."""

import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402  (a scratch SIBOOT_HOME)
from siboot import app as app_mod, catalog, handoff, install, main  # noqa: E402
from siboot.apple import gsa, portal  # noqa: E402
from siboot.device import lockdown, services, session  # noqa: E402
from siboot.pairing import flow, identity, netinfo  # noqa: E402
from test_import import KEYS, RSD_PORT, UDID, Keys, MockLockdownd, first_packet  # noqa: E402

DARWIN = sys.platform == "darwin"

LO = "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\n"
EN0 = ("en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
       "\tinet6 fe80::1c2:3ff:fe4a:5b6c%en0 prefixlen 64 secured scopeid 0xc\n"
       "\tinet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255\n")
EN0_V6 = ("en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
          "\tinet6 fe80::1c2:3ff:fe4a:5b6c%en0 prefixlen 64 secured scopeid 0xc\n"
          "\tinet6 2607:fb90:1234:5678::9 prefixlen 64 autoconf secured\n")
EN2 = ("en2: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
       "\tinet 192.168.7.4 netmask 0xffffff00 broadcast 192.168.7.255\n")
EN5_LINK_LOCAL = ("en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
                  "\tinet6 fd12:3456:789a::1 prefixlen 64\n"
                  "\tinet 169.254.10.9 netmask 0xffff0000 broadcast 169.254.255.255\n")
HOTSPOT = ("bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
           "\tinet 172.20.10.1 netmask 0xfffffff0 broadcast 172.20.10.15\n")
CELL = "pdp_ip0: flags=8011<UP,POINTOPOINT,MULTICAST> mtu 1450\n\tinet 10.20.30.40 --> 10.20.30.40 netmask 0xffffffff\n"
WIREGUARD = "utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1420\n\tinet 10.7.0.10 --> 10.7.0.10 netmask 0xffffffff\n"
AP = "ap1: flags=8843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n\tinet 192.168.2.1 netmask 0xffffff00\n"


class Addresses(unittest.TestCase):
    def test_wifi_first_then_the_hotspot(self):
        self.assertEqual(netinfo.direct_of(LO + HOTSPOT + EN2 + CELL + WIREGUARD + EN0),
                         [("en0", "192.168.1.20"), ("en2", "192.168.7.4"), ("bridge100", "172.20.10.1")])

    def test_what_lockdownd_turns_down_is_left_out(self):
        self.assertEqual(netinfo.direct_of(LO + CELL + WIREGUARD + EN5_LINK_LOCAL + AP + EN0_V6), [])

    def test_the_hotspot_alone_on_mobile_data(self):
        self.assertEqual(netinfo.direct_of(LO + CELL + HOTSPOT), [("bridge100", "172.20.10.1")])
        links = netinfo.links_of(LO + CELL + HOTSPOT)
        self.assertEqual((links.wifi, links.mobile, links.hotspot), (False, True, True))
        self.assertEqual(links.summary(), "Wi-Fi off, mobile data on, Personal Hotspot on")
        self.assertEqual([netinfo.network_name(i) for i in ("en0", "en2", "bridge100")],
                         ["Wi-Fi", "Wi-Fi", "Personal Hotspot"])

    def test_a_wifi_that_gives_only_ipv6(self):
        self.assertTrue(netinfo.links_of(LO + EN0_V6).wifi)
        # Link-local alone needs no network, and iOS has fd… addresses of its own on other interfaces.
        self.assertFalse(netinfo.links_of(LO + EN5_LINK_LOCAL).wifi)
        with mock.patch.object(netinfo, "run_ifconfig", lambda: (LO + EN0_V6, "test")):
            info = netinfo.discover()
        self.assertIsNone(info["wifi"])
        self.assertEqual((info["wifi6"]["iface"], info["wifi6"]["addrs"]), ("en0", ["2607:fb90:1234:5678::9"]))
        self.assertEqual(info["v6"], "fe80::1c2:3ff:fe4a:5b6c")
        for address, want in (("2001:db8::1", True), ("fd00::1", True), ("fe80::1", False), ("::1", False),
                              ("192.168.1.1", False), ("nonsense", False)):
            self.assertIs(netinfo.routable6(address), want, address)

    def test_without_ifconfig_the_systems_own_address(self):
        with mock.patch.object(netinfo, "run_ifconfig", lambda: ("", "no output")):
            for route, want in (("192.168.1.20", [("?", "192.168.1.20")]), ("10.7.0.10", []), (None, [])):
                with mock.patch.object(netinfo, "route_address", lambda: route):
                    self.assertEqual(netinfo.direct_addresses(), want)

    def test_lockdownds_port_at_each(self):
        with mock.patch.dict(os.environ), mock.patch.object(netinfo, "direct_addresses",
                                                            lambda: [("en0", "192.168.1.20")]):
            self.assertEqual(session.direct_endpoints(), [], "the tests' own setting: none")
            del os.environ["SIBOOT_DIRECT"]
            self.assertEqual(session.direct_endpoints(), [("en0", "192.168.1.20", 62078)])
            os.environ["SIBOOT_DEVICE"] = "127.0.0.1:1"
            self.assertEqual(session.direct_endpoints(), [], "a stand-in iPhone is reached its own way")
            os.environ["SIBOOT_DIRECT"] = "127.0.0.1:99"
            self.assertEqual(session.direct_endpoints(), [("lo0", "127.0.0.1", 99)])


class Memory(unittest.TestCase):
    def tearDown(self):
        session.direct_ended(True)

    def test_a_failure_counts_only_where_it_happened(self):
        wifi = [session.DirectAt("en0", "192.168.1.20", 62078)]
        both = wifi + [session.DirectAt("bridge100", "172.20.10.1", 62078)]
        self.assertFalse(session.direct_failed(wifi))
        session.direct_ended(False, wifi)
        self.assertTrue(session.direct_failed(list(wifi)))
        self.assertFalse(session.direct_failed(both), "the hotspot came on: a fresh start")
        self.assertFalse(session.direct_failed([]))
        session.direct_ended(True, wifi)
        self.assertFalse(session.direct_failed(wifi))

    def test_which_files_need_no_vpn(self):
        host = identity.HostIdentity.generate()
        lockdown_only = identity.PairingRecord(None, identity.Peer(), lockdown=KEYS.record())
        remote_only = identity.PairingRecord(host, identity.Peer())
        both = identity.PairingRecord(host, identity.Peer(), lockdown=KEYS.record())
        with mock.patch.dict(os.environ, SIBOOT_IOS="27.3"):
            self.assertEqual([flow.opens_directly(r) for r in (lockdown_only, remote_only, both, None)],
                             [True, False, True, False])
            self.assertEqual([flow.backup_opens(r) for r in (lockdown_only, remote_only, both)], [False, True, True])
        with mock.patch.dict(os.environ, SIBOOT_IOS="26.3"):
            self.assertTrue(flow.opens_directly(None), "a file is to be imported: nothing is asked for before it's known")
            self.assertTrue(flow.backup_opens(lockdown_only))


@unittest.skipUnless(DARWIN, "IPV6_BOUND_IF is Darwin's")
class DirectTunnel(unittest.TestCase):
    """Over the real socket, to 127.0.0.1 in place of a Wi-Fi address."""

    def setUp(self):
        self.mocks = []

    def tearDown(self):
        for d in self.mocks:
            d.stop()

    def lockdownd(self, keys=KEYS, **kw):
        d = MockLockdownd(keys, **kw)
        d.start()
        self.mocks.append(d)
        return d

    @staticmethod
    def record():
        return identity.PairingRecord(None, identity.Peer(udid=UDID), lockdown=KEYS.record(), imported="p.plist")

    @staticmethod
    def at(port):
        return session.DirectAt("en0", "127.0.0.1", port)

    def test_the_socket(self):
        listener = socket.create_server(("127.0.0.1", 0))
        s = lockdown.direct_socket("127.0.0.1", listener.getsockname()[1])
        taken, peer = listener.accept()
        try:
            self.assertEqual(peer[0], "127.0.0.1", "the iPhone's own address is what lockdownd sees")
            self.assertEqual(s.family, socket.AF_INET6)
            self.assertEqual(s.getsockopt(socket.IPPROTO_IPV6, lockdown.IPV6_BOUND_IF), socket.if_nametoindex("lo0"))
        finally:
            s.close()
            taken.close()
            listener.close()

    def test_the_tunnel(self):
        d = self.lockdownd()
        t = session.Tunnel(self.record(), self.at(d.port))
        try:
            self.assertEqual((t.route, t.rsd_port), ("direct", RSD_PORT))
            self.assertIsNotNone(first_packet(t, d))
            self.assertEqual(d.errors, [])
            self.assertEqual(d.started, [lockdown.HEARTBEAT, lockdown.CORE_DEVICE_PROXY], "the heartbeat first")
            self.assertEqual(list(lockdown._beats), [("direct", KEYS.host_id)])
            t.settled()
            self.assertEqual(t.limit.kept, [], "nothing of the setup's stays open beside the tunnel")
        finally:
            t.close()
        self.assertEqual(lockdown._beats, {})

    def test_closing_it_ends_its_connection(self):
        d = self.lockdownd()
        t = session.Tunnel(self.record(), self.at(d.port))
        t.close()
        for _ in range(60):
            if not any(th.name in ("tunnel-in", "tunnel-out") for th in threading.enumerate()):
                break
            time.sleep(0.05)
        self.assertFalse([th.name for th in threading.enumerate() if th.name.startswith("tunnel-")])

    def test_a_record_lockdownd_does_not_know(self):
        d = self.lockdownd(Keys())
        with self.assertRaises(session.NotPaired):
            session.Tunnel(self.record(), self.at(d.port))

    def test_hung_up_on_says_nothing_of_loopback(self):
        # Reported on Personal Hotspot with iOS 27.2 (ldprobe#1).
        d = self.lockdownd(hang_up=True)
        with self.assertRaises(session.OpenError) as e:
            session.Tunnel(self.record(), self.at(d.port))
        self.assertNotIsInstance(e.exception, session.LockdownClosed)
        self.assertIn("hung up", str(e.exception))

    def test_nothing_there(self):
        s = socket.create_server(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(session.OpenError) as e:
            session.Tunnel(self.record(), self.at(port))
        self.assertIn("refused", str(e.exception))

    def test_one_that_never_answers_is_hung_up_on(self):
        silent = socket.create_server(("127.0.0.1", 0))
        try:
            limited = lambda seconds=None: lockdown_limit(0.4)
            lockdown_limit = lockdown.Limit
            with mock.patch.object(lockdown, "Limit", limited):
                started = time.monotonic()
                with self.assertRaises(session.OpenError) as e:
                    session.Tunnel(self.record(), self.at(silent.getsockname()[1]))
            self.assertLess(time.monotonic() - started, 3)
            self.assertIn("no tunnel within 0 s", str(e.exception))
        finally:
            silent.close()

    def test_the_limit(self):
        a, b = socket.socketpair()
        c, d = socket.socketpair()
        limit = lockdown.Limit(0.2)
        limit.add(a)
        a.settimeout(3)
        self.assertEqual(a.recv(1), b"", "shut down once the time is up")
        limit.add(c)
        c.settimeout(3)
        self.assertEqual(c.recv(1), b"", "one added after that too")
        limit.end()
        self.assertTrue(limit.over)
        done = lockdown.Limit(0.2)
        e, f = socket.socketpair()
        done.add(e)
        done.end()
        time.sleep(0.4)
        f.sendall(b"x")
        e.settimeout(1)
        self.assertEqual(e.recv(1), b"x", "ended in time: the connection goes on")
        self.assertFalse(done.over)
        for s in (a, b, c, d, e, f):
            s.close()


WIFI, OTHER_WIFI = LO + EN0, LO + EN0.replace("192.168.1.", "10.0.0.")
MOBILE, MOBILE_HOTSPOT = LO + CELL, LO + CELL + HOTSPOT
AT_WIFI = session.DirectAt("en0", "192.168.1.20", 62078)
AT_OTHER = session.DirectAt("en0", "10.0.0.20", 62078)
AT_HOTSPOT = session.DirectAt("bridge100", "172.20.10.1", 62078)
LOOPBACK_AT = session.LockdownAt("10.7.0.1", 62078)
REMOTE_AT = ("10.7.0.1", 49152)


class Dialled:
    """A tunnel stood in for: open until it's closed."""
    udid, services = UDID, {}

    def __init__(self, where):
        self.where, self.alive, self.properties = where, True, {}

    def close(self):
        self.alive = False


class Way(unittest.TestCase):
    """What the app dials with a pairing file that needs no VPN, on an iPhone
    whose network is ifconfig's text (`net`), its loopback `up` or not, and
    whose tunnels open unless their address is in `fails`."""

    def setUp(self):
        self.stack, self.env = [], {k: os.environ.pop(k, None) for k in ("SIBOOT_DIRECT", "SIBOOT_IOS")}
        os.environ["SIBOOT_IOS"] = "27.3"
        self.net, self.up, self.fails, self.dials, self.lines = WIFI, False, {}, [], []
        self.patch(netinfo, "run_ifconfig", lambda: (self.net, "test"))
        self.patch(session, "vpn_up", lambda tries=2, quiet=False: self.up)
        self.patch(session, "loopback_kind", lambda: session.WIREGUARD)
        self.patch(session, "endpoint", lambda progress=None: REMOTE_AT)
        self.patch(services, "device_values", lambda s: {"DeviceName": "Tom's iPhone", "ProductVersion": "27.3"})
        self.patch(app_mod, "log", self.lines.append)

        def developer_mode(s):
            if not s.alive:
                raise OSError("the tunnel closed")
            return True

        def dial(record, where):
            self.dials.append(where)
            if where in self.fails:
                raise self.fails[where]
            return Dialled(where)

        self.patch(services, "developer_mode", developer_mode)
        self.patch(session, "Session", dial)
        host = identity.HostIdentity.generate()
        self.lockdown_only = identity.PairingRecord(None, identity.Peer(udid=UDID), lockdown=KEYS.record(),
                                                    imported="iPhone.plist")
        self.both = identity.PairingRecord(host, identity.Peer(udid=UDID), lockdown=KEYS.record(),
                                           imported="iLoader.plist")
        self.record = self.both
        self.patch(flow, "load_record", lambda: self.record)
        session.direct_ended(True)

    def patch(self, owner, name, value):
        p = mock.patch.object(owner, name, value)
        p.start()
        self.stack.append(p)

    def tearDown(self):
        for p in reversed(self.stack):
            p.stop()
        for k, v in self.env.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        session.direct_ended(True)

    def start(self, job=lambda a: a.device_for_tool() and "read", app=None, quiet=False):
        self.app = app or app_mod.App()
        self.assertTrue(self.app.spawn_task("apps", "Reading the iPhone", job, quiet=quiet))
        return self.app

    def until(self, cond, what):
        for _ in range(200):
            v = cond(self.app.snapshot())
            if v:
                return v
            time.sleep(0.02)
        self.fail("timed out: %s; %s" % (what, self.app.snapshot()["question"]))

    def ended(self):
        self.until(lambda s: not self.app.busy(), "the task's end")
        return self.app.snapshot()["task"]

    def question(self, **want):
        return self.until(lambda s: s["question"] if s["question"] and all(
            s["question"].get(k) == v for k, v in want.items()) else None, "a question: %s" % want)

    # ------------------------------------------------------------ the order

    def test_with_no_vpn_first_loopback_on_or_not(self):
        self.up = True
        self.start()
        self.assertEqual(self.ended()["result"], "read")
        self.assertEqual(self.dials, [AT_WIFI])
        d = self.app.snapshot()["device"]
        self.assertEqual((d["reach"], d["direct"], d["backup"], d["ios"]), ("direct", True, True, "27.3"))

    def test_the_hotspot_on_mobile_data(self):
        self.net = MOBILE_HOTSPOT
        self.start()
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_HOTSPOT]))

    def test_wifi_then_the_hotspot_then_the_backup(self):
        self.net, self.up = WIFI + HOTSPOT, True
        self.fails = {AT_WIFI: session.OpenError("hung up"), AT_HOTSPOT: session.OpenError("reset")}
        self.start()
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_WIFI, AT_HOTSPOT, REMOTE_AT]))
        d = self.app.snapshot()["device"]
        self.assertEqual((d["reach"], d["via"]), ("backup", "WireGuard"))

    def test_where_it_failed_the_backup_goes_first(self):
        self.up = True
        self.fails = {AT_WIFI: session.OpenError("hung up")}
        app = self.start()
        self.ended()
        app.drop_session()
        self.dials.clear()
        self.start(app=app)
        self.assertEqual((self.ended()["error"], self.dials), ("", [REMOTE_AT]))
        # On another network it's tried again, and what opened is kept.
        app.drop_session()
        self.dials.clear()
        self.net = OTHER_WIFI
        self.start(app=app)
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_OTHER]))
        # The backup on but not opening: the way with no VPN may by now.
        app.drop_session()
        session.direct_ended(False, [AT_OTHER])
        self.fails = {REMOTE_AT: session.OpenError("the listener moved"), LOOPBACK_AT: session.LockdownClosed("x")}
        self.dials.clear()
        self.start(app=app)
        self.assertEqual((self.ended()["error"], self.dials), ("", [REMOTE_AT, LOOPBACK_AT, AT_OTHER]))

    def test_a_self_paired_iphone_goes_through_loopback_alone(self):
        self.record = identity.PairingRecord(identity.HostIdentity.generate(), identity.Peer(udid=UDID))
        self.up = True
        self.start()
        self.assertEqual((self.ended()["error"], self.dials), ("", [REMOTE_AT]))
        self.assertEqual(self.app.snapshot()["device"]["direct"], False)

    def test_a_record_lockdownd_does_not_know(self):
        """Another network wouldn't help: a lockdown-only file says so at once;
        with both records the other one is tried, through Loopback."""
        self.fails = {AT_WIFI: session.NotPaired()}
        self.record = self.lockdown_only
        self.start()
        self.assertEqual(self.ended()["error"], app_mod.IMPORTED_REFUSED % "iPhone.plist")
        self.assertFalse(session.direct_failed([AT_WIFI]))
        self.record, self.up = self.both, True
        self.dials.clear()
        self.start()
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_WIFI, REMOTE_AT]))

    def test_a_stand_in_iphone_is_reached_its_own_way(self):
        with mock.patch.dict(os.environ, SIBOOT_DEVICE="127.0.0.1:1"):
            self.start()
            self.assertEqual((self.ended()["error"], self.dials), ("", [REMOTE_AT]))

    # ------------------------------------------------------------ the popups

    def test_join_wifi_closes_by_itself(self):
        self.net = MOBILE
        self.start()
        q = self.question(kind="connection", stage="network")
        self.assertEqual((q["waiting"], q["backup"]), (app_mod.WAITING_NETWORK, True))
        self.assertEqual(self.app.snapshot()["device"]["reach"], "network")
        self.assertEqual(self.dials, [])
        self.net = MOBILE_HOTSPOT
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_HOTSPOT]))
        self.assertIsNone(self.app.snapshot()["question"])

    def test_couldnt_connect_waits_for_another_network(self):
        self.fails = {AT_WIFI: session.OpenError("hung up")}
        self.start()
        q = self.question(kind="connection", stage="failed")
        self.assertEqual(q["waiting"], app_mod.WAITING_BACKUP)
        self.assertEqual(self.app.snapshot()["device"]["reach"], "failed")
        self.net = LO            # Wi-Fi turned off, for the hotspot
        self.question(kind="connection", waiting=app_mod.WAITING_NETWORK)
        self.net = MOBILE_HOTSPOT
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_WIFI, AT_HOTSPOT]))
        self.assertEqual(self.app.snapshot()["device"]["reach"], "direct")

    def test_the_hotspot_turned_on_beside_wifi_is_dialled_first(self):
        self.fails = {AT_WIFI: session.OpenError("hung up")}
        self.start()
        self.question(stage="failed")
        self.net = WIFI + HOTSPOT
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_WIFI, AT_HOTSPOT]))

    def test_the_backup_turned_on_under_the_popup(self):
        self.fails = {AT_WIFI: session.OpenError("hung up")}
        self.start()
        self.question(stage="failed")
        self.up = True
        self.assertEqual((self.ended()["error"], self.dials), ("", [AT_WIFI, REMOTE_AT]))

    def test_try_again_and_cancel(self):
        self.fails = {AT_WIFI: session.OpenError("hung up")}
        self.record = self.lockdown_only
        self.start()
        q = self.question(stage="failed")
        self.assertEqual((q["backup"], q["waiting"]), (False, app_mod.WAITING_OTHER),
                         "the loopback doesn't open with it on this iOS")
        self.assertTrue(self.app.answer(q["id"], app_mod.AGAIN))
        again = self.until(lambda s: s["question"] if s["question"] and s["question"]["id"] != q["id"] else None,
                           "the popup again")
        self.assertEqual(self.dials, [AT_WIFI, AT_WIFI])
        # The loopback coming on changes nothing for this file.
        self.up = True
        time.sleep(0.9)
        self.assertEqual(self.app.snapshot()["question"]["id"], again["id"])
        self.app.answer(again["id"], None)
        self.assertEqual(self.ended()["error"], "Cancelled.")

    def test_a_wifi_with_no_ipv4_address_leaves_the_backup(self):
        self.net = LO + EN0_V6
        self.start()
        q = self.question(stage="failed")
        self.assertTrue(q["backup"])
        self.up = True
        self.assertEqual((self.ended()["error"], self.dials), ("", [REMOTE_AT]))

    def test_nothing_to_answer_on_says_it(self):
        """`siboot refresh` without the page; a page's own load, in the log
        alone."""
        self.net = MOBILE
        app = self.start(quiet=True)
        self.assertIsNone(self.ended())
        self.assertTrue(any(session.NO_NETWORK in line for line in self.lines), self.lines)
        app.headless = True
        self.net, self.fails = WIFI, {AT_WIFI: session.OpenError("hung up")}
        self.start(app=app)
        self.assertEqual(self.ended()["error"], session.NOT_REACHED_BACKUP)
        self.record = self.lockdown_only
        self.start(app=app)
        self.assertEqual(self.ended()["error"], session.NOT_REACHED)

    def test_wireguard_on_mobile_data_is_no_backup(self):
        self.net, self.up = MOBILE + WIREGUARD, True
        self.start()
        self.question(stage="network")
        self.app.cancel_task()
        self.ended()
        self.assertEqual(self.dials, [])

    def test_mobile_data_mode_says_the_hotspot_is_simpler(self):
        self.net, self.up = MOBILE, True
        self.patch(session, "loopback_kind", lambda: session.LOCALDEVVPN)
        self.start()
        q = self.question(kind="mobile", stage="offer")
        self.assertIn("Personal Hotspot is simpler", q["tip"])
        self.assertEqual(q["other"], "Use Wi-Fi or Hotspot Instead")
        self.app.answer(q["id"], False)
        self.assertEqual(self.ended()["error"], "Cancelled.")
        # The hotspot is on and didn't do: Wi-Fi only.
        self.net, self.fails = MOBILE_HOTSPOT, {AT_HOTSPOT: session.OpenError("reset")}
        self.start()
        q = self.question(kind="mobile", stage="offer")
        self.assertEqual(q["other"], "Use Wi-Fi Instead")
        self.app.answer(q["id"], False)
        self.ended()

    # ------------------------------------------------------------ the page's look

    def test_reach(self):
        r = app_mod.reach_of
        self.assertEqual([r(True, False, False, True, True), r(True, True, False, True, True),
                          r(True, True, True, True, True), r(False, False, False, False, True),
                          r(False, False, False, True, True), r(False, False, True, False, True)],
                         ["direct", "failed", "backup", "network", "failed", "backup"])
        self.assertEqual([r(False, False, False, True, False), r(False, False, False, False, False),
                          r(False, False, True, True, False)], ["loopback", "network", "backup"])

    def test_the_page_asks_nothing_of_the_loopback_while_ready(self):
        asked = []
        self.patch(session, "vpn_up", lambda tries=2, quiet=False: asked.append(1) or False)
        self.app = app_mod.App()
        self.app.check_network()
        self.until(lambda s: s["device"]["reach"] == "direct", "the look")
        self.assertEqual((asked, self.app.snapshot()["device"]["vpn"]), ([], None))
        # Its own steps are open: it's asked.
        self.app.check_network(backup=True)
        self.until(lambda s: s["device"]["vpn"] is False, "the loopback asked")
        self.assertEqual(self.app.snapshot()["device"]["reach"], "direct")
        self.net = LO
        self.app.check_network()
        self.until(lambda s: s["device"]["reach"] == "network", "off Wi-Fi")

    # ------------------------------------------------------------ an install

    def install(self):
        ipa = os.path.join(os.environ["SIBOOT_HOME"], "x.ipa")
        with open(ipa, "wb") as f:
            f.write(b"PK")
        self.on = []
        for owner, name, value in (
                (app_mod.App, "apple", lambda a, account=None: (None, gsa.Account())),
                (app_mod.App, "team", lambda a, apple: portal.Team("TEAM123456", "Test", "", True)),
                (app_mod.App, "sign_in_handoff", lambda a, apple, team, cert: None),
                (app_mod.App, "get_build", lambda a, build, c, ios: (ipa, None)),
                (install, "shared", lambda ctx: install.Shared(portal.DevCert(b"der", None, "SERIAL", "MID"), [])),
                (install, "sign", self.sign),
                (install, "install", lambda s, prepared, status, landed=None: self.on.append(s.where)),
                (handoff, "hand_over", lambda *a: handoff.Handed())):
            self.patch(owner, name, value)
        install.save([])
        self.ipa = ipa
        self.app = app_mod.App()
        self.app.choose_build(catalog.SIDESTORE, catalog.STABLE)
        self.app.start_install()

    meanwhile = None        # what happens to the network while the app is signed

    def sign(self, ctx, sh, ipa, build, rec, kept=None, own=None, entry=None):
        if self.meanwhile:
            self.meanwhile()
        return install.Prepared(
            ipa=ipa, source=ipa, bundle_id="com.SideStore.SideStore.TEAM123456", original_id="com.SideStore.SideStore",
            name="SideStore", version="0.6.2", build=catalog.SIDESTORE, expires=1900000000, cert_serial="SERIAL",
            info={}, executable="Payload/A.app/A", sidestore_executable=None)

    def finished(self):
        self.until(lambda s: not s["run"]["running"] and not self.app.busy(), "the install's end")
        return self.app.snapshot()["run"]

    def steps(self):
        return {x["key"]: x["state"] for x in self.app.snapshot()["run"]["steps"]}

    def test_an_install_with_no_vpn(self):
        self.install()
        run = self.finished()
        self.assertEqual((run["error"], [x["state"] for x in run["steps"]]), ("", ["done"] * 8))
        self.assertEqual((run["steps"][0]["title"], self.dials, self.on), ("Check the connection", [AT_WIFI], [AT_WIFI]))

    def test_an_install_waits_for_a_network(self):
        self.net = MOBILE
        self.install()
        self.question(kind="connection", stage="network")
        self.assertEqual((self.steps()["network"], self.steps()["download"]), ("waiting", "pending"),
                         "nothing downloaded early: no VPN to switch")
        self.net = MOBILE_HOTSPOT
        self.assertEqual(self.finished()["error"], "")

    def test_an_installs_link_waits_too(self):
        self.fails = {AT_WIFI: session.OpenError("hung up")}
        self.install()
        q = self.question(stage="failed")
        self.assertEqual((self.steps()["network"], self.steps()["connect"]), ("done", "waiting"))
        self.app.answer(q["id"], None)
        run = self.finished()
        self.assertEqual((run["error"], self.steps()["connect"]), ("Install cancelled.", "pending"))

    def test_a_tunnel_lost_while_signing_is_opened_again(self):
        def lost():
            self.app.session.close()
            self.net = LO
        self.meanwhile = lost
        self.install()
        self.question(stage="network")
        self.assertEqual(self.steps()["install"], "waiting")
        self.net = OTHER_WIFI
        self.assertEqual((self.finished()["error"], self.dials, self.on), ("", [AT_WIFI, AT_OTHER], [AT_OTHER]))

    def test_no_pairing_file_yet_is_said_before_any_network(self):
        self.record, self.net = None, LO
        os.environ["SIBOOT_IOS"] = "26.1"
        self.install()
        run = self.finished()
        self.assertEqual((run["error"], run["guide"]), (app_mod.NEEDS_PAIRING_FILE % "26.1", app_mod.IMPORT_GUIDE))
        self.assertEqual((self.steps()["network"], self.steps()["pair"]), ("pending", "failed"))

    def test_a_refused_file_isnt_replaced_without_a_word(self):
        """From iOS 27 on siboot could pair the iPhone with itself, but that
        takes a VPN this file doesn't."""
        self.record = self.lockdown_only
        self.fails = {AT_WIFI: session.NotPaired()}
        self.patch(app_mod.App, "pair_now", lambda a: self.fail("paired by itself"))
        self.install()
        run = self.finished()
        self.assertEqual((run["error"], run["guide"]),
                         (app_mod.IMPORTED_REFUSED % "iPhone.plist", app_mod.NEW_FILE_GUIDE))


class Terminal(unittest.TestCase):
    """What siboot says in the window before its page opens."""

    def setUp(self):
        self.ios = os.environ.pop("SIBOOT_IOS", None)

    def tearDown(self):
        os.environ.pop("SIBOOT_IOS", None)
        if self.ios is not None:
            os.environ["SIBOOT_IOS"] = self.ios

    def test_the_checklist_by_ios(self):
        for ios, there, not_there in (("27.3", "2. Loopback: On, on Wi-Fi", "pairing file"),
                                      ("26.1", "2. Wi-Fi, and a pairing file", "Loopback")):
            os.environ["SIBOOT_IOS"] = ios
            lines = main.checklist()
            self.assertIn(there, lines)
            self.assertNotIn(not_there, "\n".join(lines))
            self.assertTrue(all(len(l) <= main.COLUMNS for l in lines), lines)

    def test_local_network_is_asked_for_where_it_is_used(self):
        """Before the first pairing, and with a file that connects to this
        iPhone's own address; not for a pairing the loopback carries."""
        os.environ["SIBOOT_IOS"] = "27.3"
        host = identity.HostIdentity.generate()
        own = identity.PairingRecord(host, identity.Peer(udid=UDID))
        lockdown_only = identity.PairingRecord(None, identity.Peer(udid=UDID), lockdown=KEYS.record(), imported="a.plist")
        for record, answers, asked, said in (
                (None, [True], 1, ""), (own, [], 0, ""), (lockdown_only, [None], 1, ""),
                (None, [False, True], 2, "Pairing needs it: tap Allow"),
                (lockdown_only, [False, False], 2, "Connecting to this iPhone needs it")):
            out, left = [], list(answers)
            with mock.patch.object(flow, "load_record", lambda r=record: r), \
                    mock.patch.object(netinfo, "ask_local_network", lambda: left.pop(0)), \
                    mock.patch.object(main, "say", lambda text="": out.append(text)), \
                    mock.patch.object(main, "read_line", lambda: ""):
                main.local_network_first()
            self.assertEqual(len(answers) - len(left), asked)
            text = " ".join(" ".join(out).split())
            self.assertEqual(bool(text), bool(said), text)
            self.assertIn(said, text)

    def test_the_question_goes_out(self):
        """To this iPhone's address on Wi-Fi, or its link-local one where the
        Wi-Fi runs IPv6 alone; with no network there's nobody to ask."""
        sent = []

        class Sock:
            def __init__(self, family, kind):
                self.family = family

            def sendto(self, data, to):
                sent.append((self.family, to))

            def close(self):
                pass

        with mock.patch.object(netinfo.socket, "socket", Sock), \
                mock.patch.object(netinfo.socket, "if_nametoindex", lambda name: 11), \
                mock.patch.object(netinfo, "route_address", lambda: None):
            for net, answer in ((WIFI, True), (MOBILE, None), (LO + EN0_V6, True)):
                with mock.patch.object(netinfo, "run_ifconfig", lambda net=net: (net, "test")):
                    self.assertIs(netinfo.ask_local_network(), answer)
        self.assertEqual([to[0].split(":")[0] for _, to in sent], ["192.168.1.20", "fe80"])
        self.assertEqual(sent[1][0], socket.AF_INET6)
        self.assertEqual(sent[1][1][3], 11, "on en0")


if __name__ == "__main__":
    unittest.main()
