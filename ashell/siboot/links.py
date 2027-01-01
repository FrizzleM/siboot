"""siboot's links: what web pages, messages and siboot's own Home Screen icons
(home.py) open it with. a-Shell runs what follows its URL scheme as a command,
decoded once and split as a shell does:

    {ashell|ashellmini|ashellplus}://siboot%20open%20KIND%20PART…
    {ashell|ashellmini|ashellplus}://siboot%20open%20KIND.BASE64URL…

`source` (a source's address), `ipa` (an IPA's), `app` (the bundle ID of an app
in the user's sources), `sourceapp` (a source's address, then a bundle ID in
it), and the icons' `jit` and `lcjit` (the bundle ID of an app on this iPhone,
or in LiveContainer). Addresses are https:// only. The page asks before
anything is added or downloaded; JIT installs nothing, and the tap on the icon
was the question.

On an iPhone a-Shell queues a link's command behind the one that runs in its
window, which is siboot itself. While it runs, the bridge takes its links from
a-Shell's own handler instead (`Bridge.catch_links`, `from_url`). The links are
made as BariStore's are (MIT, THIRD_PARTY_NOTICES.md)."""

import base64
import binascii
import re
import shlex
import urllib.parse

KINDS = {"source": ("url",), "ipa": ("url",), "app": ("app",), "sourceapp": ("url", "app"), "jit": ("app",),
         "lcjit": ("app",)}
MOST = 4096
ID = re.compile(r"[A-Za-z0-9._-]+")


class LinkError(Exception):
    """Why a link can't be opened, for the page."""


def _url(value):
    try:
        u = urllib.parse.urlsplit(value.strip())
        port = u.port
    except ValueError:
        u = port = None
    if u is None or u.scheme.lower() != "https" or not u.hostname or u.username is not None or port == 0 or \
            any(c.isspace() or c == "\\" for c in value.strip()):
        raise LinkError("Links only take https:// addresses.")
    return urllib.parse.urlunsplit(("https", u.netloc, u.path, u.query, ""))


def _app(value):
    if not ID.fullmatch(value):
        raise LinkError("That isn't an app's bundle ID: %s" % value[:80])
    return value


def _plain(part):
    try:
        return base64.b64decode(part + "=" * (-len(part) % 4), "-_", validate=True).decode()
    except (binascii.Error, ValueError):
        raise LinkError("The link is damaged.") from None


def read(words):
    """What `siboot open WORDS` stands for: {"kind", "url", "app", "error"}.
    What's wrong with it is for the page to say."""
    link = {"kind": "", "url": "", "app": "", "error": ""}
    try:
        kind, *parts = [w for w in words if w] or [""]
        if not parts and "." in kind:
            kind, *parts = kind.split(".")
            parts = [_plain(p) for p in parts]
        if kind not in KINDS or len(parts) != len(KINDS[kind]) or any(len(p) > MOST for p in parts):
            raise LinkError("siboot doesn't know this kind of link. A newer version may.")
        for part, name in zip(parts, KINDS[kind]):
            link[name] = {"url": _url, "app": _app}[name](part)
        link["kind"] = kind
    except LinkError as e:
        link["error"] = str(e)
    return link


def from_url(address):
    """The words after `siboot open` in an address a-Shell was opened with,
    read as it reads them; [] for `siboot` alone; None for any other command
    or address."""
    scheme, sep, command = address.partition(":")
    if not sep or scheme.lower() not in ("ashell", "ashellmini", "ashellplus"):
        return None
    try:
        words = shlex.split(urllib.parse.unquote(command[2:] if command.startswith("//") else command))
    except ValueError:
        return None
    return [] if words == ["siboot"] else words[2:] if words[:2] == ["siboot", "open"] else None


def address(*words, scheme="ashell"):
    """A link that runs `siboot WORDS`."""
    return "%s://%s" % (scheme, "%20".join(urllib.parse.quote(w, safe="") for w in ("siboot",) + words))
