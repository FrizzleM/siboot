"""The Sources tab, as SideInstaller has it: AltStore-format sources (an
AltSource, or SideStore's with beta tracks), FrizzleM's own first (with
SideInstaller in it; it can't be removed), any other the user adds by its
link, and SideStore's, AltStore's and LiveContainer's suggested. Their apps
and versions show there, and an app installs as a custom IPA does. Of an app's
versions the newest one this iPhone's iOS runs is offered, and the rest are
its history (SideInstaller 2.7.0). The list can be put in another order, a
source turned off (kept, but not read), and all of them exported as links and
imported again; their news show there too. Parsing and fetching from
BariStore's store."""

import json
import os
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import VERSION, catalog, http, state
from .log import line as log

# FrizzleM's own source, which every copy starts with and can't remove:
# SideInstaller is in it, kept up to date with each release.
BUILT_IN = "https://raw.githubusercontent.com/FrizzleM/SideInstaller/main/frizzlem.json"

# The official sources of the apps siboot installs, one tap to add.
SUGGESTED = [
    ("https://apps.sidestore.io", "SideStore"),
    ("https://apps.altstore.io", "AltStore"),
    ("https://github.com/LiveContainer/LiveContainer/releases/download/1.0/apps_ss_lc.json", "LiveContainer + SideStore"),
]


# Apps whose links bring a source: altstore://source?url=…
APP_LINKS = ("altstore", "sidestore", "feather")


def link_of(text):
    """The address of a source as it's pasted: its https:// link, or the link
    a website has for adding it to an app (SideInstaller). None for anything
    else."""
    text = text.strip()
    try:
        link = urllib.parse.urlsplit(text)
        if link.scheme.lower() in APP_LINKS:
            text = next((v for k, v in urllib.parse.parse_qsl(link.query) if k.lower() == "url"), "")
            link = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    return text.rstrip("/") if link.scheme.lower() in ("https", "http") and link.netloc else None


# A link in a text, up to what can't be in one.
LINK = re.compile(r"(?:https?|%s)://[^\s\"'<>|]+" % "|".join(APP_LINKS), re.I)
# Sources read at the same time, and imported at most in one go.
AT_ONCE, MOST = 8, 200


def links_in(text):
    """The sources a text names, in its order: links one after another, as
    siboot exports them, or a JSON list of them."""
    try:
        doc = json.loads(text)
    except ValueError:
        found = [l.rstrip(".,;)") for l in LINK.findall(text)]
    else:
        found = []

        def walk(v):
            if isinstance(v, str):
                found.append(v)
            for x in v if isinstance(v, list) else [v.get(k) for k in ("sources", "url", "sourceURL")] \
                    if isinstance(v, dict) else []:
                walk(x)

        walk(doc)
    return list(dict.fromkeys(l for l in map(link_of, found) if l))


def client():
    return http.Client(timeout=30, user_agent="siboot/%s" % VERSION)


def _source(url, name, error="", off=False, quiet=False):
    """`off`: kept in the list and not read; `quiet`: its news aren't shown."""
    return {"url": url, "name": name, "error": error, "off": off, "quiet": quiet}


def sources():
    """The user's sources, in their order. FrizzleM's comes first until it's
    moved, and can't be turned off. A saved error is never read back: one an
    earlier run saved showed as soon as the page opened, before the new fetch
    had even started (BariStore 1.1.0)."""
    try:
        with open(state.path("sources.json"), "rb") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = []
    out = []
    for s in saved if isinstance(saved, list) else []:
        if isinstance(s, dict) and isinstance(s.get("url"), str) and not any(o["url"] == s["url"] for o in out):
            own = s["url"] == BUILT_IN
            out.append(_source(s["url"], s["name"] if isinstance(s.get("name"), str) else s["url"],
                               off=s.get("off") is True and not own, quiet=s.get("quiet") is True))
    if not any(s["url"] == BUILT_IN for s in out):
        out.insert(0, _source(BUILT_IN, "FrizzleM's Source"))
    return out


def suggested(listed):
    """The suggested sources the user's list doesn't have."""
    return [_source(u, n) for u, n in SUGGESTED if not any(s["url"] == u for s in listed)]


