"""Mach-O code signatures, written the way the device-verified BariStore
signers did (and Apple's codesign does): an embedded SuperBlob with a
CodeDirectory v0x20400 (SHA-256, 16 KiB pages), the designated requirement,
XML + DER entitlements, and a detached CMS SignedData carrying Apple's
1.2.840.113635.100.9.1/.2 cdhash attributes."""

import hashlib
import plistlib
import struct
import time

from .. import crypto, der

PAGE_SHIFT = 14
PAGE = 1 << PAGE_SHIFT
# An Apple Watch's arm64_32 code is hashed by 4 KiB, as Apple's codesign hashes it: a page every kernel takes.
WATCH_PAGE_SHIFT = 12

LC_SEGMENT = 0x1
LC_SEGMENT_64 = 0x19
LC_CODE_SIGNATURE = 0x1D
LC_UUID = 0x1B
LC_SYMTAB, LC_DYSYMTAB, LC_DYLD_INFO, LC_NOTE = 0x2, 0xB, 0x22, 0x31
# The commands that name one piece of __LINKEDIT (linkedit_data_command), the signature's left out: split info, function
# starts, data in code, the libraries' requirements, the linker's hints, exports, fixups, atoms.
LINKEDIT_DATA = (0x1E, 0x26, 0x29, 0x2B, 0x2E, 0x33, 0x34, 0x36)
LC_BUILD_VERSION = 0x32
VERSION_MIN = {0x24: 1, 0x25: 2, 0x2F: 3, 0x30: 4}      # the older commands: macOS, iOS, tvOS, watchOS
MH_EXECUTE, MH_DYLIB, MH_BUNDLE = 2, 6, 8
CPU_ARCH_ABI64 = 0x01000000     # in a slice's CPU type: 64-bit code (arm64, x86_64)
CPU_ARM64_32 = 0x0200000C       # an Apple Watch's code: Series 4 to 8 and SE run no other, newer ones both

CSMAGIC_REQUIREMENT = 0xFADE0C00
CSMAGIC_REQUIREMENTS = 0xFADE0C01
CSMAGIC_CODEDIRECTORY = 0xFADE0C02
CSMAGIC_EMBEDDED_SIGNATURE = 0xFADE0CC0
CSMAGIC_ENTITLEMENTS = 0xFADE7171
CSMAGIC_DER_ENTITLEMENTS = 0xFADE7172
CSMAGIC_BLOBWRAPPER = 0xFADE0B01

SLOT_CODEDIRECTORY = 0
SLOT_INFO = 1
SLOT_REQUIREMENTS = 2
SLOT_RESOURCES = 3
SLOT_ENTITLEMENTS = 5
SLOT_DER_ENTITLEMENTS = 7
SLOT_SIGNATURE = 0x10000

MOST_COMMANDS = 4 << 20     # the most of a Mach-O's load commands siboot reads
ROOM = 8 << 10              # read after them: where a signature's goes, and what macho.py adds
ZERO_FILL = (0x1, 0xC, 0x12)        # kinds of section that take no room in the file

# The JIT requests an app makes of a debugger, as the little-endian words of
# their instructions: `brk #0xf00d` (StikDebug's universal.js) and `brk
# #0x69` (legacy.js). Found in an app's code, they say how to answer its JIT
# when StikDebug's lists do not name it (device/jit.py). From siboot X.
JIT_REQUESTS = ((b"\xa0\x01\x3e\xd4", "universal"), (b"\x20\x0d\x20\xd4", "legacy"))

THIN = b"\xcf\xfa\xed\xfe"
THIN_32 = b"\xce\xfa\xed\xfe"
MACHO_MAGICS = (THIN, b"\xfe\xed\xfa\xcf", THIN_32, b"\xfe\xed\xfa\xce", b"\xca\xfe\xba\xbe",
                b"\xca\xfe\xba\xbf")


class SignError(Exception):
    pass


def jit_requests(page, found):
    """Adds to `found` the kinds of JIT request (JIT_REQUESTS) whose
    instruction is in `page`, a piece of code that starts at a 4-byte
    boundary."""
    for word, kind in JIT_REQUESTS:
        at = -1 if kind in found else page.find(word)
        while at >= 0 and at & 3:
            at = page.find(word, at + 1)
        if at >= 0:
            found.add(kind)


