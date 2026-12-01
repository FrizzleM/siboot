"""One live connection to this device: control channel + TLS-PSK CDTunnel +
our TCP stack + RSD service map. LocalDevVPN loops 10.7.0.1 back to the
device's own RemotePairing service (port 49152, or another dynamic port).

a-Shell can run `ifconfig` whenever it likes, so Wi-Fi is read at every
check (rootshell could only note it at the start; Open Minis could not read
it at all): on mobile data LocalDevVPN carries the connection but the
device's services refuse it, so installing and refreshing need Wi-Fi, and
that is said at once, before any port is knocked on."""

import json
import os
import queue
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from .. import state
from ..log import line as log
from ..pairing import netinfo
from . import rppairing, tls_psk, xpc
from .tcp import Reassembler, Stack, TcpError

LOOPBACK = "10.7.0.1"
PAIRING_PORT = 49152

NO_WIFI = "Not on Wi-Fi. Join Wi-Fi and try again."
NO_VPN = "LocalDevVPN is not connected. Open it and tap Connect."
NO_ROUTE = "No connection to the device. Join Wi-Fi and connect LocalDevVPN."


class OpenError(Exception):
    pass


class NoRoute(OpenError):
    """Wi-Fi or LocalDevVPN is missing: the message says which."""


class NotPaired(OpenError):
    def __str__(self):
        return "this device no longer accepts siboot's pairing; pair again"


def host_uuid():
    """The host UUID every RemoteXPC handshake presents (fixed per install)."""
    try:
        return uuid.UUID(state.read_text("host-uuid").strip()).bytes
    except ValueError:
        u = uuid.uuid4()
        try:
            state.write_private(state.path("host-uuid"), str(u))
        except OSError:
            pass
        return u.bytes


def override_endpoint():
    """SIBOOT_DEVICE=host:port points at a mock device in tests."""
    v = os.environ.get("SIBOOT_DEVICE", "")
    host, _, port = v.rpartition(":")
    return (host, int(port)) if host and port.isdigit() else None


