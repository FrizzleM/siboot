"""HTTP/1.1 client: what siboot asks of one. GET, HEAD, POST, PUT and
PATCH with headers and a body, redirects followed, gzip and deflate answers
unpacked, a body read whole or a piece at a time, a time limit, and a
connection kept for the next request to the same host (GrandSlam's client
keeps none). Plus the WebSocket anisette provisioning talks over, and the
HTTP or SOCKS5 proxy of Settings (BariStore's), which all of it goes through.

TLS checks against the system's roots and Apple's own root (GrandSlam and
the developer services present certificates under it). Errors name their
cause (DNS, refused, reset, TLS, time), not only "request failed"."""

import base64
import http.client
import ipaddress
import json as _json
import os
import pkgutil
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
import zlib

from . import state

IDLE = 45.0          # an idle kept connection older than this is dropped


class HttpError(Exception):
    def __init__(self, message, timeout=False):
        super().__init__(message)
        self.timeout = timeout


# What went wrong at a proxy: it can't be reached, it isn't one of that kind, it wants another user name or password, it
# doesn't get through to the server, it didn't answer in time.
GONE, OTHER, USER, CLOSED, LATE = "gone", "other", "user", "closed", "late"


class ProxyError(HttpError):
    """`why`: one of the above, for Settings › Proxy; the message is for
    whatever needed the internet."""

    def __init__(self, why, message, timeout=False):
        super().__init__({GONE: "the proxy can't be reached: %s", USER: "the proxy refused the user name or password: %s",
                          CLOSED: "the proxy doesn't get through to it: %s"}.get(why, "the proxy: %s") % message, timeout)
        self.why = why


def _tls_context():
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats().get("x509_ca"):
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except (ImportError, OSError):
            pass
    for name in ("AppleRootCA.cer", "AppleRootCAG3.cer"):
        ctx.load_verify_locations(cadata=pkgutil.get_data(__package__, "certs/" + name))
    return ctx


_CTX = None
_CTX_LOCK = threading.Lock()


def tls_context():
    global _CTX
    with _CTX_LOCK:
        if _CTX is None:
            _CTX = _tls_context()
        return _CTX


# The download each thread is reading (thread id -> its socket), for `hang_up`.
_reading = {}


def hang_up(thread):
    """Ends the download `thread` is reading, at once: one whose server went
    quiet would hold it, and siboot with it, until its time limit. Only what
    says it may be (`Response.stoppable`): an answer of Apple's can be the
    only copy of what it just made."""
    sock = _reading.get(thread)
    if sock is None:
        return
    try:
        # The plain socket's: a TLS socket's own would take the TLS object from the thread reading it.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


