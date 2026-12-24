"""The lockdown routes, for an imported pairing file that holds a lockdown
record (jitterbugpair, idevice_pair's "Lockdown", iLoader, pymobiledevice3,
idevicepair: pairing/imported.py): this iPhone's own lockdownd, port 62078,
a session in TLS with the record's host certificate, then CoreDeviceProxy,
whose stream carries the same CDTunnel the RemotePairing route opens
(session.py). As SideInstaller's (DeviceConnection.openDirectTunnel,
connectCoreDeviceProxy, LockdownHeartbeat), on jkcoxson/idevice's lockdown,
core_device_proxy and heartbeat (MIT), with pymobiledevice3's TLS settings.

lockdownd is reached in one of two ways (`Dial`):

* **With no VPN** (`DirectDial`, SideInstaller 2.7.0's DirectLockdownTransport),
  on Wi-Fi or Personal Hotspot. iOS refuses an app a plain connection to
  port 62078, at 127.0.0.1 or at the iPhone's own address, and from 26.4 on
  lockdownd hangs up on a peer that isn't on a network of this iPhone's own,
  as a VPN's isn't. An IPv6 socket that carries IPv4 (`IPV6_V6ONLY` off),
  bound to lo0 (`IPV6_BOUND_IF`) and connected to `::ffff:` and the iPhone's
  own Wi-Fi or hotspot address gets past both: iOS delivers it on lo0, and
  lockdownd sees that address. Every service it starts is dialled the same
  way. That these socket calls do it is zhosix/ldprobe's finding (a research
  note and a probe, AGPL); this is written from what they do, with none of
  its code. SideInstaller measured it on an iPhone 16 with iOS 27.3.1 on
  Wi-Fi, no VPN on (2026-12-24); it hasn't run inside a-Shell yet.
* **Through the loopback**, at 10.7.0.1. From iOS 26.4 on, lockdownd hangs up
  at the first request there, however good the pairing (SideInstaller's
  NOTES.md, "iOS 26.4+: lockdownd hangs up on loopback connections"): HungUp.
  A RemotePairing file is what works through it then.

lockdownd sees siboot as a host on the network either way, and closes what
such a host starts while nobody answers its heartbeat (a Marco about every
10 s, each answered with a Polo): CoreDeviceProxy hangs up right after TLS
(SideInstaller #105, #107), and an open tunnel closes 6-9 s after its
heartbeat stops. iOS keeps one heartbeat per pairing and a new one closes
what was opened under the one before, so tunnels share one (`acquire`), and
JIT starts no second one over RSD on these routes (jit.py)."""

import os
import plistlib
import socket
import ssl
import struct
import tempfile
import threading

from .. import state
from ..log import line as log
from .tls_psk import TlsError

PORT = 62078
CORE_DEVICE_PROXY = "com.apple.internal.devicecompute.CoreDeviceProxy"
HEARTBEAT = "com.apple.mobile.heartbeat"
LABEL = "siboot"
# A Marco comes about every 10 s: none for this long, and the heartbeat ended.
MARCO_WAIT = 45
# Darwin's <netinet6/in6.h>, which Python's socket module has no name for.
IPV6_BOUND_IF = 125
# With no VPN a connection opens at once or not at all: one that hangs is
# given up after DIRECT_WAIT seconds, and a tunnel that isn't up in
# DIRECT_LIMIT is hung up on.
DIRECT_WAIT, DIRECT_LIMIT = 2.5, 10


class LockdownError(Exception):
    pass


class NotPaired(LockdownError):
    """lockdownd doesn't know the record: made for another iPhone, or this one
    was erased or its computers' trust reset since (InvalidHostID)."""


class HungUp(LockdownError):
    """lockdownd closed the connection at its first request, as iOS 26.4 and
    later do through the loopback."""


class Refused(LockdownError):
    """Nothing listens on lockdownd's port: on mobile data alone, iOS refuses
    every connection the loopback carries."""


def pem(v):
    """A certificate or key of the record as PEM (some tools write a string)."""
    if isinstance(v, str):
        v = v.encode()
    if not isinstance(v, bytes) or not v:
        raise LockdownError("the pairing file's lockdown record is incomplete")
    return v.strip() + b"\n"