class Identity:
    """What signs: the leaf certificate (DER), its chain, the key, the team."""

    def __init__(self, leaf, chain, key, team, common_name):
        self.leaf, self.chain, self.key, self.team, self.common_name = leaf, chain, key, team, common_name


class Target:
    """Per-binary inputs: identifier, entitlements (dict or None), the
    Info.plist and CodeResources bytes it seals (or None)."""

    def __init__(self, identifier, entitlements=None, info_plist=None, code_resources=None):
        self.identifier, self.entitlements = identifier, entitlements
        self.info_plist, self.code_resources = info_plist, code_resources


def is_thin(data):
    """A thin little-endian 64-bit Mach-O: signed as its bytes stream past
    (`sign_thin`); other kinds are signed in memory."""
    return data[:4] == THIN


def is_macho(data):
    """Code iOS loads: a program, a library or a bundle, thin or fat, by its
    first 16 bytes. Not a Java class, which starts as a fat one does (its
    version is where the number of slices would be), an object file or a
    dSYM's: those are sealed as any other file."""
    magic = bytes(data[:4])
    if magic not in MACHO_MAGICS or len(data) < 16:
        return False
    if magic[:2] == b"\xca\xfe":
        return 0 < struct.unpack_from(">I", data, 4)[0] <= 16
    return struct.unpack_from("<I" if magic[1:] == b"\xfa\xed\xfe" else ">I", data, 12)[0] in (
        MH_EXECUTE, MH_DYLIB, MH_BUNDLE)


def is_32bit(data):
    """A thin 32-bit Mach-O (armv7, armv7s, armv7k, arm64_32, i386)."""
    return bytes(data[:4]) in (THIN_32, b"\xfe\xed\xfa\xce")


def is_arm64_32(data):
    """A thin Mach-O of an Apple Watch's arm64_32 code."""
    return bytes(data[:4]) == THIN_32 and len(data) >= 8 and _le32(data, 4) == CPU_ARM64_32


def _le32(d, o):
    return struct.unpack_from("<I", d, o)[0]


def _le64(d, o):
    return struct.unpack_from("<Q", d, o)[0]


class _Segment:
    def __init__(self, vmsize, fileoff, filesize, cmd_offset):
        self.vmsize, self.fileoff, self.filesize, self.cmd_offset = vmsize, fileoff, filesize, cmd_offset