def cause(e):
    """What went wrong, in words."""
    if isinstance(e, HttpError):
        return str(e)
    if isinstance(e, socket.gaierror):
        return "DNS lookup failed (%s)" % (e.strerror or e)
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "it did not answer in time"
    if isinstance(e, ConnectionRefusedError):
        return "connection refused"
    if isinstance(e, ConnectionResetError):
        return "connection reset"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "TLS certificate not trusted (%s)" % e.verify_message
    if isinstance(e, ssl.SSLError):
        return "TLS failed (%s)" % (e.reason or e)
    if isinstance(e, (http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return "the server closed the connection"
    if isinstance(e, OSError) and e.strerror:
        return e.strerror
    return str(e) or type(e).__name__


class Headers:
    """Header fields in order; names compare without case."""

    def __init__(self, pairs=()):
        self.pairs = []
        if isinstance(pairs, Headers):
            pairs = pairs.pairs
        for k, v in (pairs.items() if isinstance(pairs, dict) else pairs):
            self[k] = v

    def get(self, name, default=None):
        low = name.lower()
        for k, v in self.pairs:
            if k.lower() == low:
                return v
        return default

    def __contains__(self, name):
        return self.get(name) is not None

    def __setitem__(self, name, value):
        value = str(value).replace("\r", " ").replace("\n", " ")
        low = name.lower()
        self.pairs = [(k, v) for k, v in self.pairs if k.lower() != low] + [(name, value)]

    def update(self, other):
        for k, v in (other.pairs if isinstance(other, Headers) else other.items()):
            self[k] = v

    def copy(self):
        return Headers(self.pairs)


class Response:
    def __init__(self, raw, conn, url, release, sock=None):
        self.raw = raw
        self._sock, self._reader = sock, None
        self.status = raw.status
        self.url = url
        self.headers = Headers(raw.getheaders())
        self._conn = conn
        self._release = release
        encoding = (self.headers.get("Content-Encoding") or "").lower()
        self._inflate = zlib.decompressobj(47) if encoding in ("gzip", "x-gzip", "deflate") else None
        self._done = False

    @property
    def ok(self):
        return 200 <= self.status < 300

    def content_length(self):
        if self._inflate is not None:
            return None
        try:
            return int(self.headers.get("Content-Length"))
        except (TypeError, ValueError):
            return None

    def chunk(self, size=1 << 20):
        """The next piece of the body as the server meant it (b"" at its
        end)."""
        while not self._done:
            try:
                data = self.raw.read1(size) if hasattr(self.raw, "read1") else self.raw.read(size)
            except Exception as e:
                self.close(False)
                raise HttpError("the answer broke off: %s" % cause(e), isinstance(e, socket.timeout)) from e
            if not data:
                self._done = True
                tail = self._inflate.flush() if self._inflate is not None else b""
                self.close(not self.raw.will_close)
                return tail
            if self._inflate is not None:
                data = self._inflate.decompress(data)
                if not data:
                    continue
            return data
        return b""

    def read(self):
        parts = []
        while True:
            piece = self.chunk()
            if not piece:
                return b"".join(parts)
            parts.append(piece)

    def text(self):
        return self.read().decode("utf-8", "replace")

    def json(self):
        try:
            return _json.loads(self.read() or b"null")
        except ValueError as e:
            raise HttpError("the answer is not JSON (%s)" % e) from e

    def stoppable(self):
        """A download, which `hang_up` may end from here on."""
        if self._conn is not None and self._sock is not None:
            self._reader = threading.get_ident()
            _reading[self._reader] = self._sock

    def patience(self, seconds):
        """How long a read waits for more of the body."""
        if self._sock is not None:
            self._sock.settimeout(seconds)

    def close(self, keep=False):
        if self._reader is not None:
            _reading.pop(self._reader, None)
            self._reader = None
        if self._conn is not None:
            if not self._done:
                self.raw.close()        # it may hold the socket by itself (Connection: close)
            self._release(self._conn, keep and self._done)
            self._conn = None


def proxy_address(text):
    """(kind, host, port, user, password) of a proxy: "host:port" or an
    http:// address is an HTTP one, socks5:// (socks5h:// too) a SOCKS5 one;
    with user:password@ or without (None). ValueError for anything else."""
    p = urllib.parse.urlsplit(text if "://" in text else "http://" + text)
    kind = {"http": "http", "socks5": "socks5", "socks5h": "socks5"}.get(p.scheme)
    if not kind or not p.hostname or p.path not in ("", "/") or p.query or any(c.isspace() for c in text):
        raise ValueError("not an HTTP or SOCKS5 proxy")
    user, password = (None if p.username is None else urllib.parse.unquote(v or "") for v in (p.username, p.password))
    if user is not None and max(len(user.encode()), len(password.encode())) > 255:
        raise ValueError("too long for a proxy")
    return kind, p.hostname, p.port or (80 if kind == "http" else 1080), user, password


def proxy_typed(kind, server, user, password):
    """The address of the proxy typed in Settings: a whole one in the server's
    field does too. The saved one's password stays while the rest does and
    none is typed. ValueError when it isn't one."""
    server, user = server.strip(), user.strip()
    server = server if "://" in server else "%s://%s" % (kind, server)
    kind, host, port, *own = proxy_address(server)
    if not urllib.parse.urlsplit(server).port:
        raise ValueError("no port")
    if user or password:
        own = [user, password]
    before = state.settings()["proxy"]
    if own[0] and not own[1] and before and proxy_address(before)[:4] == (kind, host, port, own[0]):
        own = proxy_address(before)[3:]
    secret = "" if own[0] is None else ":".join(urllib.parse.quote(v, safe="") for v in own) + "@"
    address = "%s://%s%s:%d" % (kind, secret, "[%s]" % host if ":" in host else host, port)
    proxy_address(address)
    return address


def proxy_shown(settings):
    """Settings' proxy as the page shows it, without its password; None when
    there is none."""
    try:
        kind, host, port, user, _ = proxy_address(settings["proxy"])
    except ValueError:
        return None
    return {"on": settings["proxy_on"], "kind": kind, "user": user or "",
            "server": "%s:%d" % ("[%s]" % host if ":" in host else host, port)}


def proxy_for(scheme, host):
    """The proxy to reach `host` through (`proxy_address`): Settings', else the
    environment's; None for none, and for this iPhone itself."""
    try:
        if host == "localhost" or ipaddress.ip_address(host).is_loopback:
            return None
    except ValueError:
        pass        # a name
    settings = state.settings()
    proxy = settings["proxy"] if settings["proxy_on"] else ""
    if not proxy and not urllib.request.proxy_bypass(host):
        found = urllib.request.getproxies()
        proxy = found.get(scheme) or found.get("all")
    try:
        return proxy_address(proxy) if proxy else None
    except ValueError:
        raise ProxyError(OTHER, "its address isn't an HTTP or SOCKS5 proxy's") from None


def dial(host, port, timeout, proxy=None):
    """A TCP connection to `host`, through `proxy` (`proxy_for`) if there is
    one. It gets the name itself: a network that blocks a server often answers
    for its name too."""
    if proxy is None:
        return socket.create_connection((host, port), timeout)
    kind, *where, user, password = proxy
    try:
        sock = socket.create_connection(tuple(where), timeout)
    except (OSError, UnicodeError) as e:
        raise ProxyError(GONE, cause(e), isinstance(e, TimeoutError)) from e
    try:
        (_http_tunnel if kind == "http" else _socks_tunnel)(sock, host, port, user, password)
        return sock
    except BaseException as e:
        sock.close()
        if isinstance(e, OSError):
            late = isinstance(e, TimeoutError)
            raise ProxyError(LATE if late else OTHER, cause(e), late) from e
        raise


# What a proxy is tried with: where the sources are, and Apple.
TRIED = ("raw.githubusercontent.com", "gsa.apple.com")


def try_proxy(address, timeout=8.0):
    """Whether each of TRIED answers over TLS through the proxy `address`, both
    asked at once; ProxyError when neither does."""
    proxy, got = proxy_address(address), {}

    def ask(host):
        try:
            with dial(host, 443, timeout, proxy) as raw, tls_context().wrap_socket(raw, server_hostname=host):
                got[host] = True
        except Exception as e:
            got[host] = e if isinstance(e, ProxyError) else ProxyError(CLOSED, "%s: %s" % (host, cause(e)))

    threads = [threading.Thread(target=ask, args=(h,), daemon=True) for h in TRIED]
    for t in threads:
        t.start()
    end = time.monotonic() + 2 * timeout
    for t in threads:
        t.join(max(0, end - time.monotonic()))
    answers = [got.get(h) or ProxyError(LATE, "it did not answer in time", True) for h in TRIED]
    if True not in answers:
        raise answers[0]
    return [a is True for a in answers]


def _read_from(sock, n, why=OTHER):
    """`why`: what it means that the proxy ends the connection here."""
    data = b""
    while len(data) < n:
        try:
            more = sock.recv(n - len(data))
        except ConnectionError as e:
            raise ProxyError(why, cause(e)) from e
        if not more:
            raise ProxyError(why, "it closed the connection")
        data += more
    return data


def _http_tunnel(sock, host, port, user, password):
    where = "%s:%d" % ("[%s]" % host if ":" in host else host.encode("idna").decode(), port)
    head = "CONNECT %s HTTP/1.1\r\nHost: %s\r\n" % (where, where)
    if user is not None:
        head += "Proxy-Authorization: Basic %s\r\n" % base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    sock.sendall((head + "\r\n").encode())
    reply = b""
    while not reply.endswith(b"\r\n\r\n"):         # no byte more: the rest is the server's
        reply += _read_from(sock, 1)
        if len(reply) > 65536:
            raise ProxyError(OTHER, "its answer is too long")
    status = reply.split(b"\r\n", 1)[0].decode("latin-1")
    code = status.split(" ")[1] if status.startswith("HTTP/") and " " in status else ""
    if len(code) != 3 or code[0] != "2":
        # A web server that's no proxy says 4xx too, but for these.
        closed = code in ("403", "429") or code[:1] == "5" and code not in ("501", "505")
        raise ProxyError(USER if code == "407" else CLOSED if closed else OTHER, "it said %s" % status[:200])


SOCKS_ERRORS = {1: "it failed", 2: "not allowed", 3: "network unreachable", 4: "host unreachable",
                5: "connection refused", 6: "it did not answer in time"}


def _socks_tunnel(sock, host, port, user, password):
    """RFC 1928, and RFC 1929 for a password."""
    sock.sendall(b"\5\1\0" if user is None else b"\5\2\0\2")
    version, method = _read_from(sock, 2)
    if version != 5:
        raise ProxyError(OTHER, "it isn't a SOCKS5 proxy")
    if method == 2 and user is not None:
        u, p = user.encode(), password.encode()
        sock.sendall(bytes([1, len(u)]) + u + bytes([len(p)]) + p)
        if _read_from(sock, 2, USER)[1]:
            raise ProxyError(USER, "they're wrong")
    elif method:
        raise ProxyError(USER, "it asks for them")
    try:
        ip = ipaddress.ip_address(host)
        to = (b"\1" if ip.version == 4 else b"\4") + ip.packed
    except ValueError:
        name = host.encode("idna")
        to = bytes([3, len(name)]) + name
    sock.sendall(b"\5\1\0" + to + port.to_bytes(2, "big"))
    _, code, _, kind = _read_from(sock, 4, CLOSED)
    if code:
        raise ProxyError(CLOSED, SOCKS_ERRORS.get(code, "error %d" % code))
    _read_from(sock, {1: 4, 4: 16}.get(kind) or _read_from(sock, 1, CLOSED)[0], CLOSED)
    _read_from(sock, 2, CLOSED)


class Client:
    """`fresh`: a new connection for every request. Thread-safe."""

    def __init__(self, timeout=30.0, user_agent=None, fresh=False):
        self.timeout = timeout
        self.user_agent = user_agent
        self.fresh = fresh
        self._idle = {}
        self._lock = threading.Lock()

    def _connect(self, scheme, host, port, proxy, timeout):
        c = http.client.HTTPSConnection(host, port, timeout=timeout, context=tls_context()) if scheme == "https" else \
            http.client.HTTPConnection(host, port, timeout=timeout)
        c._create_connection = lambda where, timeout, source=None: dial(host, port, timeout, proxy)
        return c

    def _take(self, key, timeout):
        if not self.fresh:
            with self._lock:
                for other in [k for k in self._idle if k[:3] == key[:3] and k != key]:
                    for conn, _ in self._idle.pop(other):       # through a proxy that's no longer used
                        conn.close()
                pool = self._idle.get(key, [])
                while pool:
                    conn, since = pool.pop()
                    if time.monotonic() - since < IDLE:
                        conn.timeout = timeout
                        if conn.sock is not None:
                            conn.sock.settimeout(timeout)
                        return conn, True
                    conn.close()
        return self._connect(*key, timeout), False

    def _release_to(self, key):
        def release(conn, keep):
            if keep and not self.fresh:
                with self._lock:
                    self._idle.setdefault(key, []).append((conn, time.monotonic()))
            else:
                conn.close()
        return release

    def request(self, method, url, headers=None, body=None, json=None, timeout=None, redirects=10, follow=True):
        """The answer's head; read its body with `read`, `json`, `chunk`.
        `follow=False` answers a redirect itself (its Location). `headers`:
        Headers, a dict or pairs (the caller's are never changed). A JSON
        request's Headers were once made again from Headers, which couldn't
        go through them: every text-message or call code (PUT and POST
        /auth/verify/phone…) failed with "'Headers' object is not iterable"
        (BariStore 1.3.1)."""
        headers = headers.copy() if isinstance(headers, Headers) else Headers(headers or {})
        if json is not None:
            body = _json.dumps(json, separators=(",", ":")).encode()
            if "Content-Type" not in headers:
                headers["Content-Type"] = "application/json"
        if self.user_agent and "User-Agent" not in headers:
            headers["User-Agent"] = self.user_agent
        if "Accept-Encoding" not in headers:
            headers["Accept-Encoding"] = "gzip, deflate"
        timeout = self.timeout if timeout is None else timeout
        if isinstance(body, str):
            body = body.encode()
        for _ in range(redirects + 1):
            u = urllib.parse.urlsplit(url)
            if u.scheme not in ("http", "https") or not u.hostname:
                raise HttpError("not a web address: %s" % url[:80])
            port = u.port or (443 if u.scheme == "https" else 80)
            key = (u.scheme, u.hostname, port, proxy_for(u.scheme, u.hostname))
            target = (u.path or "/") + ("?" + u.query if u.query else "")
            resp = self._send(key, method, target, headers, body, timeout, url)
            if follow and resp.status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                location = urllib.parse.urljoin(url, resp.headers.get("Location"))
                resp.read()
                if resp.status == 303 or (resp.status in (301, 302) and method == "POST"):
                    method, body = "GET", None
                url = location
                continue
            return resp
        raise HttpError("too many redirects")

    def _send(self, key, method, target, headers, body, timeout, url):
        for attempt in range(2):
            conn, kept = self._take(key, timeout)
            try:
                conn.putrequest(method, target, skip_accept_encoding=True)
                for k, v in headers.pairs:
                    conn.putheader(k, v)
                if body is not None or method in ("POST", "PUT", "PATCH"):
                    conn.putheader("Content-Length", str(len(body or b"")))
                conn.endheaders(body)
                sock = conn.sock
                raw = conn.getresponse()
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as e:
                conn.close()
                if kept and attempt == 0:
                    continue        # a kept connection the server closed: once more on a new one
                raise HttpError(cause(e)) from e
            except HttpError:       # the proxy's
                conn.close()
                raise
            except Exception as e:
                conn.close()
                raise HttpError(cause(e), isinstance(e, (socket.timeout, TimeoutError))) from e
            return Response(raw, conn, url, self._release_to(key), sock)
        raise HttpError("no answer")

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def head(self, url, **kw):
        return self.request("HEAD", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def patch(self, url, **kw):
        return self.request("PATCH", url, **kw)


class WebSocket:
    """A WebSocket's text messages (RFC 6455, client side)."""

    def __init__(self, sock, rest):
        self.sock = sock
        self.buf = bytearray(rest)

    def _read(self, n):
        while len(self.buf) < n:
            data = self.sock.recv(65536)
            if not data:
                raise HttpError("the WebSocket closed")
            self.buf += data
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _send(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes((0x80 | opcode,))
        if n < 126:
            head += bytes((0x80 | n,))
        elif n < 65536:
            head += bytes((0x80 | 126,)) + struct.pack(">H", n)
        else:
            head += bytes((0x80 | 127,)) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def send_text(self, text):
        self._send(1, text.encode())

    def next_text(self, timeout):
        """The next text message (pings answered); None once it closed."""
        self.sock.settimeout(timeout)
        message, kind = bytearray(), None
        try:
            while True:
                b0, b1 = self._read(2)
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._read(8))[0]
                mask = self._read(4) if b1 & 0x80 else None
                payload = self._read(n)
                if mask:
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                opcode = b0 & 0x0F
                if opcode == 8:
                    return None
                if opcode == 9:
                    self._send(10, payload)
                    continue
                if opcode == 10:
                    continue
                if opcode in (1, 2):
                    kind = opcode
                message += payload
                if b0 & 0x80:
                    if kind == 1:
                        return message.decode("utf-8", "replace")
                    message, kind = bytearray(), None
        except (socket.timeout, TimeoutError) as e:
            raise HttpError("the WebSocket did not answer in time", True) from e
        except OSError as e:
            raise HttpError(cause(e)) from e

    def close(self):
        try:
            self._send(8, b"\x03\xe8")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def websocket(url, timeout=30.0):
    u = urllib.parse.urlsplit(url)
    secure = u.scheme == "wss"
    port = u.port or (443 if secure else 80)
    try:
        raw = dial(u.hostname, port, timeout, proxy_for("https" if secure else "http", u.hostname))
        sock = tls_context().wrap_socket(raw, server_hostname=u.hostname) if secure else raw
        key = base64.b64encode(os.urandom(16)).decode()
        target = (u.path or "/") + ("?" + u.query if u.query else "")
        host = u.hostname if u.port in (None, 443 if secure else 80) else "%s:%d" % (u.hostname, port)
        sock.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (target, host, key)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            data = sock.recv(4096)
            if not data:
                raise HttpError("the server closed the WebSocket before answering")
            head += data
    except HttpError:
        raise
    except Exception as e:
        raise HttpError(cause(e), isinstance(e, (socket.timeout, TimeoutError))) from e
    end = head.index(b"\r\n\r\n") + 4
    status = head.split(b"\r\n", 1)[0]
    if b" 101" not in status:
        sock.close()
        raise HttpError("no WebSocket: %s" % status.decode("latin-1"))
    return WebSocket(sock, head[end:])