def save_sources(listed):
    kept = [dict({"url": s["url"], "name": s["name"]}, **{k: True for k in ("off", "quiet") if s.get(k)}) for s in listed]
    try:
        state.write_private(state.path("sources.json"), json.dumps(kept, indent=2))
    except OSError:
        pass


_changing = threading.Lock()


def change(how):
    """The saved list, changed by `how(listed)` and saved, one change at a
    time: a refresh that ends doesn't undo what was changed meanwhile."""
    with _changing:
        listed = sources()
        how(listed)
        save_sources(listed)
        return listed


def move(listed, url, by):
    """Moves a source `by` places in the list."""
    at = next((i for i, s in enumerate(listed) if s["url"] == url), None)
    if at is not None:
        listed.insert(max(at + by, 0), listed.pop(at))


def get(c, url, accept):
    """A GET tried again (after 1 s, then 3 s) when it got no answer at all or
    a server error: a connection can get lost (back from the background
    especially), and a source that failed at once answered a moment later
    (BariStore 1.1.0). A request that timed out isn't tried again."""
    waits = [1, 3]
    while True:
        try:
            r = c.get(url, headers={"Accept": accept})
            if r.status < 500 or not waits:
                return r
            r.read()
            why = "HTTP %d" % r.status
        except http.HttpError as e:
            if e.timeout:
                raise http.HttpError("it did not answer in time", True)
            if not waits:
                raise
            why = str(e)
        wait = waits.pop(0)
        log("sources: %s: %s; trying again in %d s" % (url, why, wait))
        time.sleep(wait)


def _text(v, k):
    x = v.get(k) if isinstance(v, dict) else None
    if isinstance(x, str):
        return x
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return str(x)
    return ""


def _size(v, k="size"):
    x = v.get(k) if isinstance(v, dict) else None
    return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else 0


def screenshots(a):
    """Screenshots as AltSources give them: `screenshots` as URLs, as
    {imageURL, width, height} objects, or as {iphone: […], ipad: […]}; or the
    legacy `screenshotURLs`."""
    def url(v):
        if isinstance(v, str):
            return v
        if isinstance(v, dict) and isinstance(v.get("imageURL"), str):
            return v["imageURL"]
        return None

    def urls(v):
        return [u for u in (url(x) for x in v) if u] if isinstance(v, list) else []

    s = a.get("screenshots")
    out = urls(s.get("iphone")) + urls(s.get("ipad")) if isinstance(s, dict) else urls(s)
    if not out:
        out = urls(a.get("screenshotURLs"))
    return [u for u in out if u.startswith(("https://", "http://"))][:6]


def parse_source(doc, source):
    """Parses an AltSource document (versions[], newest first, or the legacy
    flat fields), with the beta tracks of SideStore's format
    (`releaseChannels`: a track name and its releases, newest first).
    (name, apps)"""
    name = _text(doc, "name") or source["name"]

    def version(v, channel):
        return {"source": name, "source_url": source["url"], "channel": channel, "version": _text(v, "version"),
                "date": _text(v, "date"), "url": _text(v, "downloadURL"), "size": _size(v),
                "sha256": _text(v, "sha256"), "min_os": _text(v, "minOSVersion"),
                "max_os": _text(v, "maxOSVersion"), "notes": _text(v, "localizedDescription"),
                "warning": "A beta track (%s): pre-release builds may be unstable." % channel if channel else ""}

    apps = []
    for a in doc.get("apps") or [] if isinstance(doc, dict) else []:
        if not isinstance(a, dict):
            continue
        bundle_id = _text(a, "bundleIdentifier")
        # AltStore's source lists apps for its creators' patrons, whose
        # downloads are patreon.com links that need their sign-in.
        if not bundle_id or a.get("patreon") is not None:
            continue
        tracks = []
        for t in a.get("releaseChannels") or [] if isinstance(a.get("releaseChannels"), list) else []:
            releases = t.get("releases") if isinstance(t, dict) else None
            track = _text(t, "track").strip().lower()
            releases = [v for v in releases if isinstance(v, dict)] if isinstance(releases, list) else []
            if track and releases and not any(t == track for t, _ in tracks):
                tracks.append((track, releases))
        listed = a.get("versions") if isinstance(a.get("versions"), list) else []
        versions = [version(v, "") for v in listed if isinstance(v, dict)]
        if not versions:
            versions = [version(v, "") for t, releases in tracks if t == "stable" for v in releases]
        if not versions and _text(a, "downloadURL"):
            versions.append({"source": name, "source_url": source["url"], "channel": "",
                             "version": _text(a, "version"), "date": _text(a, "versionDate"),
                             "url": _text(a, "downloadURL"), "size": _size(a), "sha256": "",
                             "min_os": _text(a, "minOSVersion"), "max_os": _text(a, "maxOSVersion"),
                             "notes": _text(a, "versionDescription"), "warning": ""})
        for t, releases in tracks:
            if t != "stable":
                versions += [version(v, t) for v in releases]
        versions = [v for v in versions if v["url"]]
        if not versions:
            continue
        apps.append({"key": bundle_id, "bundle_id": bundle_id, "name": _text(a, "name"),
                     "developer": _text(a, "developerName"), "subtitle": _text(a, "subtitle"),
                     "description": _text(a, "localizedDescription"), "icon": _text(a, "iconURL"),
                     "tint": _text(a, "tintColor"), "category": _text(a, "category").lower(),
                     "screenshots": screenshots(a), "versions": versions})
    return name, apps