class Thin:
    """A thin Mach-O's header: its first bytes (`read_head`) and its size.
    64-bit code, or an Apple Watch's arm64_32, whose header and segments are
    the 32-bit ones."""

    def __init__(self, head, length):
        if len(head) < 32:
            raise SignError("truncated Mach-O")
        self.watch = is_arm64_32(head)
        if is_32bit(head) and not self.watch:
            raise SignError("this IPA contains a 32-bit binary; iOS 27 cannot run it")
        if head[:4] != THIN and not self.watch:
            raise SignError("not a little-endian 64-bit Mach-O")
        self.head, self.len = head, length
        self.filetype, self.ncmds, self.sizeofcmds = _le32(head, 12), _le32(head, 16), _le32(head, 20)
        self.start = 28 if self.watch else 32       # where its load commands start
        # Of a segment's command: how its numbers are read, where its vmsize, fileoff, filesize and count of sections
        # are, where the sections start, how long each is, and where its offset and its flags are in it.
        number, at_vmsize, at_fileoff, at_filesize, at_count, at_sections, section, at_offset, at_flags = \
            (_le32, 28, 32, 36, 48, 56, 68, 40, 56) if self.watch else (_le64, 32, 40, 48, 64, 72, 80, 48, 64)
        self.sizes = ("<I" if self.watch else "<Q", at_vmsize, at_filesize)
        end = self.start + self.sizeofcmds
        if end > len(head):
            raise SignError("Mach-O load commands run past the file")
        text = linkedit = None
        last, first_section, self.signature, self.uuid = 0, None, None, None
        self.named = 0      # where the last piece of the file a command names ends, the signature left out
        off = self.start
        for _ in range(self.ncmds):
            if off + 8 > end:
                raise SignError("truncated load command")
            cmd, size = _le32(head, off), _le32(head, off + 4)
            if size < 8 or off + size > end:
                raise SignError("bad load command size")
            if cmd == (LC_SEGMENT if self.watch else LC_SEGMENT_64) and size >= at_sections:
                name = bytes(head[off + 8:off + 24])
                seg = _Segment(number(head, off + at_vmsize), number(head, off + at_fileoff),
                               number(head, off + at_filesize), off)
                if seg.filesize > 0:
                    last = max(last, seg.fileoff)
                sections = _le32(head, off + at_count)
                starts = [seg.fileoff] if not sections and seg.filesize else []
                for i in range(sections):
                    s = off + at_sections + i * section
                    if s + section > off + size:
                        break
                    if _le32(head, s + at_flags) & 0xFF not in ZERO_FILL:
                        starts.append(_le32(head, s + at_offset))
                first_section = min([o for o in starts + [first_section] if o], default=None)
                if name.startswith(b"__TEXT\0"):
                    text = seg
                elif name.startswith(b"__LINKEDIT\0"):
                    linkedit = seg
            elif cmd == LC_CODE_SIGNATURE and size >= 16:
                self.signature = (off, _le32(head, off + 8), _le32(head, off + 12))
            elif cmd == LC_UUID and size >= 24:
                self.uuid = bytes(head[off + 8:off + 24]).hex().upper()
            else:
                self.named = max([self.named] + [at + n for at, n in self._pieces(off, cmd, size) if at and n])
            off += size
        if text is None:
            raise SignError("no __TEXT segment")
        if linkedit is None:
            raise SignError("no __LINKEDIT segment")
        self.text, self.linkedit, self.last_fileoff, self.first_section = text, linkedit, last, first_section

    def _pieces(self, off, cmd, size):
        """[(where, how long)] of what a load command names in __LINKEDIT."""
        n = lambda i: _le32(self.head, off + i)
        if cmd in LINKEDIT_DATA and size >= 16:
            return [(n(8), n(12))]
        if cmd == LC_SYMTAB and size >= 24:
            return [(n(8), n(12) * (12 if self.watch else 16)), (n(16), n(20))]
        if cmd == LC_DYSYMTAB and size >= 80:
            # Contents, modules, references, indirect symbols, relocations.
            return [(n(at), n(at + 4) * each) for at, each in (
                (32, 8), (40, 52 if self.watch else 56), (48, 4), (56, 4), (64, 8), (72, 8))]
        if cmd & 0x7FFFFFFF == LC_DYLD_INFO and size >= 48:
            return [(n(at), n(at + 4)) for at in range(8, 48, 8)]
        if cmd == LC_NOTE and size >= 40:
            return [(_le64(self.head, off + 24), _le64(self.head, off + 32))]
        return []

    def platform(self):
        """The system it was made for (2 iOS, 3 tvOS, 4 watchOS, 7 iOS's
        simulator…); None when it doesn't say."""
        off = self.start
        for _ in range(self.ncmds):
            cmd, size = _le32(self.head, off), _le32(self.head, off + 4)
            if cmd == LC_BUILD_VERSION and size >= 24:
                return _le32(self.head, off + 8)
            if cmd in VERSION_MIN:
                return VERSION_MIN[cmd]
            off += size
        return None

    def code_end(self):
        """Where the code to sign ends and its signature goes: over the one it
        has. Tools that change a library often leave that one badly: with bytes
        after it, shorter than the file, empty, or cut off (BariStore's issue
        133, a WeChat plugin). It's replaced all the same when nothing a load
        command names is behind it, as ldid and SideStore do; bytes after
        __LINKEDIT, which nothing loads, are left out."""
        if self.linkedit.fileoff != self.last_fileoff:
            raise SignError("__LINKEDIT is not the last segment; this binary cannot be re-signed safely")
        end = self.linkedit.fileoff + self.linkedit.filesize
        if self.signature:
            _, dataoff, datasize = self.signature
            if dataoff + datasize == self.len == end:
                return dataoff
            if self.linkedit.fileoff <= dataoff <= self.len and self.named <= dataoff:
                return dataoff
        if max(end, self.named) > self.len:
            raise SignError("the binary ends early")
        return max(end, self.named)

    def patched(self, dataoff, datasize):
        """The head with the load commands announcing a signature of
        `datasize` bytes at `dataoff`."""
        d = bytearray(self.head)
        if self.signature:
            off = self.signature[0]
            struct.pack_into("<II", d, off + 8, dataoff, datasize)
        else:
            at = self.start + self.sizeofcmds
            if self.first_section is None or self.first_section < at + 16 or len(d) < at + 16:
                raise SignError("no room for a signature load command")
            struct.pack_into("<II", d, 16, self.ncmds + 1, self.sizeofcmds + 16)
            struct.pack_into("<IIII", d, at, LC_CODE_SIGNATURE, 16, dataoff, datasize)
        size = (dataoff - self.linkedit.fileoff) + datasize
        vmsize = max(self.linkedit.vmsize, (size + 16383) & ~16383)
        number, at_vmsize, at_filesize = self.sizes
        struct.pack_into(number, d, self.linkedit.cmd_offset + at_vmsize, vmsize)
        struct.pack_into(number, d, self.linkedit.cmd_offset + at_filesize, size)
        return bytes(d)