def udp_echo(host, data, wait):
    """Whether a datagram from a port P to host:P comes back to the socket
    that sent it: LocalDevVPN hands every IPv4 packet for 10.7.0.1 back to
    the device with source and destination address swapped, ports unchanged
    (its PacketTunnelProvider, read 2026-11-28); without it nothing comes
    back."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _ in range(8):
            port = 49152 + int.from_bytes(os.urandom(2), "big") % 16383
            if port == 62078:
                continue
            try:
                s.bind(("0.0.0.0", port))
                break
            except OSError:
                continue
        else:
            raise OSError("no free UDP port")
        # Connected, so that only what comes from host:port is received.
        s.connect((host, port))
        s.send(data)
        end = time.monotonic() + wait
        got = b""
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return False
            s.settimeout(left)
            try:
                got += s.recv(256)
            except socket.timeout:
                return False
            except ConnectionRefusedError:
                return False
            if data in got:
                return True
    finally:
        s.close()


def route():
    """None when Wi-Fi and LocalDevVPN are there, else which one is missing
    (NO_WIFI, NO_VPN). LocalDevVPN's echo comes back on mobile data too, so
    Wi-Fi is asked first (`ifconfig`: en0 with an IPv4 address)."""
    if override_endpoint():
        return None
    if netinfo.wifi_joined() is False:
        log("device: not on Wi-Fi (no IPv4 address on en0)")
        return NO_WIFI
    # Two tries: back in the foreground, the first can go nowhere while
    # LocalDevVPN comes back (BariStore 1.1.0's logs).
    for _ in range(2):
        word = ("siboot %s" % os.urandom(8).hex()).encode()
        try:
            if udp_echo(LOOPBACK, word, 0.6):
                return None
            log("device: nothing came back from %s" % LOOPBACK)
        except OSError as e:
            log("device: %s: %s" % (LOOPBACK, e))
        time.sleep(0.3)
    return NO_VPN


ANSWERED, CLOSED, SILENT = "answered", "closed", "silent"


def knock(host, port, answer):
    """Does `port` answer an RPPairing handshake (the RemotePairing service)?
    ANSWERED; CLOSED (refused, or something else took it: look elsewhere);
    SILENT (nothing came back: LocalDevVPN is not carrying it)."""
    try:
        s = socket.create_connection((host, port), timeout=3)
    except (ConnectionRefusedError, ConnectionResetError):
        return CLOSED
    except OSError:
        return SILENT
    try:
        s.sendall(rppairing.frame({"message": {"plain": {"_0": {"request": {"_0": {"handshake": {"_0": {
            "hostOptions": {"attemptPairVerify": True}, "wireProtocolVersion": rppairing.WIRE_VERSION}}}}}}},
            "originatedBy": "host", "sequenceNumber": 0}))
        s.settimeout(answer)
        return ANSWERED if rppairing.read_exact(s, 9) == b"RPPairing" else CLOSED
    except (OSError, rppairing.VerifyError):
        return CLOSED
    finally:
        s.close()


def _saved_port():
    try:
        p = int(state.read_text("device-port").strip())
        return p if p != PAIRING_PORT and 0 < p < 65536 else None
    except ValueError:
        return None


def endpoint():
    """Where the RemotePairing service answers. Usually 49152, but iOS takes
    the first free dynamic port at boot: then the other dynamic ports are
    knocked on, 32 at a time (as siboot 0.19.1 and Open Minis did), and the
    port found is remembered. This runs only on Wi-Fi (`route`), where a
    closed port refuses at once; the page answers meanwhile (threads)."""
    e = override_endpoint()
    if e:
        return e
    first = [p for p in (_saved_port(), PAIRING_PORT) if p]
    for port in first:
        k = knock(LOOPBACK, port, 5)
        if k == ANSWERED:
            return LOOPBACK, port
        if k == SILENT:
            raise NoRoute(NO_ROUTE)
        log("device: port %d refused" % port)
    log("device: %d is not the pairing service; knocking on the other dynamic ports" % PAIRING_PORT)
    started = time.monotonic()
    ports = [p for p in range(PAIRING_PORT + 1, 65536) if p != 62078 and p not in first]
    with ThreadPoolExecutor(32) as pool:
        for at in range(0, len(ports), 32):
            if time.monotonic() - started > 90:
                break
            chunk = ports[at:at + 32]
            results = list(pool.map(lambda p: (p, knock(LOOPBACK, p, 0.3)), chunk))
            found = next((p for p, k in results if k == ANSWERED), None)
            if found:
                log("device: the pairing service answers on %d" % found)
                try:
                    state.write_private(state.path("device-port"), str(found))
                except OSError:
                    pass
                return LOOPBACK, found
            if all(k == SILENT for _, k in results):
                raise NoRoute(NO_ROUTE)
    raise OpenError("The device does not answer through LocalDevVPN: restart the device and try again.")


class Tunnel:
    """Pair-verify, createListener, TLS-PSK, CDTunnel, and our TCP stack on
    it."""

    def __init__(self, record):
        host, pairing_port = endpoint()
        try:
            self.control = rppairing.Control.open(host, pairing_port, record)
        except rppairing.NotPaired:
            raise NotPaired()
        except rppairing.VerifyError as e:
            if "LocalDevVPN" in str(e):
                log("device: %s" % e)
                raise NoRoute(NO_ROUTE)
            raise OpenError("pair-verify: %s" % e)
        log("device: pair-verify ok")
        try:
            port = self.control.create_tcp_listener()
        except rppairing.VerifyError as e:
            self.control.close()
            raise OpenError("tunnel listener: %s" % e)
        try:
            self.sock = socket.create_connection((host, port), timeout=15)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock.settimeout(None)
            reader, writer = tls_psk.connect(self.sock, self.control.psk)
        except (OSError, tls_psk.TlsError) as e:
            self.control.close()
            raise OpenError("tunnel port %d: %s" % (port, e))
        log("device: TLS-PSK tunnel up on port %d" % port)
        try:
            request = json.dumps({"mtu": 16000, "type": "clientHandshakeRequest"}, separators=(",", ":")).encode()
            writer.write(b"CDTunnel" + len(request).to_bytes(2, "big") + request)
            got = b""
            while True:
                got += reader.read()
                if len(got) >= 10:
                    if got[:8] != b"CDTunnel":
                        raise OpenError("CDTunnel answer without its magic")
                    n = int.from_bytes(got[8:10], "big")
                    if len(got) >= 10 + n:
                        info, rest = json.loads(got[10:10 + n]), got[10 + n:]
                        break
        except (tls_psk.TlsError, ValueError) as e:
            self.close()
            raise OpenError("CDTunnel: %s" % e)

        def addr(v):
            try:
                return socket.inet_pton(socket.AF_INET6, str(v).split("/")[0])
            except (OSError, ValueError):
                return None

        client = addr((info.get("clientParameters") or {}).get("address"))
        server = addr(info.get("serverAddress"))
        try:
            rsd_port = int(info.get("serverRSDPort"))
        except (TypeError, ValueError):
            rsd_port = None
        if not client or not server or not rsd_port:
            self.close()
            raise OpenError("incomplete CDTunnel answer: %s" % json.dumps(info)[:300])
        mtu = (info.get("clientParameters") or {}).get("mtu") or 1280
        log("device: tunnel %s -> %s, RSD port %d, MTU %d" % (socket.inet_ntop(socket.AF_INET6, client),
                                                              socket.inet_ntop(socket.AF_INET6, server),
                                                              rsd_port, mtu))
        self.rsd_port = rsd_port
        self.outgoing = queue.Queue()
        self.stack = Stack(client, server, int(mtu), self.outgoing.put)
        self.closed = False
        threading.Thread(target=self._read, args=(reader, rest), daemon=True, name="tunnel-in").start()
        threading.Thread(target=self._write, args=(writer,), daemon=True, name="tunnel-out").start()

    def _read(self, reader, rest):
        assembler = Reassembler()
        for p in assembler.push(rest):
            self.stack.deliver(p)
        while True:
            try:
                data = reader.read()
            except tls_psk.TlsError as e:
                if not self.closed:
                    log("device: tunnel closed: %s" % e)
                self.stack.link_down("the tunnel closed: %s" % e)
                self.outgoing.put(None)
                return
            for p in assembler.push(data):
                self.stack.deliver(p)

    def _write(self, writer):
        while True:
            first = self.outgoing.get()
            if first is None:
                return
            batch = [first]
            size = len(first)
            while size < 256 * 1024:
                try:
                    p = self.outgoing.get_nowait()
                except queue.Empty:
                    break
                if p is None:
                    self.outgoing.put(None)
                    break
                batch.append(p)
                size += len(p)
            try:
                writer.write(b"".join(batch))
            except tls_psk.TlsError:
                return

    def close(self):
        self.closed = True
        for c in (getattr(self, "sock", None), getattr(self, "control", None)):
            if c is not None:
                try:
                    c.close()
                except OSError:
                    pass


class Session:
    def __init__(self, record):
        self.tunnel = Tunnel(record)
        try:
            rsd = self.tunnel.stack.connect(self.tunnel.rsd_port)
            try:
                self.services, self.properties = xpc.rsd_handshake(rsd, host_uuid())
            finally:
                rsd.close()
        except (TcpError, xpc.XpcError, TimeoutError) as e:
            self.close()
            raise OpenError("RSD: %s" % e)
        udid = self.properties.get("UniqueDeviceID")
        self.udid = udid if isinstance(udid, str) and udid else record.peer.udid
        log("device: RSD lists %d services" % len(self.services))

    def close(self):
        self.tunnel.close()

    def port(self, names):
        for name in names:
            if name in self.services:
                return self.services[name]
        raise OpenError("the device does not offer %s (Developer Mode off?)" % names[0])

    def connect(self, names):
        try:
            return self.tunnel.stack.connect(self.port(names))
        except TcpError as e:
            raise OpenError(str(e)) from e