# What a source's news may fill at most, the newest first.
NEWS = 10


def parse_news(doc, source):
    """A source's news as AltStore and SideStore show it in their News tab:
    title, caption, day, picture, link, and the app it's about."""
    out = []
    for n in doc.get("news") if isinstance(doc.get("news"), list) else []:
        title = _text(n, "title").strip()
        if not title:
            continue
        link, picture = _text(n, "url").strip(), _text(n, "imageURL").strip()
        out.append({"id": _text(n, "identifier") or title, "source": source["name"], "source_url": source["url"],
                    "title": title, "caption": _text(n, "caption").strip(), "date": _text(n, "date")[:40],
                    "image": picture if picture.startswith("https://") else "",
                    "url": link if link.startswith("https://") else "", "app": _text(n, "appID").strip()})
    return sorted(out, key=lambda n: n["date"], reverse=True)[:NEWS]


def cached_news():
    try:
        with open(state.path("news.json"), "rb") as f:
            n = json.load(f)
        return [x for x in n if isinstance(x, dict) and isinstance(x.get("title"), str)] if isinstance(n, list) else []
    except (OSError, ValueError):
        return []


def news(found, listed):
    """The news to show: those of the sources that are on and may show theirs,
    the newest first."""
    of = {s["url"] for s in listed if not s["off"] and not s["quiet"]}
    return [n for n in sorted(found, key=lambda n: str(n.get("date")), reverse=True) if n.get("source_url") in of]


def ios_range(v):
    """The iOS versions a listed version takes, as its source says: "iOS
    18.0+"; "" for all."""
    low, high = v.get("min_os") or "", v.get("max_os") or ""
    if not high:
        return "iOS %s+" % low if low else ""
    return "iOS %s–%s" % (low, high) if low else "iOS ≤ %s" % high


def _shown(app, v, ios, major):
    """A listed version for the page; `why` it can't be installed on `ios`,
    "" when it can as far as its source says."""
    out = {k: v.get(k) or "" for k in ("version", "date", "url", "size", "channel", "source", "warning")}
    out["why"] = catalog.ios_problem(app["name"], ios, v.get("min_os"), v.get("max_os"), major) or ""
    out["ios"] = ios_range(v) if out["why"] else ""
    return out


def _split(app, ios, major):
    """An app's versions as (offered, the others): from each source and track
    the newest that runs on `ios`, or the newest of all when none does."""
    groups = {}
    for v in app["versions"]:
        groups.setdefault((v.get("source_url"), v.get("channel")), []).append(v)
    runs = lambda v: catalog.ios_problem("", ios, v.get("min_os"), v.get("max_os"), major) is None
    offered = [next((v for v in listed if runs(v)), listed[0]) for listed in groups.values()]
    return offered, [v for v in app["versions"] if not any(v is o for o in offered)]


