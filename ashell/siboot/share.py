"""Files siboot hands to another app on this iPhone by their address, as
BariStore does: an IPA to LiveContainer, which downloads it like any other, and
a Home Screen icon's profile to Safari. Each is served by the page's server
(web.py) at /share/<128 random bits>/<name>, to whoever asks this iPhone's own
address for it, without the page's key, until it's closed."""

import os
import threading
import urllib.parse

PIECE = 1 << 20


class Share:
    open, lock, port = {}, threading.Lock(), 0       # `port`: the page's server's

    def __init__(self, path, name, kind="application/octet-stream"):
        self.path, self.size, self.kind = path, os.path.getsize(path), kind
        self.id, self.name = os.urandom(16).hex(), name
        self.asked, self.sent, self.whole, self.times = 0, 0, False, 0
        with Share.lock:
            Share.open[self.id] = self

    def url(self):
        return "http://127.0.0.1:%d/share/%s/%s" % (Share.port, self.id, urllib.parse.quote(self.name, safe=""))

    def pieces(self):
        """The file, a mebibyte at a time; `asked` says how often it was asked
        for, `sent` and `whole` how far it got, `times` how often it went
        whole. Asked for again, it starts again."""
        self.asked, self.sent = self.asked + 1, 0
        with open(self.path, "rb") as f:
            while True:
                piece = f.read(PIECE)
                if not piece:
                    break
                yield piece
                self.sent += len(piece)
        if self.sent == self.size:
            self.whole = True
            self.times += 1

    def close(self):
        with Share.lock:
            Share.open.pop(self.id, None)


def find(path):
    """The open one a request's path names, or None."""
    parts = path.split("?")[0].split("/")
    with Share.lock:
        return Share.open.get(parts[2]) if len(parts) > 2 and parts[1] == "share" else None
