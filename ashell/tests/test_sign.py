"""Code signing: one-pass signatures (sizes, page hashes, special slots, a
CMS OpenSSL verifies), a whole app signed and packed and signed again,
PKCS#12 with OpenSSL both ways, DER, and (with SIBOOT_RUST, the rootshell
build's debug binary) the same IPA signed by its Rust code for comparison."""

import hashlib
import os
import plistlib
import struct
import subprocess
import sys
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from helpers import armv7, blob_at, fat, identity, macho, make_ipa, scratch, watch_macho

from siboot import der
from siboot.sign import bundle, codesign, macho as macho_mod, p12


def info(id, exe, extra=None):
    d = {"CFBundleIdentifier": id, "CFBundleExecutable": exe}
    d.update(extra or {})
    return plistlib.dumps(d)


def assert_pages(test, signed, name):
    """Every page hash of each slice of a signed binary is its bytes'."""
    if signed[:4] == b"\xca\xfe\xba\xbe":
        count = struct.unpack_from(">I", signed, 4)[0]
        slices = []
        for i in range(count):
            off, size = struct.unpack_from(">II", signed, 8 + i * 20 + 8)
            slices.append(signed[off:off + size])
    else:
        slices = [signed]
    for m in slices:
        cd = blob_at(m, 0)
        test.assertIsNotNone(cd, "%s is not signed" % name)
        hashes, pages, limit = (struct.unpack_from(">I", cd, o)[0] for o in (16, 28, 32))
        size = 1 << (12 if codesign.is_arm64_32(m) else 14)
        test.assertEqual((1 << cd[39], pages), (size, (limit + size - 1) // size), name)
        for i in range(pages):
            page = m[i * size:min((i + 1) * size, limit)]
            test.assertEqual(cd[hashes + i * 32:hashes + i * 32 + 32], hashlib.sha256(page).digest(),
                             "%s page %d" % (name, i))


class CodeSign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.id, cls.key_pem, cls.cert_der = identity()

    def test_signature_in_one_pass(self):
        """One pass gives a signature of the size its load command announces,
        page hashes of the final bytes, and a CMS OpenSSL verifies."""
        target = codesign.Target("com.example.test", {"get-task-allow": True}, b"info", b"resources")
        m = macho(0x48000)
        signed = codesign.sign_macho(m, target, self.id)
        thin = codesign.Thin(signed, len(signed))
        _, dataoff, datasize = thin.signature
        self.assertEqual(dataoff, len(m))
        self.assertEqual(dataoff + datasize, len(signed))
        self.assertEqual(thin.linkedit.fileoff + thin.linkedit.filesize, len(signed))
        cd = blob_at(signed, codesign.SLOT_CODEDIRECTORY)
        hashes, slots, limit = (struct.unpack_from(">I", cd, o)[0] for o in (16, 28, 32))
        self.assertEqual(limit, dataoff)
        assert_pages(self, signed, "binary")
        self.assertEqual(cd[hashes - 32:hashes], hashlib.sha256(b"info").digest())
        self.assertEqual(cd[hashes - 96:hashes - 64], hashlib.sha256(b"resources").digest())
        # Signed again: same size, the old signature replaced.
        again = codesign.sign_macho(signed, target, self.id)
        self.assertEqual(len(again), len(signed))
        wrapper = blob_at(signed, codesign.SLOT_SIGNATURE)
        d = scratch("cms")
        with open(os.path.join(d, "cd"), "wb") as f:
            f.write(cd)
        with open(os.path.join(d, "sig"), "wb") as f:
            f.write(wrapper[8:])
        r = subprocess.run(["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-noverify", "-in",
                            os.path.join(d, "sig"), "-content", os.path.join(d, "cd"), "-out", "/dev/null"],
                           capture_output=True, text=True)
        helpers.rmtree(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_fat_with_32_bit_slices(self):
        """BariStore's issue 31: WeChat's Frameworks/libsubstrate.dylib (armv7 and arm64)
        was refused as "a 32-bit binary". Its 64-bit slice is signed, the
        32-bit one left out (iOS runs none); one with no 64-bit slice, or a
        thin 32-bit one, is still refused."""
        target = codesign.Target("libsubstrate.dylib")
        arm64 = macho(0x8000)
        signed = codesign.sign_macho(fat(armv7(), arm64, armv7()), target, self.id)
        self.assertEqual(struct.unpack_from(">II", signed, 0), (0xCAFEBABE, 1))
        self.assertEqual(struct.unpack_from(">2I", signed, 8), (0x0100000C, 0))
        assert_pages(self, signed, "libsubstrate.dylib")
        alone = codesign.sign_macho(arm64, target, self.id)
        off, size = struct.unpack_from(">II", signed, 16)
        self.assertEqual(len(signed[off:off + size]), len(alone))
        for refused in (fat(armv7(), armv7()), armv7()):
            with self.assertRaises(codesign.SignError) as e:
                codesign.sign_macho(refused, target, self.id)
            self.assertEqual(str(e.exception), "this IPA contains a 32-bit binary; iOS 27 cannot run it")

    def test_the_watch_s_code(self):
        """BariStore's pull request 134: arm64_32, which an Apple Watch Series 4 to 8 or SE runs alone, is signed as the arm64 slice
        beside it, thin too; its 32-bit header, segments and commands stay whole."""
        target, came = codesign.Target("com.a.watch", {"get-task-allow": True}, b"info", b"resources"), watch_macho(0x8000)
        signed = codesign.sign_macho(fat(came, macho(0x8000), armv7()), target, self.id)
        slices = macho_mod.slices(signed)
        self.assertEqual([s[0] for s in slices], [codesign.CPU_ARM64_32, 0x0100000C])
        assert_pages(self, signed, "W")
        watch = signed[slices[0][2]:sum(slices[0][2:])]
        for m in (watch, codesign.sign_macho(came, target, self.id), codesign.sign_macho(watch, target, self.id)):
            assert_pages(self, m, "W")
            thin = codesign.Thin(m, len(m))
            _, at, size = thin.signature
            self.assertEqual((at, at + size), (len(came), len(m)))
            self.assertEqual(thin.linkedit.fileoff + thin.linkedit.filesize, len(m))
            self.assertGreaterEqual(thin.linkedit.vmsize, thin.linkedit.filesize)
            self.assertEqual(thin.uuid, "AB" * 16)
            self.assertEqual(m[0x1000:len(came)], came[0x1000:])
            self.assertEqual(plistlib.loads(codesign.entitlements_in(m[at:])), {"get-task-allow": True})
        self.assertEqual(len(codesign.sign_macho(watch, target, self.id)), len(watch))

    def test_a_signature_left_badly(self):
        """BariStore's issue 133: a plugin's library whose signature is not its end (bytes after it, a wrong length, none where the
        command says one is, cut off) is signed; nothing a load command names is lost, and a cut file is refused."""
        target = codesign.Target("WCDuoStyle.dylib")
        good = codesign.sign_macho(macho(0x8000), target, self.id)
        command, at, size = codesign.Thin(good, len(good)).signature
        linkedit = codesign.Thin(good, len(good)).linkedit

        def changed(data, *values):
            data = bytearray(data)
            for offset, kind, value in values:
                struct.pack_into(kind, data, offset, value)
            return bytes(data)
        longer = (linkedit.cmd_offset + 48, "<Q", linkedit.filesize + 16)
        for name, bad in (("bytes after it", good + bytes(16)), ("bytes after it, in __LINKEDIT", changed(good + bytes(16), longer)),
                          ("shorter than it is", changed(good, (command + 12, "<I", size - 8))),
                          ("longer than it is", changed(good, (command + 12, "<I", size + 8))),
                          ("cut off", good[:at + 100]), ("taken off", good[:at])):
            with self.subTest(name):
                self.assertEqual(codesign.sign_macho(bad, target, self.id)[:at], good[:at])
        for bad in (changed(good, (command + 8, "<Q", 0)), changed(good, (command + 8, "<Q", 0)) + bytes(16),
                    macho(0x8000) + bytes(16)):
            signed = codesign.sign_macho(bad, target, self.id)
            assert_pages(self, signed, "empty")
            thin = codesign.Thin(signed, len(signed))
            self.assertEqual(sum(thin.signature[1:]), len(signed))
        # A symbol table behind the old signature stays, and so does what stands before it.
        symbols = macho(0x8000)
        n = codesign._le32(symbols, 20)
        symbols = changed(symbols, (16, "<I", 3), (20, "<I", n + 24), (32 + n, "<I", 2), (36 + n, "<I", 24),
                          (40 + n, "<I", 0x8000), (44 + n, "<I", 4), (48 + n, "<I", 0xBFF0), (52 + n, "<I", 16))
        signed = codesign.sign_macho(symbols, target, self.id)
        self.assertEqual(codesign.Thin(signed, len(signed)).named, 0xC000)
        self.assertEqual(codesign.Thin(signed, len(signed)).signature[1], 0xC000)
        command = codesign.Thin(signed, len(signed)).signature[0]
        early = codesign.sign_macho(changed(signed, (command + 8, "<I", 0x9000)), target, self.id)
        self.assertEqual(early[0x8000:0xC000], signed[0x8000:0xC000])
        assert_pages(self, early, "behind")
        for cut in (symbols[:0xBFF8], signed[:0xBFF8], macho(0x8000)[:0xB000]):
            with self.assertRaisesRegex(codesign.SignError, "ends early"):
                codesign.sign_macho(cut, target, self.id)

    def test_what_is_code_and_what_only_starts_like_it(self):
        """A Java class starts with a fat binary's four bytes, and Spotify's IPA
        has an object file: neither is code iOS loads, so they are sealed as
        they are."""
        java = bytes.fromhex("cafebabe00000034") + b"\0" * 60
        thing = macho(0x8000)
        of_type = lambda n: thing[:12] + struct.pack("<I", n) + thing[16:]
        for data, code in ((thing, True), (fat(thing), True), (fat(armv7(), thing), True), (watch_macho(0x8000), True),
                           (of_type(codesign.MH_DYLIB), True), (of_type(codesign.MH_BUNDLE), True), (java, False),
                           (of_type(1), False), (of_type(10), False), (thing[:8], False), (b"text, no code at all", False)):
            self.assertIs(codesign.is_macho(data[:16]), code, data[:16])

    def test_der_entitlements(self):
        ent = {"b": True, "a": "x", "n": 3, "l": ["p", False], "d": {"z": 1}}
        e = codesign.der_entitlements(ent)
        t, rest = der.read(e)
        self.assertEqual((t.tag, len(rest)), (0x70, 0))
        version, body = der.children(t.content)
        self.assertEqual(version.raw, der.integer(1))
        keys = [der.children(kv.content)[0].content.decode() for kv in der.children(body.content)]
        self.assertEqual(keys, sorted(ent))


class Bundles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.id, _, _ = identity()

    def test_signs_and_packs_an_app(self):
        """An app with a framework, loose dylibs (one fat) and a resource,
        signed (thin binaries straight from the archive into the signed IPA),
        packed and read back; then the signed IPA signed again (its binaries
        carry a signature to replace)."""
        files = [
            ("Payload/A.app/Info.plist", info("com.a", "A"), 0o644),
            ("Payload/A.app/A", macho(0x8000), 0o755),
            ("Payload/A.app/res.txt", b"resource" * 5000, 0o644),
            ("Payload/A.app/Frameworks/libx.dylib", macho(0xC000), 0o755),
            ("Payload/A.app/Frameworks/libfat.dylib", fat(macho(0x8000)), 0o755),
            ("Payload/A.app/Frameworks/F.framework/Info.plist", info("com.f", "F"), 0o644),
            ("Payload/A.app/Frameworks/F.framework/F", macho(0x8000), 0o755),
        ]
        d = scratch("ipa")
        src, out_path, twice = (os.path.join(d, n) for n in ("in.ipa", "out.ipa", "twice.ipa"))
        make_ipa(src, files)
        reported = []
        ipa = bundle.Ipa(src, lambda done, total: reported.append(done * 100 // total))
        self.assertEqual(reported[-1], 100)
        plan = bundle.Plan(self.id, {"Payload/A.app": bundle.Signing("com.a.T", b"profile",
                                                                     {"application-identifier": "T.com.a.T"})})
        steps = []
        packing = bundle.sign(ipa, plan, out_path, lambda n, t: steps.append((n, t)))
        self.assertEqual(steps[-1], (2, 2))
        size = ipa.write(packing)
        self.assertEqual(size, os.path.getsize(out_path))
        again = bundle.Ipa(out_path)
        bundle.Ipa.write(again, bundle.sign(again, plan, twice))
        for archive in (out_path, twice):
            with zipfile.ZipFile(archive) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(len(z.namelist()), len(files) + 3, "the files, the profile and CodeResources ×2")
                for name in ("Payload/A.app/A", "Payload/A.app/Frameworks/libx.dylib",
                             "Payload/A.app/Frameworks/libfat.dylib", "Payload/A.app/Frameworks/F.framework/F"):
                    assert_pages(self, z.read(name), name)
        with zipfile.ZipFile(out_path) as z:
            read = lambda n: z.read(n)
            mode = lambda n: (z.getinfo(n).external_attr >> 16) & 0o777
            self.assertEqual(mode("Payload/A.app/A"), 0o755)
            plist = plistlib.loads(read("Payload/A.app/Info.plist"))
            self.assertEqual(plist["CFBundleIdentifier"], "com.a.T")
            res = plistlib.loads(read("Payload/A.app/_CodeSignature/CodeResources"))
            hash2 = lambda n: res["files2"][n]["hash2"]
            self.assertEqual(hash2("res.txt"), hashlib.sha256(b"resource" * 5000).digest())
            for n in ("Frameworks/libx.dylib", "Frameworks/F.framework/F",
                      "Frameworks/F.framework/_CodeSignature/CodeResources"):
                self.assertEqual(hash2(n), hashlib.sha256(read("Payload/A.app/" + n)).digest(), n)
            self.assertEqual(res["files"]["res.txt"], hashlib.sha1(b"resource" * 5000).digest())
            self.assertIsNotNone(blob_at(read("Payload/A.app/A"), codesign.SLOT_SIGNATURE))
            self.assertEqual(read("Payload/A.app/res.txt"), b"resource" * 5000)
        helpers.rmtree(d)

    def test_leaves_out_watch_apps_and_what_macos_added(self):
        """The Apple Watch app and macOS's AppleDouble files (one beside the
        app in Payload/, as in Nightflix's newest IPA) and __MACOSX/ are
        neither signed nor written; a ._ file that isn't AppleDouble stays."""
        double = bundle.APPLE_DOUBLE + b"\x00\x02\x00\x00" + b"\x00" * 40
        files = [
            ("Payload/A.app/Info.plist", info("com.a", "A"), 0o644),
            ("Payload/A.app/A", macho(0x8000), 0o755),
            ("Payload/._A.app", double, 0o644),
            ("Payload/A.app/._A", double, 0o644),
            ("__MACOSX/Payload/A.app/._Info.plist", double, 0o644),
            ("Payload/A.app/._legit", b"not AppleDouble", 0o644),
            ("Payload/A.app/Watch/W.app/Info.plist", info("com.a.watchkitapp", "W",
                                                          {"WKCompanionAppBundleIdentifier": "com.a"}), 0o644),
            ("Payload/A.app/Watch/W.app/W", macho(0x8000), 0o755),
            ("Payload/A.app/Watch/W.app/PlugIns/E.appex/Info.plist", info("com.a.watchkitapp.e", "E"), 0o644),
            ("Payload/A.app/Watch/W.app/PlugIns/E.appex/E", macho(0x8000), 0o755),
        ]
        d = scratch("left-out")
        src, out_path = os.path.join(d, "in.ipa"), os.path.join(d, "out.ipa")
        make_ipa(src, files)
        ipa = bundle.Ipa(src)
        self.assertEqual((ipa.leftovers, ipa.watch_apps), (3, ["W.app"]))
        self.assertEqual([b.dir for b in ipa.bundles()], ["Payload/A.app"])
        plan = bundle.Plan(self.id, {"Payload/A.app": bundle.Signing("com.a.T", b"profile",
                                                                     {"application-identifier": "T.com.a.T"})})
        ipa.write(bundle.sign(ipa, plan, out_path))
        with zipfile.ZipFile(out_path) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(sorted(z.namelist()), sorted([
                "Payload/A.app/A", "Payload/A.app/Info.plist", "Payload/A.app/._legit",
                "Payload/A.app/_CodeSignature/CodeResources", "Payload/A.app/embedded.mobileprovision"]))
            res = plistlib.loads(z.read("Payload/A.app/_CodeSignature/CodeResources"))
            self.assertEqual(sorted(res["files2"]), ["._legit", "embedded.mobileprovision"])
        helpers.rmtree(d)

    def test_links_out_of_the_app_and_special_modes_are_left_out(self):
        """A link only stays when reading it shows it leads somewhere in the
        app; setuid, setgid and sticky bits go."""
        inside = bundle.link_stays_inside
        self.assertTrue(all(inside(t, 1) for t in ("A", "Versions/Current/X", "../Shared", "./a", "../a/./b")))
        self.assertFalse(any(inside(t, 1) for t in ("", "/etc/passwd", "../../x", "a/../b", "a/../../x")))
        d = scratch("links")
        src, out_path = os.path.join(d, "in.ipa"), os.path.join(d, "out.ipa")
        link = 0o120777
        make_ipa(src, [
            ("Payload/A.app/Info.plist", info("com.a", "A"), 0o644),
            ("Payload/A.app/A", macho(0x8000), 0o106755),
            ("Payload/A.app/data", b"x", 0o104644),
            ("Payload/A.app/embedded.mobileprovision", b"../../Library/x", link),
            ("Payload/A.app/sub/up", b"../data", link),
            ("Payload/A.app/sub/out", b"../../data", link)])
        ipa = bundle.Ipa(src)
        self.assertEqual(ipa.stray_links, ["Payload/A.app/embedded.mobileprovision", "Payload/A.app/sub/out"])
        plan = bundle.Plan(self.id, {"Payload/A.app": bundle.Signing("com.a.T", b"profile",
                                                                     {"application-identifier": "T.com.a.T"})})
        ipa.write(bundle.sign(ipa, plan, out_path))
        with zipfile.ZipFile(out_path) as z:
            modes = {i.filename: i.external_attr >> 16 for i in z.infolist()}
            self.assertEqual(z.read("Payload/A.app/embedded.mobileprovision"), b"profile")
        self.assertEqual({n.rsplit("/", 1)[-1]: oct(m & 0o7777) for n, m in modes.items() if n.endswith(("/A", "data"))},
                         {"A": "0o755", "data": "0o644"})
        self.assertEqual([n for n, m in modes.items() if m & 0o170000 == 0o120000], ["Payload/A.app/sub/up"])
        helpers.rmtree(d)

    def test_an_app_with_a_watch_app_and_a_badly_signed_plugin(self):
        """BariStore's pull request 134 and issue 133, through the whole signing: arm64_32 kept thin and in a fat binary, a library
        whose signature is not its end signed, then all of it signed again."""
        watch, d = "Payload/A.app/Watch/W.app", scratch("watch")
        target = codesign.Target("x.dylib")
        make_ipa(os.path.join(d, "in.ipa"), [
            ("Payload/A.app/Info.plist", info("com.a", "A"), 0o644), ("Payload/A.app/A", macho(0x8000), 0o755),
            ("Payload/A.app/Frameworks/x.dylib", codesign.sign_macho(macho(0x8000), target, self.id) + bytes(16), 0o755),
            (watch + "/Info.plist", info("com.a.watch", "W", {"WKWatchKitApp": True, "WKCompanionAppBundleIdentifier": "com.a"}), 0o644),
            (watch + "/W", fat(watch_macho(0x8000), macho(0x8000)), 0o755),
            (watch + "/Frameworks/y.dylib", watch_macho(0x8000), 0o755)])
        plan = bundle.Plan(self.id, {n: bundle.Signing(i, b"profile", {"application-identifier": "T." + i})
                                     for n, i in (("Payload/A.app", "com.a.T"), (watch, "com.a.T.watch"))})
        for source, out in (("in.ipa", "out.ipa"), ("out.ipa", "twice.ipa")):
            ipa = bundle.Ipa(os.path.join(d, source), watch=True)
            ipa.write(bundle.sign(ipa, plan, os.path.join(d, out)))
            with zipfile.ZipFile(os.path.join(d, out)) as z:
                self.assertIsNone(z.testzip())
                w = z.read(watch + "/W")
                slices = macho_mod.slices(w)
                self.assertEqual([s[0] for s in slices], [codesign.CPU_ARM64_32, 0x0100000C])
                for s in slices:
                    assert_pages(self, w[s[2]:s[2] + s[3]], out)
                assert_pages(self, z.read(watch + "/Frameworks/y.dylib"), out)
                assert_pages(self, z.read("Payload/A.app/Frameworks/x.dylib"), out)

    def sign_files(self, files, new=None, change=lambda z: None):
        """The signed IPA of `files` as a ZipFile; `new`: identifiers by folder."""
        d = scratch("one")
        self.addCleanup(helpers.rmtree, d)
        src, out = os.path.join(d, "in.ipa"), os.path.join(d, "out.ipa")
        make_ipa(src, files)
        change(src)
        ipa = bundle.Ipa(src, watch=True)
        ipa.write(bundle.sign(ipa, bundle.Plan(self.id, {
            k: bundle.Signing(v, b"profile", {"application-identifier": "T." + v})
            for k, v in (new or {"Payload/A.app": "com.a.T"}).items()}), out))
        z = zipfile.ZipFile(out)
        self.addCleanup(z.close)
        return z

    def test_watch_apps_follow_the_new_identifiers(self):
        """BariStore's pull request 93: a watch app names its iPhone app and its extension names the watch app, by the
        identifiers they have now, also in an IPA another tool signed and left with the old ones."""
        app, watch = "Payload/A.app", "Payload/A.app/Watch/W.app"
        ext, widget = watch + "/PlugIns/E.appex", app + "/PlugIns/P.appex"
        new = {app: "com.a.T", watch: "com.a.T.watch", ext: "com.a.T.watch.ext", widget: "com.a.T.widget"}
        for named in ("com.a", "com.older"):
            extra = {app: {}, widget: {"NSExtension": {"NSExtensionAttributes": {"Kind": "x"}}},
                     watch: {"WKWatchKitApp": True, "WKCompanionAppBundleIdentifier": named},
                     ext: {"NSExtension": {"NSExtensionAttributes": {"WKAppBundleIdentifier": named + ".watch"}}}}
            files = []
            for d, more in extra.items():
                files += [(d + "/Info.plist", info(new[d].replace(".T", ""), "X", more), 0o644), (d + "/X", macho(0x8000), 0o755)]
            z = self.sign_files(files, new)
            read = {d: plistlib.loads(z.read(d + "/Info.plist")) for d in extra}
            self.assertEqual({d: p["CFBundleIdentifier"] for d, p in read.items()}, new)
            self.assertEqual(read[watch]["WKCompanionAppBundleIdentifier"], "com.a.T")
            self.assertEqual(read[ext]["NSExtension"]["NSExtensionAttributes"], {"WKAppBundleIdentifier": "com.a.T.watch"})
            self.assertEqual(read[widget]["NSExtension"], extra[widget]["NSExtension"])
            self.assertNotIn("WKCompanionAppBundleIdentifier", read[app])
            sealed = plistlib.loads(z.read(ext + "/_CodeSignature/CodeResources"))
            self.assertEqual(sealed["files"]["Info.plist"], hashlib.sha1(z.read(ext + "/Info.plist")).digest())

    def test_a_watch_app_iOS_would_refuse(self):
        """EeveeSpotify, 1.6.4: Remove extensions left the watch app, whose Siri extension iOS refuses beside an
        app without one."""
        app, watch = "Payload/A.app", "Payload/A.app/Watch/W.app"
        siri = lambda *i: {"NSExtension": {"NSExtensionPointIdentifier": "com.apple.intents-service",
                                           "NSExtensionAttributes": {"IntentsSupported": list(i)}}}
        widget = {"NSExtension": {"NSExtensionPointIdentifier": "com.apple.widgetkit-extension"}}

        def ipa(more):
            files = []
            for i, (d, extra) in enumerate(more.items()):
                files += [(d + "/Info.plist", info("com.a.%d" % i, "X", extra), 0o644), (d + "/X", macho(0x8000), 0o755)]
            d = scratch("watch")
            self.addCleanup(helpers.rmtree, d)
            make_ipa(os.path.join(d, "in.ipa"), files)
            return bundle.Ipa(os.path.join(d, "in.ipa"), watch=True)
        dirs = lambda i: {b.dir for b in i.bundles()}
        mine, theirs, clock = app + "/PlugIns/S.appex", watch + "/PlugIns/S.appex", watch + "/PlugIns/C.appex"
        full = {app: {}, mine: siri("Play", "Add"), watch: {}, theirs: siri("Play"), clock: widget}
        one = ipa(dict(full, **{app + "/com.apple.WatchPlaceholder/P.app": {}}))
        self.assertEqual(one.drop_unmatched_watch_siri(), [])
        # Kept, and iOS takes it as it is: a subset, by an extension or the app's own list, or no Siri at all.
        for more in (full, {app: {"INIntentsSupported": ["Play"]}, watch: {}, theirs: siri("Play")},
                     {app: {}, watch: {}, clock: widget}):
            one = ipa(more)
            self.assertEqual((one.drop_unmatched_watch_siri(), dirs(one)), ([], set(more)))
        # The app's Siri extension gone, or without one of the intents: the watch app stays without its own.
        for more in ({k: v for k, v in full.items() if k != mine}, dict(full, **{theirs: siri("Play", "Call")}),
                     dict(full, **{mine: widget, theirs: siri()})):
            one = ipa(more)
            self.assertEqual((one.drop_unmatched_watch_siri(), dirs(one)), ([watch], set(more) - {theirs}))
        one = ipa({app: {}, watch: {"INIntentsSupported": ["Play"], "WKWatchKitApp": True}})
        self.assertEqual(one.drop_unmatched_watch_siri(), [watch])
        kept = next(b for b in one.bundles() if b.dir == watch).info
        self.assertEqual(("INIntentsSupported" in kept, kept["WKWatchKitApp"]), (False, True))

    def test_peek_counts_and_refusals(self):
        d = scratch("peek")
        path = os.path.join(d, "a.ipa")
        make_ipa(path, [
            ("Payload/A.app/Info.plist", info("com.a", "A", {"CFBundleDisplayName": "Ä", "CFBundleShortVersionString":
                                                               "2.1"}), 0o644),
            ("Payload/A.app/A", macho(0x8000), 0o755),
            ("Payload/A.app/PlugIns/W.appex/Info.plist", info("com.a.w", "W"), 0o644),
            ("Payload/A.app/Watch/X.app/Info.plist", info("com.a.x", "X"), 0o644),
            ("Payload/A.app/Frameworks/F.framework/Info.plist", info("com.f", "F"), 0o644),
        ])
        p = bundle.peek(path)
        # The Watch app isn't counted: signing leaves it out.
        self.assertEqual((p.name, p.id, p.version, p.extensions, p.removable), ("Ä", "com.a", "2.1", 1, 1))
        junk = os.path.join(d, "junk.ipa")
        with open(junk, "wb") as f:
            f.write(os.urandom(300000))
        with self.assertRaises(bundle.BundleError) as e:
            bundle.peek(junk)
        self.assertEqual(str(e.exception), "This file is not an IPA.")
        helpers.rmtree(d)

    @unittest.skipUnless(helpers.RUST, "SIBOOT_RUST (the rootshell build's debug build) not set")
    def test_same_code_pages_as_main(self):
        """The IPA signed here and by the rootshell build's Rust code (`siboot dev sign`): the same
        bundles, and every binary's code pages hash the same past the first
        (which holds the load commands, whose signature size depends on how
        each writes its plists)."""
        d = scratch("rust")
        files = [
            ("Payload/A.app/Info.plist", info("com.a", "A"), 0o644),
            ("Payload/A.app/A", macho(0x30000), 0o755),
            ("Payload/A.app/Frameworks/libx.dylib", macho(0xC000), 0o755),
            ("Payload/A.app/PlugIns/W.appex/Info.plist", info("com.a.w", "W"), 0o644),
            ("Payload/A.app/PlugIns/W.appex/W", macho(0x10000), 0o755),
        ]
        src = os.path.join(d, "in.ipa")
        make_ipa(src, files)
        ident, key_pem, cert = identity()
        pk8 = os.path.join(d, "k.pk8")
        subprocess.run(["openssl", "pkcs8", "-topk8", "-nocrypt", "-in", key_pem, "-outform", "DER", "-out", pk8],
                       check=True)
        rust_out = os.path.join(d, "rust.ipa")
        r = subprocess.run([helpers.RUST, "dev", "sign", src, rust_out, cert, pk8, "TEAMID1234"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        ipa = bundle.Ipa(src)
        plan = bundle.Plan(ident)
        for b in ipa.bundles():
            if b.kind != bundle.FRAMEWORK:
                new = "%s.TEAMID1234" % b.id
                plan.bundles[b.dir] = bundle.Signing(new, b"profile", {
                    "application-identifier": "TEAMID1234." + new,
                    "com.apple.developer.team-identifier": "TEAMID1234", "get-task-allow": True})
        py_out = os.path.join(d, "py.ipa")
        ipa.write(bundle.sign(ipa, plan, py_out))
        with zipfile.ZipFile(rust_out) as zr, zipfile.ZipFile(py_out) as zp:
            self.assertEqual(sorted(zr.namelist()), sorted(zp.namelist()))
            for name in ("Payload/A.app/A", "Payload/A.app/Frameworks/libx.dylib",
                         "Payload/A.app/PlugIns/W.appex/W"):
                a, b = zr.read(name), zp.read(name)
                cda, cdb = blob_at(a, 0), blob_at(b, 0)
                pages = lambda cd: [cd[struct.unpack_from(">I", cd, 16)[0] + i * 32:][:32]
                                    for i in range(struct.unpack_from(">I", cd, 28)[0])]
                self.assertEqual(pages(cda)[1:], pages(cdb)[1:], name)
                self.assertEqual(cda[:8][:4], cdb[:4])
                ia, ib = plistlib.loads(zr.read("Payload/A.app/Info.plist")), plistlib.loads(
                    zp.read("Payload/A.app/Info.plist"))
                self.assertEqual(ia, ib)
        helpers.rmtree(d)


class P12(unittest.TestCase):
    def test_openssl_both_ways(self):
        """Ours opens with OpenSSL (its MAC checked: a wrong password is
        refused), and OpenSSL 3's opens here, with its password only."""
        d = scratch("p12")
        key, cert = os.path.join(d, "k.pem"), os.path.join(d, "c.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=Test", "-days",
                        "1", "-keyout", key, "-out", cert], check=True, capture_output=True)
        cert_der = subprocess.run(["openssl", "x509", "-in", cert, "-outform", "DER"], check=True,
                                  capture_output=True).stdout
        from cryptography.hazmat.primitives import serialization
        with open(key, "rb") as f:
            k = serialization.load_pem_private_key(f.read(), None)
        ours = os.path.join(d, "ours.p12")
        with open(ours, "wb") as f:
            f.write(p12.pkcs12(cert_der, k, "A1B2C3D4-MACHINE", "siboot"))
        r = subprocess.run(["openssl", "pkcs12", "-in", ours, "-passin", "pass:A1B2C3D4-MACHINE", "-nodes"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("friendlyName: siboot", r.stdout)
        self.assertIn("BEGIN PRIVATE KEY", r.stdout)
        self.assertNotEqual(subprocess.run(["openssl", "pkcs12", "-in", ours, "-passin", "pass:wrong", "-nodes"],
                                           capture_output=True).returncode, 0)
        with open(ours, "rb") as f:
            c, back = p12.open_p12(f.read(), "A1B2C3D4-MACHINE")
        self.assertEqual(c, cert_der)
        self.assertEqual(back.private_numbers(), k.private_numbers())
        theirs = os.path.join(d, "o.p12")
        subprocess.run(["openssl", "pkcs12", "-export", "-inkey", key, "-in", cert, "-passout", "pass:secret",
                        "-out", theirs], check=True, capture_output=True)
        with open(theirs, "rb") as f:
            data = f.read()
        self.assertEqual(p12.open_p12(data, "secret")[0], cert_der)
        with self.assertRaises(p12.P12Error):
            p12.open_p12(data, "wrong")
        with self.assertRaises(p12.P12Error):
            p12.open_p12(b"not a p12", "x")
        helpers.rmtree(d)


class TripleDes(unittest.TestCase):
    """Triple DES where `cryptography` 43+ keeps it (its `decrepit` module,
    the old name warning), and a 16-byte key as the 24 bytes it stands for
    (siboot X)."""

    def test_a_16_byte_key_and_no_warning(self):
        import warnings
        from cryptography.hazmat.primitives.ciphers import Cipher, modes
        from siboot import crypto
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        except ImportError:
            from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
        key, iv, plain = bytes(range(1, 17)), bytes(range(8)), b"two-key 3DES ok!"
        e = Cipher(TripleDES(key + key[:8]), modes.CBC(iv), backend=crypto.BACKEND).encryptor()
        data = e.update(plain) + e.finalize()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            self.assertEqual(crypto.des3_cbc_decrypt(key, iv, data), plain)
            self.assertEqual(crypto.des3_cbc_decrypt(key + key[:8], iv, data), plain)


class SideStoreP12(unittest.TestCase):
    """The archives SideStore sends for its certificate, SideInstaller's
    fixtures (rust-core/testdata/p12): one RSA-2048 key and a self-signed
    certificate, serial 5A3C9F01D2E4B6A8 (SideInstaller #130)."""

    SERIAL = "5A3C9F01D2E4B6A8"
    MACHINE_ID = "3A1F2C4B-5D6E-4F70-8192-A3B4C5D6E7F8"

    @staticmethod
    def fixture(name):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "p12", name), "rb") as f:
            return f.read()

    def assert_the_key(self, opened):
        from cryptography.hazmat.primitives import serialization
        cert, key = opened[0], opened[1]
        expected = serialization.load_der_private_key(self.fixture("key.pk8"), None)
        self.assertEqual(key.private_numbers(), expected.private_numbers())
        self.assertEqual(der.read(der.cert_info(cert).serial)[0].content.hex().upper(), self.SERIAL)

    def test_openssl_1_archive_with_its_password(self):
        """`openssl pkcs12 -export` with LibreSSL's defaults: RC2-40
        certificate bag, Triple-DES key bag, SHA-1 MAC (an AltSign build's
        shape)."""
        data = self.fixture("openssl.p12")
        self.assert_the_key(p12.open_p12(data, self.SERIAL))
        with self.assertRaises(p12.WrongPassword):
            p12.open_p12(data, "wrong")

    def test_falls_back_on_the_empty_password_for_an_altsign_archive(self):
        """SideStore 0.6.4 sends a certificate kept from 0.5.x with its
        machine identifier, but AltSign wrote it with the empty password."""
        data = self.fixture("altsign.p12")
        with self.assertRaises(p12.WrongPassword) as e:
            p12.open_p12(data, self.MACHINE_ID)
        self.assertIn("MAC", str(e.exception))
        opened = p12.open_p12_trying(data, [self.MACHINE_ID, ""])
        self.assert_the_key(opened)
        self.assertEqual(opened[2], "")

    def test_tries_the_passwords_in_turn_and_reports_the_first_failure(self):
        data = self.fixture("openssl.p12")
        opened = p12.open_p12_trying(data, ["wrong", "", self.SERIAL, "unused"])
        self.assert_the_key(opened)
        self.assertEqual(opened[2], self.SERIAL)
        with self.assertRaises(p12.WrongPassword):
            p12.open_p12_trying(data, ["wrong", "also wrong"])
        with self.assertRaises(p12.WrongPassword):
            p12.open_p12_trying(data, [])
        # Not a wrong password: no use trying the others.
        with self.assertRaises(p12.P12Error) as e:
            p12.open_p12_trying(b"not a p12", ["x", ""])
        self.assertNotIsInstance(e.exception, p12.WrongPassword)

    def test_sidesigns_unencrypted_archive_whatever_the_password(self):
        """SideStore 0.6.4's own (CodeSignKit's PKCS12Builder): no
        encryption, no MAC, a plain key bag."""
        data = self.fixture("sidesign.p12")
        for password in (self.SERIAL, "", "not it"):
            self.assert_the_key(p12.open_p12(data, password))
        self.assertEqual(p12.open_p12_trying(data, ["sent", ""])[2], "sent")

    def test_openssl_reads_the_fixtures_the_same_way(self):
        """The MAC check agrees with OpenSSL's (or LibreSSL's): the right
        password passes, a wrong one doesn't."""
        version = subprocess.run(["openssl", "version"], capture_output=True, text=True).stdout
        # OpenSSL 3 reads RC2 (altsign.p12's certificate bag) only with -legacy.
        legacy = ["-legacy"] if version.startswith("OpenSSL") and not version.startswith("OpenSSL 1.") else []
        d = scratch("p12-fixtures")
        for name, good in (("openssl.p12", self.SERIAL), ("altsign.p12", "")):
            path = os.path.join(d, name)
            with open(path, "wb") as f:
                f.write(self.fixture(name))
            read = ["openssl", "pkcs12"] + legacy + ["-in", path, "-nodes", "-noout", "-passin"]
            ok = subprocess.run(read + ["pass:" + good], capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            bad = subprocess.run(read + ["pass:wrong"], capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
        helpers.rmtree(d)


class Der(unittest.TestCase):
    def test_encoding_and_apple_root(self):
        self.assertEqual(der.oid("1.2.840.113549.1.1.11"), bytes.fromhex("06092a864886f70d01010b"))
        self.assertEqual(der.length(300), b"\x82\x01\x2c")
        t, rest = der.read(der.tlv(0x04, b"\1" * 300))
        self.assertEqual((len(t.content), len(rest)), (300, 0))
        with open(os.path.join(helpers.ROOT, "siboot", "certs", "AppleRootCA.cer"), "rb") as f:
            i = der.cert_info(f.read())
        self.assertEqual(der.name_value(i.subject, "2.5.4.3"), "Apple Root CA")
        self.assertEqual((i.not_before, i.not_after), (1146001236, 2054670036))
        t, _ = der.read(der.tlv(0x17, b"251121083000Z"))
        self.assertEqual(der.time(t), 1763713800)
        self.assertEqual(der.utc_time(1763713800), der.tlv(0x17, b"251121083000Z"))
        t, _ = der.read(der.tlv(0x18, b"20500101000000Z"))
        self.assertEqual(der.time(t), 2524608000)


if __name__ == "__main__":
    unittest.main()
