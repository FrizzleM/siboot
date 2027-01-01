"""Home Screen icons that open an app with JIT, as BariStore makes them (MIT,
THIRD_PARTY_NOTICES.md): a configuration profile with a Web Clip
(`com.apple.webClip.managed`), whose address is one of siboot's links in the
URL scheme of the a-Shell it runs in (links.py). Safari takes the profile from
siboot's own address (share.py) and it's installed in Settings; the same app's
replaces the one before. Deleting the icon, or the profile in Settings ›
General › VPN & Device Management, removes it."""

import plistlib
import re
import uuid

from . import ashell, links, png

KIND = "application/x-apple-aspen-config"
PREFIX = "com.frizzlem.siboot.home"
SIZE = 180      # a Web Clip's icon, px
BOLT = ((13, 2), (3, 14), (11, 14), (10, 22), (20, 10), (12, 10))       # a lightning bolt in a 24-unit box


def _badge(color):
    """What the JIT badge covers of an icon, near its top right corner but
    inside the corner iOS rounds off: {pixel: (share, its color)}, white first,
    then the bolt. Each pixel is looked at in 16 places."""
    cx, cy, r = SIZE - 40, 40, 33
    unit = r * 1.2 / 24
    bolt = [(cx + (x - 11.5) * unit, cy + (y - 12) * unit) for x, y in BOLT]
    edges = list(zip(bolt, bolt[1:] + bolt[:1]))
    out = []
    for py in range(cy - r - 1, cy + r + 2):
        for px in range(cx - r - 1, cx + r + 2):
            inside = lit = 0
            for sy in (.125, .375, .625, .875):
                for sx in (.125, .375, .625, .875):
                    x, y = px + sx, py + sy
                    inside += (x - cx) ** 2 + (y - cy) ** 2 <= r * r
                    lit += sum((y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                               for (x1, y1), (x2, y2) in edges) % 2
            if inside:
                out.append(((py * SIZE + px) * 3, inside / 16, lit / 16))
    return out


def icon(picture, color):
    """The app's icon as a 180 px PNG with the JIT badge, its bolt in `color`
    (six hex digits). ValueError for a picture that can't be read."""
    width, height, rgba = png.decode(picture)
    rgb = bytearray(png.resized(width, height, png.filled(width, height, rgba), SIZE))
    tint = bytes.fromhex(color)
    for at, inside, lit in _badge(color):
        for c in range(3):
            v = rgb[at + c] * (1 - inside) + 255 * inside
            rgb[at + c] = round(v * (1 - lit) + tint[c] * lit)
    return png.encode(SIZE, SIZE, bytes(rgb))


def profile(name, bundle_id, lc, picture):
    """The profile's bytes. `lc`: the app is one in LiveContainer; `picture`:
    its icon, or None."""
    kind = "lcjit" if lc else "jit"
    ident = "%s.%s.%s" % (PREFIX, kind, bundle_id)
    clip = {"PayloadType": "com.apple.webClip.managed", "PayloadVersion": 1, "PayloadIdentifier": ident + ".clip",
            "PayloadUUID": str(uuid.uuid5(uuid.NAMESPACE_URL, ident + ".clip")).upper(), "PayloadDisplayName": name,
            "Label": name, "IsRemovable": True, "Precomposed": True,
            # `ashellplus` is a-Shell's alone, `ashellmini` a-Shell mini's: both take `ashell`, and iOS picks one.
            "URL": links.address("open", kind, bundle_id,
                                 scheme="ashellmini" if ashell.app_name() == "a-Shell mini" else "ashellplus"),
            # As a web app of its own, which opens the scheme with no question; a Web Clip in Safari asks every time.
            "FullScreen": True, "IgnoreManifestScope": True}
    if picture:
        clip["Icon"] = picture
    return plistlib.dumps({
        "PayloadType": "Configuration", "PayloadVersion": 1, "PayloadIdentifier": ident,
        "PayloadUUID": str(uuid.uuid5(uuid.NAMESPACE_URL, ident)).upper(), "PayloadDisplayName": "%s (JIT)" % name,
        "PayloadOrganization": "siboot", "PayloadContent": [clip]})


def file_name(name):
    return (re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", name).strip(". ")[:60] or "App") + ".mobileconfig"