def entitlements_in(signature):
    """The entitlements plist (bytes) in a code signature's SuperBlob, or
    None."""
    try:
        magic, _, count = struct.unpack_from(">III", signature, 0)
        if magic != CSMAGIC_EMBEDDED_SIGNATURE:
            return None
        for i in range(min(count, 64)):
            slot, off = struct.unpack_from(">II", signature, 12 + i * 8)
            if slot == SLOT_ENTITLEMENTS:
                magic, length = struct.unpack_from(">II", signature, off)
                return signature[off + 8:off + length] if magic == CSMAGIC_ENTITLEMENTS else None
    except struct.error:
        pass
    return None


def macho_uuid(data):
    """The UUID of a thin Mach-O (its first bytes are enough)."""
    try:
        return Thin(data, len(data)).uuid
    except SignError:
        return None


def read_exact(f, n):
    """Up to `n` bytes, fewer only at the end."""
    parts, got = [], 0
    while got < n:
        piece = f.read(n - got)
        if not piece:
            break
        parts.append(piece)
        got += len(piece)
    return b"".join(parts)


def read_head(f, length, first=b""):
    """A thin Mach-O's first bytes, from `f` (at its start, after `first`;
    `length` bytes in all): a page at least, and its load commands with room
    for more."""
    head = bytes(first)
    want = min(length, PAGE)
    if len(head) < want:
        head += read_exact(f, want - len(head))
    if len(head) >= 24:
        commands = min(32 + _le32(head, 20) + ROOM, length, MOST_COMMANDS)
        if len(head) < commands:
            head += read_exact(f, commands - len(head))
    return head


def head_of(data):
    """The same first bytes of a thin Mach-O that's whole in memory."""
    return read_head(_Bytes(data), len(data))


def first_head(f, length):
    """A Mach-O's first 64-bit architecture, from `f` at its start: (its first
    bytes, as `read_head` gives them, and its size). An old library's 32-bit
    ones come first, and nothing here runs them."""
    first = read_exact(f, 4)
    if first in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        wide = first[3] == 0xBF
        fat = first + read_exact(f, 4)
        count = struct.unpack_from(">I", fat, 4)[0] if len(fat) == 8 else 0
        step = 32 if wide else 20
        if not 0 < count <= 16:
            raise SignError("bad fat header")
        fat += read_exact(f, step * count)
        if len(fat) < 8 + step * count:
            raise SignError("the binary is cut short")
        listed = [struct.unpack_from(">IIQQ" if wide else ">IIII", fat, 8 + i * step) for i in range(count)]
        _, _, at, length = next((s for s in listed if s[0] & CPU_ARCH_ABI64), listed[0])
        if at < len(fat):
            raise SignError("bad fat header")
        for skipped in range(len(fat), at, 1 << 20):
            read_exact(f, min(1 << 20, at - skipped))
        first = read_exact(f, 4)
    return read_head(f, length, first), length