def context(record):
    """TLS as lockdownd speaks it, with the record's host certificate and key:
    every cipher at security level 0 (older tools signed their certificates
    with SHA-1), the device's certificate not checked (pymobiledevice3's
    create_ssl_context)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ctx.set_ciphers("ALL:!aNULL:!eNULL:@SECLEVEL=0")
    except ssl.SSLError:
        ctx.set_ciphers("ALL:!aNULL:!eNULL")
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    # load_cert_chain reads only a file: a private one, removed once read.
    os.makedirs(state.home(), exist_ok=True)
    fd, path = tempfile.mkstemp(prefix=".lockdown-", suffix=".pem", dir=state.home())
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem(record.get("HostCertificate")) + pem(record.get("HostPrivateKey")))
        try:
            ctx.load_cert_chain(path)
        except ssl.SSLError as e:
            raise LockdownError("the pairing file's host certificate can't be used (%s)" % e) from e
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return ctx


class Dial:
    """How this iPhone's lockdownd, and each service it starts, is reached: at
    `host`, as any computer on the network is. Through the loopback that's
    10.7.0.1; a stand-in's address in tests."""

    def __init__(self, host):
        self.host = host
        self.shares = host      # tunnels dialled alike share their heartbeat (`acquire`)

    def connect(self, port, timeout):
        return socket.create_connection((self.host, port), timeout=timeout)


def direct_socket(address, port, timeout=DIRECT_WAIT):
    """A connection to `port` of this iPhone itself with no VPN, from and to
    its own `address` (see the top of this file). Raises OSError."""
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        s.setsockopt(socket.IPPROTO_IPV6, IPV6_BOUND_IF, struct.pack("@I", socket.if_nametoindex("lo0")))
        s.settimeout(timeout)
        s.connect(("::ffff:" + address, port, 0, 0))
    except BaseException:
        s.close()
        raise
    return s