def shown(apps, ios, major):
    """The catalog as the page lists it: each app with the versions offered on
    iOS `ios` (`major`: only its first number is sure) and how many `more`
    there are. The page asks for those when it opens the app (`history`): its
    state, sent every second or so, stays small."""
    out = []
    for a in apps:
        offered, others = _split(a, ios, major)
        out.append(dict(a, versions=[_shown(a, v, ios, major) for v in offered], more=len(others)))
    return out


def history(app, ios, major):
    """What an app's page shows beyond `shown`: the versions it leaves out,
    and what each version, offered or not, says is new, by its link."""
    return {"versions": [_shown(app, v, ios, major) for v in _split(app, ios, major)[1]],
            "notes": {v["url"]: v["notes"].strip() for v in app["versions"] if (v.get("notes") or "").strip()}}


def is_from(bundle_id, original):
    """Whether an installed app is the one a source lists as `original`: with
    that bundle ID, or signed for a team, whose ID then follows it."""
    team = bundle_id[len(original) + 1:]
    return bundle_id == original or (bundle_id.startswith(original + ".") and len(team) == 10 and
                                     all(c.isdigit() or "A" <= c <= "Z" for c in team))


def read(url, c):
    """What the source at `url` says now, or why it can't be read, in words."""
    try:
        r = get(c, url, "application/json")
        if not r.ok:
            r.read()
            return "the source answered HTTP %d" % r.status
        doc = r.json()
        return doc if isinstance(doc, dict) else "not an AltSource"
    except http.HttpError as e:
        return "could not reach the source (%s)" % e


def refresh(said=None):
    """Fetches every source that's on (at the same time); the cached catalog
    stands in for sources that don't answer. `said`: what some of them just
    said, by their link. (catalog, sources); the news are kept
    (`cached_news`)."""
    listed, c, said = [s for s in sources() if not s["off"]], client(), said or {}
    with ThreadPoolExecutor(max(1, min(len(listed), AT_ONCE))) as pool:
        results = list(pool.map(lambda s: said.get(s["url"]) or read(s["url"], c), listed))
    cached, told, stories = cached_catalog(), cached_news(), []
    merged, names, errors = {}, {}, {}
    for s, doc in zip(listed, results):
        if isinstance(doc, dict):
            s["name"], apps = parse_source(doc, s)
            names[s["url"]] = s["name"]
            stories += parse_news(doc, s)
        else:
            log("sources: %s: %s" % (s["url"], doc))
            errors[s["url"]] = doc
            stories += [n for n in told if n.get("source_url") == s["url"]]
            apps = [dict(a, versions=its) for a, its in (
                (a, [v for v in a["versions"] if v.get("source_url") == s["url"]]) for a in cached) if its]
        for app in apps:
            have = merged.get(app["key"])
            if have is None:
                merged[app["key"]] = app
                continue
            had = {(v["source_url"], v["channel"]) for v in have["versions"]}
            have["versions"] = have["versions"] + [v for v in app["versions"]
                                                   if (v["source_url"], v["channel"]) not in had]
            for k in ("icon", "screenshots", "category"):
                if not have[k]:
                    have[k] = app[k]
    found = [merged[k] for k in sorted(merged)]
    try:
        os.makedirs(state.home(), exist_ok=True)
        for name, what in (("catalog.json", found), ("news.json", stories)):
            with open(state.path(name), "w", encoding="utf-8") as f:
                json.dump(what, f)
    except OSError:
        pass
    # Others may have been added, moved or removed meanwhile: only the names are this round's.
    listed = change(lambda now: [s.update(name=names[s["url"]]) for s in now if s["url"] in names])
    return found, [dict(s, error="" if s["off"] else errors.get(s["url"], "")) for s in listed]


def cached_catalog():
    try:
        with open(state.path("catalog.json"), "rb") as f:
            c = json.load(f)
        return [a for a in c if isinstance(a, dict) and isinstance(a.get("versions"), list)] \
            if isinstance(c, list) else []
    except (OSError, ValueError):
        return []