def first_slice(data):
    """The first bytes of a Mach-O's first architecture, from a whole file or
    from the first bytes of a thin one."""
    return data if is_thin(data) else first_head(_Bytes(data), len(data))[0]


def _blob(magic, payload):
    return struct.pack(">II", magic, len(payload) + 8) + payload


def _padded(raw):
    out = struct.pack(">I", len(raw)) + raw
    return out + b"\0" * (-len(out) % 4)


def requirements(identifier, common_name):
    """identifier "X" and anchor apple generic and certificate
    leaf[subject.CN] = "CN" and certificate 1[field.1.2.840.113635.100.6.2.1]
    exists"""
    wwdr = bytes((0x2A, 0x86, 0x48, 0x86, 0xF7, 0x63, 0x64, 0x06, 0x02, 0x01))
    w = lambda *v: struct.pack(">%dI" % len(v), *v)
    e = (w(1) + w(6, 2) + _padded(identifier.encode()) + w(6, 15) + w(6, 11, 0) + _padded(b"subject.CN") + w(1)
         + _padded(common_name.encode()) + w(14, 1) + _padded(wwdr) + w(0))
    inner = _blob(CSMAGIC_REQUIREMENT, e)
    return w(CSMAGIC_REQUIREMENTS, 20 + len(inner), 1, 3, 20) + inner


def plist_xml(value):
    """XML plist, keys sorted (recursively), as codesign writes plists."""
    return plistlib.dumps(value, fmt=plistlib.FMT_XML, sort_keys=True)


def _der_value(v):
    if isinstance(v, bool):
        return der.tlv(0x01, b"\xff" if v else b"\0")
    if isinstance(v, str):
        return der.utf8(v)
    if isinstance(v, int):
        if v < 0:
            raise SignError("negative entitlement integer")
        return der.integer(v)
    if isinstance(v, (bytes, bytearray)):
        return der.octets(v)
    if isinstance(v, list):
        return der.tlv(0x30, b"".join(_der_value(i) for i in v))
    if isinstance(v, dict):
        return der.tlv(0xB0, _der_entries(v))
    raise SignError("entitlement value %r cannot be encoded" % (v,))


def _der_entries(d):
    return b"".join(der.seq(der.utf8(k), _der_value(d[k])) for k in sorted(d))


def der_entitlements(d):
    return der.tlv(0x70, der.integer(1) + der.tlv(0xB0, _der_entries(d)))


def code_directory(identifier, team, code_limit, specials, pages, exec_base, exec_limit, exec_flags,
                   page_shift=PAGE_SHIFT):
    ident = identifier.encode() + b"\0"
    team_bytes = team.encode() + b"\0" if team else b""
    highest = max(specials) if specials else 0
    header = 0x58
    team_offset = header + len(ident) if team else 0
    hash_offset = header + len(ident) + len(team_bytes) + highest * 32
    total = hash_offset + len(pages) * 32
    d = struct.pack(">9I", CSMAGIC_CODEDIRECTORY, total, 0x20400, 0, hash_offset, header, highest, len(pages),
                    code_limit)
    d += bytes((32, 2, 0, page_shift)) + struct.pack(">4I", 0, 0, team_offset, 0)
    d += struct.pack(">4Q", 0, exec_base, exec_limit, exec_flags)
    d += ident + team_bytes
    d += b"".join(specials.get(slot, b"\0" * 32) for slot in range(highest, 0, -1))
    return d + b"".join(pages)


def superblob(blobs):
    blobs = sorted(blobs, key=lambda b: b[0])
    index_size = 12 + 8 * len(blobs)
    index, body = b"", b""
    for slot, payload in blobs:
        index += struct.pack(">II", slot, index_size + len(body))
        body += payload
    return struct.pack(">III", CSMAGIC_EMBEDDED_SIGNATURE, index_size + len(body), len(blobs)) + index + body


def _attribute(oid, *values):
    return der.seq(der.oid(oid), der.set_of(*values))


def _algorithm(oid):
    return der.seq(der.oid(oid), der.null())


