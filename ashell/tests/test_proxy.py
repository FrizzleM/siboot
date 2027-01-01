"""The proxy of Settings: its address, a whole request and a WebSocket through
an HTTP and a SOCKS5 one (played here), what's wrong with one, and that nothing
changes before the internet was reached through it.

    python3 -I tests/test_proxy.py"""

import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import rmtree  # noqa: E402
from siboot import app as app_mod, http, mobiledata, state, web  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        rmtree(state.home())

    def server(self, *answers):
        """(port, the heads it got): a server that gives each connection its
        own answer once it has read a head, and closes it."""
        listener, heads = socket.create_server(("127.0.0.1", 0)), []
        self.addCleanup(listener.close)

        def serve():
            for answer in answers:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn, conn.makefile("rb") as f:
                    heads.append(b"".join(iter(f.readline, b"\r\n")).decode())
                    conn.sendall(answer)
        threading.Thread(target=serve, daemon=True).start()
        return listener.getsockname()[1], heads


class Address(Case):
    def test_an_address(self):
        for text, parts in (("192.168.1.5:7890", ("http", "192.168.1.5", 7890, None, None)),
                            ("http://me:p%40ss@host.example:1/", ("http", "host.example", 1, "me", "p@ss")),
                            ("socks5h://[::1]", ("socks5", "::1", 1080, None, None))):
            self.assertEqual(http.proxy_address(text), parts)
        for bad in ("", "socks4://127.0.0.1:1", "https://host:1", "host:port", "http://", "a b:1", "host:1/path", "host:1?x",
                    "socks5://%s:x@host" % ("u" * 256)):
            with self.assertRaises(ValueError, msg=bad):
                http.proxy_address(bad)

    def test_what_is_typed(self):
        for typed, address in ((("http", " 10.0.0.2:8080 ", "", ""), "http://10.0.0.2:8080"),
                               (("socks5", "10.0.0.2:1080", "me", "p:w@"), "socks5://me:p%3Aw%40@10.0.0.2:1080"),
                               (("http", "socks5://you:pw@[fd00::1]:9", "", ""), "socks5://you:pw@[fd00::1]:9")):
            self.assertEqual(http.proxy_typed(*typed), address)
        for bad in ("", "12345678", "10.0.0.2", "https://10.0.0.2:8080", "10.0.0.2:x"):
            with self.assertRaises(ValueError, msg=bad):
                http.proxy_typed("http", bad, "", "")
        # Typed again without its password, which the page never gets.
        state.save_settings({"proxy": "socks5://me:s3cret@10.0.0.2:1080"})
        self.assertEqual(http.proxy_typed("socks5", "10.0.0.2:1080", "me", ""), "socks5://me:s3cret@10.0.0.2:1080")
        self.assertEqual(http.proxy_typed("socks5", "10.0.0.2:1080", "me", "new"), "socks5://me:new@10.0.0.2:1080")
        for other in (("http", "10.0.0.2:1080", "me", ""), ("socks5", "10.0.0.3:1080", "me", ""), ("socks5", "10.0.0.2:1080", "you", "")):
            self.assertNotIn("s3cret", http.proxy_typed(*other))

    def test_which_one_is_used(self):
        with mock.patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:1"}):
            self.assertEqual(http.proxy_for("https", "a.example"), ("http", "127.0.0.1", 1, None, None))
            state.save_settings({"proxy": "socks5://10.0.0.2:1080", "proxy_on": True})
            self.assertEqual(http.proxy_for("https", "a.example"), ("socks5", "10.0.0.2", 1080, None, None))
            for here in ("127.0.0.1", "localhost", "::1"):
                self.assertIsNone(http.proxy_for("http", here), "siboot itself is asked straight")
            state.save_settings({"proxy_on": False})
            self.assertEqual(http.proxy_for("https", "a.example")[1], "127.0.0.1")
        self.assertIsNone(http.proxy_for("https", "a.example"))
        with mock.patch.dict(os.environ, {"all_proxy": "socks4://127.0.0.1:2"}):
            with self.assertRaises(http.ProxyError):
                http.proxy_for("https", "a.example")