class Limit:
    """Hangs up on the connections of a setup that isn't done in `seconds`.
    Nothing in the handshakes gives up by itself soon enough: an iPhone that
    takes the connection and never answers would hold up everything that
    needs it, the loopback included. It keeps a second descriptor of each
    connection (TLS takes a socket over), and shutting that one down ends
    them all (SideInstaller's SetupLimit)."""

    def __init__(self, seconds=DIRECT_LIMIT):
        self.seconds, self.over = seconds, False
        self.lock = threading.Lock()
        self.kept = []
        self.timer = threading.Timer(seconds, self._hang_up)
        self.timer.daemon = True
        self.timer.start()

    @staticmethod
    def _shut(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def add(self, sock):
        kept = sock.dup()
        with self.lock:
            self.kept.append(kept)
            if self.over:
                self._shut(kept)

    def _hang_up(self):
        with self.lock:
            self.over = True
            for s in self.kept:
                self._shut(s)

    def end(self):
        """The setup is done, or won't be: its connections are left as they are."""
        self.timer.cancel()
        with self.lock:
            kept, self.kept = self.kept, []
        for s in kept:
            s.close()


class DirectDial(Dial):
    """With no VPN, at `host`, this iPhone's own address on Wi-Fi or Personal
    Hotspot, each connection under `limit`."""

    def __init__(self, host, limit):
        super().__init__(host)
        self.shares = "direct"
        self.limit = limit

    def connect(self, port, timeout):
        s = direct_socket(self.host, port)
        s.settimeout(timeout)
        self.limit.add(s)
        return s


class Conn:
    """A connection in lockdown's frames (a u32 BE length, then an XML
    plist), in TLS once `tls` was called."""

    def __init__(self, sock):
        self.sock = sock

    @classmethod
    def dial(cls, way, port, timeout=10):
        try:
            s = way.connect(port, timeout)
        except (ConnectionRefusedError, ConnectionResetError) as e:
            raise Refused("%s:%d refused the connection" % (way.host, port)) from e
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return cls(s)

    def tls(self, ctx):
        try:
            self.sock = ctx.wrap_socket(self.sock, server_side=False)
        except (ssl.SSLError, OSError) as e:
            raise LockdownError("TLS with lockdownd: %s" % e) from e

    def send(self, value):
        body = plistlib.dumps(value, fmt=plistlib.FMT_XML)
        self.sock.sendall(struct.pack(">I", len(body)) + body)

    def _exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("the connection closed")
            buf += chunk
        return bytes(buf)

    def recv(self):
        n = struct.unpack(">I", self._exact(4))[0]
        if n == 0 or n > 16 << 20:
            raise LockdownError("bad plist length %d" % n)
        try:
            d = plistlib.loads(self._exact(n))
        except plistlib.InvalidFileException as e:
            raise LockdownError(str(e)) from e
        if not isinstance(d, dict):
            raise LockdownError("lockdownd answered with a non-dictionary")
        return d

    def request(self, value):
        self.send(value)
        return self.recv()

    def hang_up(self):
        """Ends the connection for a thread that's reading from it, which then
        closes it. Closed from here as well, right after, Darwin's poll()
        often doesn't return in that thread: it stayed until its timeout
        (45 s), on a descriptor another connection could have by then."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass

    def close(self):
        self.hang_up()
        try:
            self.sock.close()
        except OSError:
            pass


class Client:
    """A lockdown session with a pairing file's lockdown record (`record`, a
    dictionary), over `way` (Dial)."""

    def __init__(self, conn, way, record, ctx):
        self.conn, self.way, self.record, self.ctx = conn, way, record, ctx

    @classmethod
    def open(cls, way, port, record):
        ctx = context(record)
        conn = Conn.dial(way, port)
        try:
            try:
                kind = conn.request({"Label": LABEL, "Request": "QueryType"})
            except (EOFError, ConnectionError) as e:
                raise HungUp("lockdownd hung up at the first request (%s)" % e) from e
            except socket.timeout as e:
                raise LockdownError("lockdownd didn't answer") from e
            if kind.get("Type") != "com.apple.mobile.lockdown":
                raise LockdownError("%s:%d isn't lockdownd (%r)" % (way.host, port, kind.get("Type")))
            try:
                reply = conn.request({"Label": LABEL, "Request": "StartSession", "HostID": record.get("HostID"),
                                      "SystemBUID": record.get("SystemBUID")})
            except (EOFError, ConnectionError) as e:
                raise HungUp("lockdownd hung up at StartSession (%s)" % e) from e
            error = reply.get("Error")
            if error == "InvalidHostID":
                raise NotPaired("this iPhone doesn't know the pairing file (InvalidHostID)")
            if error:
                raise LockdownError("lockdownd refused the session: %s" % error)
            if reply.get("EnableSessionSSL") is True:
                conn.tls(ctx)
        except (OSError, EOFError) as e:
            conn.close()
            raise LockdownError("lockdownd: %s" % (e or type(e).__name__)) from e
        except BaseException:
            conn.close()
            raise
        return cls(conn, way, record, ctx)

    def start_service(self, name):
        """(port, in TLS) for the service `name`."""
        try:
            reply = self.conn.request({"Label": LABEL, "Request": "StartService", "Service": name})
        except (OSError, EOFError) as e:
            raise LockdownError("lockdownd, starting %s: %s" % (name, e)) from e
        if reply.get("Error"):
            raise LockdownError("lockdownd didn't start %s: %s" % (name, reply["Error"]))
        port = reply.get("Port")
        if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
            raise LockdownError("lockdownd started %s without a port" % name)
        return port, reply.get("EnableServiceSSL") is True

    def dial_service(self, name, timeout=15):
        """(socket, in TLS) for the service `name`, connected; the caller
        starts TLS."""
        port, tls = self.start_service(name)
        try:
            sock = self.way.connect(port, timeout)
        except OSError as e:
            raise LockdownError("%s on port %d: %s" % (name, port, e)) from e
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return sock, tls

    def close(self):
        self.conn.close()


class TlsStream:
    """TLS on `sock` through memory buffers, so the tunnel's two threads may
    read and write it at once (one SSLSocket must not be used so): `read()`
    and `write()` as tls_psk's reader and writer have them, TlsError when the
    stream ends. Bytes leave in the order TLS made them: they are taken and
    sent under one lock."""

    def __init__(self, sock, ctx):
        self.sock = sock
        self.incoming, self.outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = ctx.wrap_bio(self.incoming, self.outgoing, server_side=False)
        self.lock = threading.Lock()        # the TLS state
        self.send_lock = threading.Lock()   # the socket's sending side
        while True:
            try:
                self.tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                self._flush()
                self._fill()
            except ssl.SSLError as e:
                raise TlsError(str(e)) from e
        self._flush()

    def _fill(self):
        try:
            data = self.sock.recv(65536)
        except OSError as e:
            raise TlsError(str(e) or "the connection closed") from e
        if not data:
            raise TlsError("the connection closed")
        self.incoming.write(data)

    def _flush(self):
        with self.send_lock:
            with self.lock:
                data = self.outgoing.read()
            if data:
                try:
                    self.sock.sendall(data)
                except OSError as e:
                    raise TlsError(str(e)) from e

    def read(self):
        """The next application data. Raises TlsError."""
        while True:
            with self.lock:
                try:
                    data = self.tls.read(65536)
                except ssl.SSLWantReadError:
                    data = None
                except ssl.SSLZeroReturnError:
                    data = b""
                except ssl.SSLError as e:
                    raise TlsError(str(e)) from e
            if self.outgoing.pending:
                self._flush()
            if data is None:
                self._fill()
                continue
            if not data:
                raise TlsError("the device closed the tunnel")
            return data

    def write(self, data):
        with self.lock:
            try:
                self.tls.write(data)
            except ssl.SSLError as e:
                raise TlsError(str(e)) from e
        self._flush()


class PlainStream:
    """A service lockdownd started without TLS, read and written as TlsStream."""

    def __init__(self, sock):
        self.sock = sock

    def read(self):
        try:
            data = self.sock.recv(65536)
        except OSError as e:
            raise TlsError(str(e) or "the connection closed") from e
        if not data:
            raise TlsError("the connection closed")
        return data

    def write(self, data):
        try:
            self.sock.sendall(data)
        except OSError as e:
            raise TlsError(str(e)) from e


# --- the heartbeat --------------------------------------------------------------------

class Heartbeat:
    """lockdownd's heartbeat for one pairing, answered on a thread of its own:
    each Marco gets a Polo, until `stop` or the iPhone goes to sleep."""

    def __init__(self, conn, key):
        self.conn, self.key, self.users = conn, key, 1
        self.answered, self.ended, self.stopping = threading.Event(), threading.Event(), threading.Event()
        threading.Thread(target=self._run, daemon=True, name="lockdown-heartbeat").start()

    @classmethod
    def start(cls, client, key):
        sock, tls = client.dial_service(HEARTBEAT)
        conn = Conn(sock)
        try:
            if tls:
                conn.tls(client.ctx)
            conn.sock.settimeout(MARCO_WAIT)
        except BaseException:
            conn.close()
            raise
        return cls(conn, key)

    def answering(self):
        return self.answered.is_set() and not self.ended.is_set() and not self.stopping.is_set()

    def _run(self):
        try:
            while not self.stopping.is_set():
                d = self.conn.recv()
                if d.get("Command") == "SleepyTime":
                    log("lockdown: the iPhone goes to sleep; its heartbeat ends")
                    return
                if "Interval" in d or d.get("Command") == "Marco":
                    self.conn.send({"Command": "Polo"})
                    self.answered.set()
        except Exception as e:
            if not self.stopping.is_set():
                log("lockdown: the heartbeat ended (%s). iOS closes the tunnel within seconds without it; another "
                    "app with this pairing file (SideStore, StikDebug) starting its own ends this one" %
                    (e or type(e).__name__))
        finally:
            self.ended.set()
            self.conn.close()

    def stop(self):
        self.stopping.set()
        self.conn.hang_up()         # `_run` closes it


_beats = {}
_beats_lock = threading.Lock()


def acquire(client):
    """The heartbeat a new tunnel opens under: the one answering this iPhone
    for this pairing already, else a new one, once its first Marco is
    answered (iOS sends one at once). None when it doesn't start: the tunnel
    is tried without it, and says what fails then."""
    key = (client.way.shares, client.record.get("HostID"))
    with _beats_lock:
        beat = _beats.get(key)
        if beat is not None and beat.answering():
            beat.users += 1
            log("lockdown: this tunnel opens under the heartbeat already answering")
            return beat
        if beat is not None:
            beat.stop()
            del _beats[key]
        try:
            beat = Heartbeat.start(client, key)
        except (LockdownError, OSError) as e:
            log("lockdown: the heartbeat didn't start (%s); trying without it" % e)
            return None
        _beats[key] = beat
    if not beat.answered.wait(5):
        log("lockdown: no Marco from the iPhone within 5 s; trying anyway")
    return beat


def release(beat):
    """Lets go of a heartbeat from `acquire`: stopped with the last tunnel
    open under it."""
    if beat is None:
        return
    with _beats_lock:
        beat.users -= 1
        if beat.users > 0:
            return
        if _beats.get(beat.key) is beat:
            del _beats[beat.key]
    beat.stop()


def core_device_proxy(way, port, record):
    """(stream, heartbeat): CoreDeviceProxy's stream over `way` (Dial), in TLS
    when lockdownd (at `port`) says so, and the heartbeat it is open under
    (release it once the tunnel closes). Raises LockdownError (NotPaired,
    HungUp, Refused among them)."""
    client = Client.open(way, port, record)
    try:
        beat = acquire(client)
        try:
            sock, tls = client.dial_service(CORE_DEVICE_PROXY)
            try:
                stream = TlsStream(sock, client.ctx) if tls else PlainStream(sock)
            except TlsError as e:
                sock.close()
                raise LockdownError("CoreDeviceProxy closed the connection (%s): nobody answered lockdownd's "
                                    "heartbeat, or another app with this pairing file took it" % e) from e
            sock.settimeout(None)
        except BaseException:
            release(beat)
            raise
    finally:
        client.close()
    return stream, beat