def cms(cd, identity, sign=True):
    """Detached CMS SignedData over the CodeDirectory. `sign` False: the same
    structure with a blank signature, to learn its size without the RSA
    operation (an RSA signature is as long as the key, the time a
    fixed-width UTCTime: the size never depends on what is signed)."""
    digest = hashlib.sha256(cd).digest()
    info = der.cert_info(identity.leaf)
    issuer_and_serial = der.seq(info.issuer, info.serial)
    cdhashes = plist_xml({"cdhashes": [digest[:20]]})
    attributes = sorted([
        _attribute("1.2.840.113549.1.9.3", der.oid("1.2.840.113549.1.7.1")),
        _attribute("1.2.840.113549.1.9.5", der.utc_time(int(time.time()))),
        _attribute("1.2.840.113549.1.9.4", der.octets(digest)),
        _attribute("1.2.840.113635.100.9.2", der.seq(der.oid("2.16.840.1.101.3.4.2.1"), der.octets(digest))),
        _attribute("1.2.840.113635.100.9.1", der.octets(cdhashes)),
    ])
    signed = der.set_of(*attributes)
    signature = crypto.rsa_sign_sha256(identity.key, signed) if sign else b"\0" * ((identity.key.key_size + 7) // 8)
    signer = der.seq(der.integer(1), issuer_and_serial, _algorithm("2.16.840.1.101.3.4.2.1"),
                     der.ctx(0, b"".join(attributes)), _algorithm("1.2.840.113549.1.1.1"), der.octets(signature))
    certs = sorted([identity.leaf] + list(identity.chain))
    signed_data = der.seq(der.integer(1), der.set_of(_algorithm("2.16.840.1.101.3.4.2.1")),
                          der.seq(der.oid("1.2.840.113549.1.7.1")), der.ctx(0, b"".join(certs)), der.set_of(signer))
    return der.seq(der.oid("1.2.840.113549.1.7.2"), der.ctx(0, signed_data))


def sign_thin(f, length, target, identity, out, first=b"", changed=None):
    """Signs one architecture in one pass, as its `length` bytes come from
    `f` (`first` already read from it), writing the signed file to `out` as
    it goes; returns the signature (its SuperBlob). The signature's size is
    known before any page is hashed (the CMS has the same size whatever it
    signs), so the header that announces it is written first, every page
    hashed once on its way out, and one RSA signature made. Only the header
    and the page hashes are kept: a big binary is never whole in memory.
    `changed`: its first bytes with other load commands (macho.py), signed in
    place of its own."""
    head = read_head(f, length, first)
    if changed is not None:
        head = changed + head[len(changed):]
    mach = Thin(head, length)
    code_end = mach.code_end()
    dataoff = (code_end + 15) & ~15
    sha = lambda b: hashlib.sha256(b).digest()
    req = requirements(target.identifier, identity.common_name)
    specials = {SLOT_REQUIREMENTS: sha(req)}
    if target.info_plist is not None:
        specials[SLOT_INFO] = sha(target.info_plist)
    if target.code_resources is not None:
        specials[SLOT_RESOURCES] = sha(target.code_resources)
    blobs = [(SLOT_REQUIREMENTS, req)]
    flags = 0
    ent = target.entitlements
    if ent is not None:
        xml = _blob(CSMAGIC_ENTITLEMENTS, plist_xml(ent))
        der_ent = _blob(CSMAGIC_DER_ENTITLEMENTS, der_entitlements(ent))
        specials[SLOT_ENTITLEMENTS], specials[SLOT_DER_ENTITLEMENTS] = sha(xml), sha(der_ent)
        blobs += [(SLOT_ENTITLEMENTS, xml), (SLOT_DER_ENTITLEMENTS, der_ent)]
    if mach.filetype == MH_EXECUTE:
        flags = 1
        if ent is not None:
            if ent.get("com.apple.private.amfi.can-load-cdhash") is True:
                flags |= 0x100
            if ent.get("com.apple.private.amfi.can-execute-cdhash") is True:
                flags |= 0x200
    exec_base, exec_limit = mach.text.fileoff, mach.text.fileoff + mach.text.filesize
    if dataoff > 0xFFFFFFFF:
        raise SignError("the binary is too big to sign")
    team = identity.team

    def directory(pages):
        return code_directory(target.identifier, team, dataoff, specials, pages, exec_base, exec_limit, flags, shift)

    shift = WATCH_PAGE_SHIFT if mach.watch else PAGE_SHIFT
    pages = (dataoff + (1 << shift) - 1) >> shift
    blank = directory([b"\0" * 32] * pages)
    wrapper_len = 8 + len(cms(blank, identity, False))
    size = (12 + 8 * (len(blobs) + 2) + len(blank) + wrapper_len + sum(len(b) for _, b in blobs) + 15) & ~15
    patched = mach.patched(dataoff, size)
    # The signed file up to its signature, a page at a time: the patched
    # head, the original's bytes after it up to `code_end`, zeros.
    head = memoryview(patched)[:min(len(patched), code_end)]
    body = max(0, code_end - len(patched))
    hashes = []
    for i in range(pages):
        want = min(dataoff - (i << shift), 1 << shift)
        n = min(want, len(head))
        page = bytes(head[:n])
        head = head[n:]
        if n < want and body > 0:
            more = min(want - n, body)
            got = read_exact(f, more)
            if len(got) != more:
                raise SignError("the binary ends early")
            page += got
            body -= more
        if len(page) < want:
            page += b"\0" * (want - len(page))
        hashes.append(sha(page))
        out.write(page)
    cd = directory(hashes)
    blobs.append((SLOT_SIGNATURE, _blob(CSMAGIC_BLOBWRAPPER, cms(cd, identity, True))))
    blobs.append((SLOT_CODEDIRECTORY, cd))
    sb = superblob(blobs)
    sb += b"\0" * (-len(sb) % 16)
    if len(sb) != size:
        raise SignError("the signature of %s came out at %d bytes, not %d" % (target.identifier, len(sb), size))
    out.write(sb)
    return sb


class _Bytes:
    def __init__(self, data):
        self.data, self.at = memoryview(data), 0

    def read(self, n):
        piece = self.data[self.at:self.at + n]
        self.at += len(piece)
        return bytes(piece)


class _Collect:
    def __init__(self):
        self.parts = []

    def write(self, b):
        self.parts.append(b)


def _sign_in_memory(data, target, identity):
    out = _Collect()
    sign_thin(_Bytes(data), len(data), target, identity, out)
    return b"".join(out.parts)


def sign_macho(data, target, identity):
    """Signs a thin or fat (32-bit header) Mach-O in memory. A fat one's 32-bit
    slices are left out, as `lipo -remove` would: iOS has run no 32-bit code
    since iOS 11, and old tweak libraries carry an armv7 slice beside their
    arm64 one (BariStore's issue 31). An Apple Watch's arm64_32 one is signed
    beside the arm64 one."""
    if len(data) < 4:
        raise SignError("empty binary")
    magic = struct.unpack_from(">I", data, 0)[0]
    if magic == 0xCAFEBABF:
        raise SignError("64-bit fat binaries are not supported")
    if magic != 0xCAFEBABE:
        return _sign_in_memory(data, target, identity)
    count = struct.unpack_from(">I", data, 4)[0]
    if not 0 < count <= 16 or len(data) < 8 + count * 20:
        raise SignError("bad fat header")
    slices = []
    for i in range(count):
        cpu, sub, off, size, align = struct.unpack_from(">5I", data, 8 + i * 20)
        if off + size > len(data):
            raise SignError("fat slice runs past the file")
        if not is_32bit(data[off:off + 4]) or is_arm64_32(data[off:off + 8]):
            slices.append((cpu, sub, max(align, 4), _sign_in_memory(data[off:off + size], target, identity)))
    if not slices:
        raise SignError("this IPA contains a 32-bit binary; iOS 27 cannot run it")
    count = len(slices)
    pos = 8 + count * 20
    placed = []
    for _, _, align, d in slices:
        boundary = 1 << align
        pos = (pos + boundary - 1) & ~(boundary - 1)
        placed.append(pos)
        pos += len(d)
    out = bytearray(struct.pack(">II", 0xCAFEBABE, count))
    for (cpu, sub, align, d), at in zip(slices, placed):
        out += struct.pack(">5I", cpu, sub, at, len(d), align)
    for (_, _, _, d), at in zip(slices, placed):
        out += b"\0" * (at - len(out))
        out += d
    return bytes(out)
