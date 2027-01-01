"""PNG without a library: a-Shell mini's Python has none for pictures. An app's
icon is read, put on what's behind it, sized, and written again (home.py). 8-bit
PNGs that aren't interlaced, and the ones Xcode writes for iPhones ("CgBI": blue
first, no zlib header). After BariStore's png.py (MIT, THIRD_PARTY_NOTICES.md)."""

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}
MOST = 1024


def decode(data):
    """(width, height, RGBA bytes). ValueError for one that can't be read."""
    if data[:8] != SIGNATURE:
        raise ValueError("not a PNG")
    at, head, packed, apple = 8, None, bytearray(), False
    while at + 8 <= len(data):
        n = struct.unpack_from(">I", data, at)[0]
        kind, body = data[at + 4:at + 8], data[at + 8:at + 8 + n]
        if len(body) != n:
            raise ValueError("a cut PNG")
        if kind == b"CgBI":
            apple = True
        elif kind == b"IHDR":
            head = body
        elif kind == b"IDAT":
            packed += body
        elif kind == b"IEND":
            break
        at += 12 + n
    if head is None or len(head) != 13:
        raise ValueError("a PNG without its header")
    width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", head)
    if depth != 8 or color not in CHANNELS or interlace or not (0 < width <= MOST and 0 < height <= MOST):
        raise ValueError("a kind of PNG that isn't read")
    n = CHANNELS[color]
    want = (width * n + 1) * height
    try:
        raw = zlib.decompressobj(-15 if apple else 15).decompress(bytes(packed), want + 1)  # never more than it says
    except zlib.error as e:
        raise ValueError("damaged: %s" % e) from None
    if len(raw) != want:
        raise ValueError("damaged: wrong size")
    pixels = _unfilter(raw, width * n, height, n)
    out = bytearray(b"\xff" * (width * height * 4))
    if n < 3:
        out[0::4] = out[1::4] = out[2::4] = pixels[0::n]
    else:
        out[0::4], out[1::4], out[2::4] = pixels[2 if apple else 0::n], pixels[1::n], pixels[0 if apple else 2::n]
    if n in (2, 4):
        out[3::4] = pixels[n - 1::n]
        if apple:       # its colors are already multiplied by their alpha
            for i in range(0, len(out), 4):
                a = out[i + 3]
                if 0 < a < 255:
                    out[i:i + 3] = bytes(min(255, v * 255 // a) for v in out[i:i + 3])
    return width, height, bytes(out)


def _unfilter(raw, stride, height, n):
    out, prior = bytearray(), bytearray(stride)
    for y in range(height):
        at = y * (stride + 1)
        kind, row = raw[at], bytearray(raw[at + 1:at + 1 + stride])
        if kind == 1:
            for i in range(n, stride):
                row[i] = (row[i] + row[i - n]) & 255
        elif kind == 2:
            row = bytearray((a + b) & 255 for a, b in zip(row, prior))
        elif kind == 3:
            for i in range(stride):
                row[i] = (row[i] + (((row[i - n] if i >= n else 0) + prior[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a, c = (row[i - n], prior[i - n]) if i >= n else (0, 0)
                b = prior[i]
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif kind:
            raise ValueError("damaged: filter %d" % kind)
        out += row
        prior = row
    return out


def filled(width, height, rgba):
    """RGB bytes: what's see-through, as an icon's rounded corners, gets the
    color its row ends in; iOS would show it black."""
    rows, blank = [], []
    for y in range(height):
        row = rgba[y * width * 4:(y + 1) * width * 4]
        solid = [x for x in range(width) if row[x * 4 + 3] >= 250]
        if not solid:
            blank.append(y)
            rows.append(None)
            continue
        first, last = solid[0], solid[-1]
        out = bytearray()
        for x in range(width):
            a = row[x * 4 + 3]
            if a >= 250:
                out += row[x * 4:x * 4 + 3]
                continue
            under = row[(first if x < first else last if x > last else x) * 4:][:3] if x < first or x > last else b"\xff\xff\xff"
            out += bytes((v * a + u * (255 - a) + 127) // 255 for v, u in zip(row[x * 4:x * 4 + 3], under))
        rows.append(bytes(out))
    for y in blank:
        near = min((k for k in range(height) if rows[k] is not None and k not in blank), key=lambda k: abs(k - y), default=None)
        rows[y] = rows[near] if near is not None else b"\xff" * width * 3
    return b"".join(rows)


def resized(width, height, rgb, size):
    """An RGB picture made `size` px square: each pixel the mean of what it
    covers."""
    if width == height == size:
        return rgb
    out = bytearray()
    spans = lambda n: [(i * n // size, max(i * n // size + 1, -(-(i + 1) * n // size))) for i in range(size)]
    across = spans(width)
    for top, bottom in spans(height):
        lines = [rgb[y * width * 3:(y + 1) * width * 3] for y in range(top, bottom)]
        for left, right in across:
            n = (right - left) * len(lines)
            for c in range(3):
                out.append((sum(sum(l[left * 3 + c:right * 3:3]) for l in lines) + n // 2) // n)
    return bytes(out)


def encode(width, height, rgb):
    chunk = lambda kind, body: struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    rows = b"".join(b"\0" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))
    return SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")
