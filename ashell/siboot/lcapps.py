"""LiveContainer's apps (Tools › JIT › In LiveContainer, `siboot openjit lc
APP`), read on the iPhone through house_arrest as LiveContainer lists them
(LiveContainerSwiftUIApp.swift, LCAppInfo.m; LiveContainer/LiveContainer):
each folder Documents/Applications/*.app, its Info.plist and LCAppInfo.plist.
Its hidden and locked apps are left out (LiveContainer asks for Face ID
before it shows or opens them), and so are the apps it shares with
LiveContainer2 and 3: they are in its app group, which house_arrest doesn't
open.

An app runs with JIT as LiveContainer's own JIT launch does: LiveContainer
started under the debugger with the app's folder as its `selected` setting,
which LiveContainerMain (LCBootstrap.m) reads before anything else; here the
launch argument `-selected FOLDER` (NSUserDefaults reads its arguments
first), so the app opens at once, with no LiveContainer screen in between. An
app LiveContainer never ran gets its data container first, as LiveContainer's
own run does (`give_container`)."""

import base64
import io
import json
import plistlib
import random
import time
import uuid

from . import state
from .log import line as log

APPS = "/Documents/Applications"
DATA = "/Documents/Data/Application"
KEYCHAIN_GROUPS = 128   # LiveContainer's SharedModel.keychainAccessGroupCount
MOST = 4 << 20
SAVED = "lc-apps.json"
PREFIX = "lc:"          # an app inside LiveContainer in Tools › JIT's saved scripts: "lc:" and its identifier


def _plist(afc, path):
    from .device import services
    try:
        d = plistlib.loads(afc.read_file(path, MOST))
    except (services.ServiceError, ValueError, plistlib.InvalidFileException):
        return None
    except Exception as e:  # an XML plist that doesn't parse
        log("livecontainer: %s not read: %s" % (path, e))
        return None
    return d if isinstance(d, dict) else None


def entry(folder, info, lc):
    """An app as the page gets it, from its Info.plist and LCAppInfo.plist
    (LCAppInfo.m's bundleIdentifier, displayName, version)."""
    s = lambda d, k: d.get(k) if isinstance(d.get(k), str) else ""
    bundle_id = (s(lc, "LCOrignalBundleIdentifier") if lc.get("doUseLCBundleId") is True else "") \
        or s(info, "CFBundleIdentifier")
    return {"folder": folder, "bundle_id": bundle_id,
            "name": s(info, "CFBundleDisplayName") or s(info, "CFBundleName") or s(info, "CFBundleExecutable") or folder,
            "version": s(info, "CFBundleShortVersionString") or s(info, "CFBundleVersion"),
            "jit": lc.get("isJITNeeded") is True, "script": bool(s(lc, "jitLaunchScriptJs"))}


def shown(lc):
    return lc.get("isHidden") is not True and lc.get("isLocked") is not True


def read(afc):
    """The apps in LiveContainer's own Documents (`afc` rooted in its
    container), by name."""
    from .device import services
    try:
        folders = afc.read_dir(APPS)
    except services.ServiceError:
        return []
    out = []
    for folder in sorted(folders, key=str.casefold):
        if not folder.endswith(".app"):
            continue
        base = "%s/%s" % (APPS, folder)
        info = _plist(afc, base + "/Info.plist")
        if info is None:
            continue
        lc = _plist(afc, base + "/LCAppInfo.plist") or {}
        if not shown(lc):
            continue
        a = entry(folder, info, lc)
        if a["bundle_id"]:
            out.append(a)
    return sorted(out, key=lambda a: a["name"].casefold())


def find(afc, bundle_id, before=()):
    """The app with `bundle_id` (as LiveContainer names it, in any case), read
    anew: its folder as last seen first, else every folder; None when
    LiveContainer doesn't have it (or hides or locks it)."""
    want = bundle_id.strip().lower()
    for a in before:
        if a.get("bundle_id", "").lower() == want:
            found = _one(afc, a["folder"], want)
            if found:
                return found
    for a in read(afc):
        if a["bundle_id"].lower() == want:
            return a
    return None


def _one(afc, folder, want):
    base = "%s/%s" % (APPS, folder)
    info = _plist(afc, base + "/Info.plist")
    lc = _plist(afc, base + "/LCAppInfo.plist") or {}
    if info is None or not shown(lc):
        return None
    a = entry(folder, info, lc)
    return a if a["bundle_id"].lower() == want else None