class Through(Case):
    def test_whole_requests(self):
        """The server's name is left to the proxy; a SOCKS5 one takes a password too."""
        listener, asked = socket.create_server(("127.0.0.1", 0)), []
        self.addCleanup(listener.close)

        def serve():
            for kind in ("http", "socks", "socks+password", "socks refused"):
                conn, _ = listener.accept()
                with conn, conn.makefile("rb") as f:
                    head = lambda: b"".join(iter(f.readline, b"\r\n"))
                    if kind == "http":
                        asked.append(head().split(b"\r\n")[0])
                        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    else:
                        asked.append(f.read(2 + f.peek(2)[1]))
                        if kind == "socks":
                            conn.sendall(b"\5\0")
                        else:
                            conn.sendall(b"\5\2")
                            asked.append(f.read(len(b"\1\2me\3p:w")))
                            conn.sendall(b"\1\0")
                        asked.append(f.read(5 + len("source.example") + 2))
                        if kind == "socks refused":
                            conn.sendall(b"\5\4\0\1" + bytes(6))
                            continue
                        conn.sendall(b"\5\0\0\3\3abc" + bytes(2))
                    asked.append(head().split(b"\r\n")[0])
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nhi")
        threading.Thread(target=serve, daemon=True).start()
        at, c = "127.0.0.1:%d" % listener.getsockname()[1], http.Client(timeout=5)
        to, get = b"\5\1\0\3\x0esource.example\0\x50", b"GET /a HTTP/1.1"
        for proxy in (at, "socks5://" + at, "socks5://me:p%3Aw@" + at):
            state.save_settings({"proxy": proxy, "proxy_on": True})
            self.assertEqual(c.get("http://source.example/a").read(), b"hi")
        with self.assertRaisesRegex(http.HttpError, "the proxy doesn't get through to it: host unreachable"):
            c.get("http://source.example/a")
        login = [b"\5\2\0\2", b"\1\2me\3p:w", to]
        self.assertEqual(asked, [b"CONNECT source.example:80 HTTP/1.1", get, b"\5\1\0", to, get] + login + [get] + login)

    def test_its_password_and_a_websocket(self):
        port, heads = self.server(*[b"HTTP/1.1 407 No\r\n\r\n"] * 2)
        state.save_settings({"proxy": "me:pw@127.0.0.1:%d" % port, "proxy_on": True})
        for ask in (lambda: http.Client(timeout=5).get("https://source.example/"), lambda: http.websocket("wss://source.example/", 5)):
            with self.assertRaisesRegex(http.ProxyError, "refused the user name or password") as e:
                ask()
            self.assertNotIn("pw", str(e.exception))
        for head in heads:
            self.assertTrue(head.startswith("CONNECT source.example:443 "))
            self.assertIn("Proxy-Authorization: Basic bWU6cHc=\r\n", head)

    def test_a_kept_connection_goes_with_its_proxy(self):
        """One made without the proxy isn't used again once it's on."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        taken = []

        def serve(conn):
            with conn, conn.makefile("rb") as f:
                while f.readline().strip():
                    for _ in iter(f.readline, b"\r\n"):
                        pass
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")

        def accept():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                taken.append(conn)
                threading.Thread(target=serve, args=(conn,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        port, c = listener.getsockname()[1], http.Client(timeout=5)
        real = socket.create_connection
        with mock.patch.object(http.socket, "create_connection",
                               lambda where, timeout=None: real(("127.0.0.1", port), timeout)):
            for _ in range(2):
                self.assertEqual(c.get("http://source.example/").read(), b"hi")
            self.assertEqual(len(taken), 1, "kept")
            state.save_settings({"proxy": "10.0.0.2:%d" % port, "proxy_on": True})
            # The stand-in answers CONNECT with a body too, so only that a new one was made counts.
            try:
                c.get("http://source.example/")
            except http.HttpError:
                pass
            self.assertEqual(len(taken), 2)

    def test_whether_mobile_data_is_back(self):
        closed = socket.create_server(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        state.save_settings({"proxy": "127.0.0.1:%d" % port, "proxy_on": True})
        self.assertFalse(mobiledata.internet(.5))
        port, heads = self.server(b"HTTP/1.1 200 OK\r\n\r\n")
        state.save_settings({"proxy": "127.0.0.1:%d" % port})
        self.assertTrue(mobiledata.internet(2))


class Tried(Case):
    """Before it's kept: only a TLS answer from the real server counts."""

    def test_what_is_wrong(self):
        for answer, why in ((b"HTTP/1.1 407 Who\r\n\r\n", http.USER), (b"HTTP/1.1 404 Not Found\r\n\r\n", http.OTHER),
                            (b"HTTP/1.1 502 Bad\r\n\r\n", http.CLOSED), (b"", http.OTHER), (b"SSH-2.0-x\r\n\r\n", http.OTHER),
                            (b"HTTP/1.1 200 OK\r\n\r\nnot TLS", http.CLOSED)):
            port, heads = self.server(answer, answer)
            with self.assertRaises(http.ProxyError) as e:
                http.try_proxy("http://127.0.0.1:%d" % port, 5)
            self.assertEqual(e.exception.why, why, answer)
            self.assertEqual(sorted(h.split()[1] for h in heads), ["gsa.apple.com:443", "raw.githubusercontent.com:443"])
        silent = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        with self.assertRaises(http.ProxyError) as e:
            http.try_proxy("socks5://127.0.0.1:%d" % silent.getsockname()[1], .3)
        self.assertEqual(e.exception.why, http.LATE)

    def test_only_the_real_server_counts(self):
        """A certificate that isn't trusted is no connection; one server of the two is enough, and which one is told."""
        d = os.path.join(state.home(), "tls")
        os.makedirs(d)
        key, cert = os.path.join(d, "k.pem"), os.path.join(d, "c.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=Test", "-days", "1", "-addext",
                        "subjectAltName=" + ",".join("DNS:" + h for h in http.TRIED), "-keyout", key, "-out", cert],
                       check=True, capture_output=True)
        serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        serving.load_cert_chain(cert, key)
        trusting = ssl.create_default_context(cafile=cert)
        listener, reachable = socket.create_server(("127.0.0.1", 0)), {"gsa.apple.com", "raw.githubusercontent.com"}
        self.addCleanup(listener.close)

        def serve(conn):
            with conn:
                head = b""
                while not head.endswith(b"\r\n\r\n"):
                    head += conn.recv(1)
                if head.split()[1].decode().split(":")[0] not in reachable:
                    return conn.sendall(b"HTTP/1.1 502 Bad\r\n\r\n")
                conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                try:
                    serving.wrap_socket(conn, server_side=True).recv(1)
                except (OSError, ValueError):
                    pass

        def accept():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=serve, args=(conn,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        address = "127.0.0.1:%d" % listener.getsockname()[1]
        with self.assertRaises(http.ProxyError) as e:
            http.try_proxy(address, 5)
        self.assertEqual(e.exception.why, http.CLOSED)
        with mock.patch.object(http, "tls_context", lambda: trusting):
            self.assertEqual(http.try_proxy(address, 5), [True, True])
            reachable.discard("raw.githubusercontent.com")
            self.assertEqual(http.try_proxy(address, 5), [False, True])


class InSettings(Case):
    def setUp(self):
        super().setUp()
        self.siboot = app_mod.App()
        self.siboot.refresh_catalog = lambda said=None: None

    def act(self, action, **args):
        """The answer, and how the task it started ended."""
        got = web.action(self.siboot, dict(args, action=action), None)
        end = time.monotonic() + 8
        while time.monotonic() < end and self.siboot.busy_lock.locked():
            time.sleep(.01)
        task = self.siboot.snapshot()["task"] or {}
        return got["ok"], got.get("message") or task.get("error") or task.get("result")

    def kept(self):
        s = state.settings()
        return s["proxy"], s["proxy_on"]

    def test_it_is_kept_once_it_connects(self):
        with mock.patch.object(http, "try_proxy", return_value=[True, True]) as tried:
            self.assertEqual(self.act("proxy", kind="socks5", server="10.0.0.2:1080", user="me", password="s3cret"),
                             (True, "The proxy is connected."))
            tried.assert_called_once_with("socks5://me:s3cret@10.0.0.2:1080")
            self.assertEqual(self.kept(), ("socks5://me:s3cret@10.0.0.2:1080", True))
            s = self.siboot.snapshot()
            self.assertEqual(s["proxy"], {"on": True, "kind": "socks5", "server": "10.0.0.2:1080", "user": "me"})
            self.assertNotIn("s3cret", repr(s), "the page never gets the password")
            self.act("proxy_use", on=False)
            self.assertEqual(self.kept(), ("socks5://me:s3cret@10.0.0.2:1080", False))
            for (github, apple), missing in (((False, True), "GitHub"), ((True, False), "Apple")):
                tried.return_value = [github, apple]
                self.assertEqual(self.act("proxy_use", on=True)[1],
                                 "The proxy is connected, but %s doesn't answer through it." % missing)
                self.assertTrue(self.kept()[1])
        ok, said = self.act("proxy", kind="http", server="10.0.0.2", user="", password="")
        self.assertEqual((ok, said), (False, "Enter the proxy's address and port, such as 192.168.1.5:7890."))
        # The settings of the page can't set one that was never tried.
        self.act("settings", settings={"proxy": "http://evil.example:1", "proxy_on": True, "sounds": False})
        self.assertEqual((self.kept()[0], state.settings()["sounds"]), ("socks5://me:s3cret@10.0.0.2:1080", False))
        self.act("proxy_use", forget=True)
        self.assertEqual((self.kept(), self.siboot.snapshot()["proxy"]), (("", False), None))

    def test_one_that_does_not_connect_changes_nothing(self):
        state.save_settings({"proxy": "socks5://10.0.0.2:1080"})
        for why, said in ((http.GONE, "The proxy can't be reached. Check its address and port."),
                          (http.OTHER, "That isn't a proxy of this kind."),
                          (http.USER, "The proxy refused the user name or password."),
                          (http.CLOSED, "The proxy answers, but the internet can't be reached through it."),
                          (http.LATE, "The proxy didn't answer in time.")):
            with mock.patch.object(http, "try_proxy", side_effect=http.ProxyError(why, "x")):
                self.assertEqual(self.act("proxy", kind="http", server="10.0.0.9:1")[1], said)
        self.assertEqual(self.kept(), ("socks5://10.0.0.2:1080", False))

    def test_a_saved_address_that_is_none(self):
        """As one written by hand: the page opens, and it can be removed."""
        state.save_settings({"proxy": "ftp://what", "proxy_on": True})
        self.assertIsNone(self.siboot.snapshot()["proxy"])


if __name__ == "__main__":
    unittest.main()