def script(afc, folder):
    """The JIT script the user gave an app in LiveContainer's own settings,
    which keep it in Base64 (LCAppSettingsView.swift); "" without one."""
    lc = _plist(afc, "%s/%s/LCAppInfo.plist" % (APPS, folder)) or {}
    try:
        return base64.b64decode(lc.get("jitLaunchScriptJs") or "").decode("utf-8")
    except (ValueError, TypeError):
        log("livecontainer: the JIT script of %s can't be read" % folder)
        return ""


def icon(afc, folder):
    """An app's icon, the biggest file its Info.plist names; b"" for one that
    has it only in its Assets.car."""
    from .device import services
    base = "%s/%s" % (APPS, folder)
    info = _plist(afc, base + "/Info.plist") or {}
    icons = info.get("CFBundleIcons") if isinstance(info.get("CFBundleIcons"), dict) else {}
    first = icons.get("CFBundlePrimaryIcon") if isinstance(icons.get("CFBundlePrimaryIcon"), dict) else {}
    names = first.get("CFBundleIconFiles") or info.get("CFBundleIconFiles") or []
    names = [n.removesuffix(".png") for n in names if isinstance(n, str)] if isinstance(names, list) else []
    try:
        there = [f for f in afc.read_dir(base) if f.endswith(".png") and "~ipad" not in f]
        for name in reversed(names):        # the biggest is named last
            for end in ("@3x.png", "@2x.png", ".png"):
                file = next((f for f in there if f == name + end), None)
                if file:
                    return afc.read_file("%s/%s" % (base, file), MOST)
    except services.ServiceError as e:
        log("livecontainer: no icon for %s: %s" % (folder, e))
    return b""


def give_container(afc, folder, bundle_id):
    """A data container for an app LiveContainer never ran, made as its
    runApp makes one before the first run (LCAppModel.swift,
    LCContainer.swift): Data/Application/<UUID> with LCContainerInfo.plist,
    named in the app's LCAppInfo.plist (LCContainers, LCDataUUID). Launched
    without one, LiveContainer stops at "Container not found!"
    (LCBootstrap.m). An app with containers but no default one gets its first
    as the default."""
    from .device import services
    path = "%s/%s/LCAppInfo.plist" % (APPS, folder)
    lc = _plist(afc, path) or {}
    if isinstance(lc.get("LCDataUUID"), str) and lc["LCDataUUID"]:
        return False
    names = [c.get("folderName") for c in lc.get("LCContainers") or [] if isinstance(c, dict)]
    names = [n for n in names if isinstance(n, str) and n]
    if names:
        lc["LCDataUUID"] = names[0]
    else:
        name = str(uuid.uuid4()).upper()
        for d in ("/Documents/Data", DATA, DATA + "/" + name):
            try:
                afc.mkdir(d)
            except services.ServiceError:
                pass
        info = {"appIdentifier": bundle_id, "name": name, "keychainGroupId": random.randrange(KEYCHAIN_GROUPS),
                "isolateAppGroup": False, "spoofIdentifierForVendor": False}
        _write(afc, "%s/%s/LCContainerInfo.plist" % (DATA, name), info)
        lc["LCContainers"] = [{"folderName": name, "name": name}]
        lc["LCDataUUID"] = name
    _write(afc, path, lc)
    log("livecontainer: %s had no data container: %s" % (bundle_id, lc["LCDataUUID"]))
    return True


def _write(afc, path, d):
    data = plistlib.dumps(d, fmt=plistlib.FMT_BINARY)
    afc.write_file(path, io.BytesIO(data), len(data))


# --- kept between runs -------------------------------------------------------------------

def saved():
    """LiveContainer's apps as last read: {"lc", "apps", "at"}, or None."""
    try:
        with open(state.path(SAVED), "rb") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not isinstance(d.get("apps"), list):
        return None
    d["apps"] = [a for a in d["apps"] if isinstance(a, dict) and isinstance(a.get("bundle_id"), str)
                 and isinstance(a.get("folder"), str) and isinstance(a.get("name"), str)]
    return d


def save(lc, apps):
    d = {"lc": lc, "apps": apps, "at": int(time.time())}
    state.write_private(state.path(SAVED), json.dumps(d))
    return d


def name_of(bundle_id):
    """An app's name as LiveContainer's apps were last read, else its id."""
    want = bundle_id.strip().lower()
    return next((a["name"] for a in (saved() or {"apps": []})["apps"] if a["bundle_id"].lower() == want),
                bundle_id.strip())
