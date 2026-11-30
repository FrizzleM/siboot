//! Tools › Sources, as SideInstaller has it: AltStore-format sources (an
//! AltSource, or SideStore's with beta tracks), FrizzleM's own first (with
//! SideInstaller in it; it can't be removed), any other the user adds by
//! its link, and SideStore's, AltStore's and LiveContainer's suggested.
//! Their apps, versions and release notes show there, and an app installs
//! as a custom IPA does. Parsing and fetching from BariStore's store.rs.

use serde::{Deserialize, Serialize};
use serde_json::Value as Json;
use std::collections::BTreeMap;
use std::time::Duration;

use crate::{http, logf, rt, state};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Source {
    pub url: String,
    pub name: String,
    /// Why this run's last fetch failed, for the page. Never read back from
    /// sources.json: an error saved by an earlier run showed as soon as the
    /// page opened, before the new fetch had even started (owner, 1.1.0).
    #[serde(default, skip_deserializing)]
    pub error: String,
}

/// FrizzleM's own source, which every copy starts with and can't remove:
/// SideInstaller is in it, kept up to date with each release.
pub const BUILT_IN: &str = "https://raw.githubusercontent.com/FrizzleM/SideInstaller/main/frizzlem.json";

/// The official sources of the apps siboot installs, one tap to add.
pub const SUGGESTED: &[(&str, &str)] = &[
    ("https://apps.sidestore.io", "SideStore"),
    ("https://apps.altstore.io", "AltStore"),
    ("https://github.com/LiveContainer/LiveContainer/releases/download/1.0/apps_ss_lc.json", "LiveContainer + SideStore"),
];

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Version {
    pub source: String,       // the source's name
    pub source_url: String,
    /// "" for an AltSource's own version, or the name of one of its beta
    /// tracks ("nightly", "alpha"…).
    pub channel: String,
    pub version: String,
    pub date: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
    pub min_os: String,
    pub notes: String,
    pub warning: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct App {
    pub key: String,          // the bundle id
    pub bundle_id: String,
    pub name: String,
    pub developer: String,
    pub subtitle: String,
    pub description: String,
    pub icon: String,
    pub tint: String,
    /// AltStore's category identifier ("games", "utilities", …; "" = other).
    pub category: String,
    /// Screenshot URLs (iPhone ones first), at most six.
    #[serde(default)]
    pub screenshots: Vec<String>,
    pub versions: Vec<Version>,
}

/// The user's sources, FrizzleM's first.
pub fn sources() -> Vec<Source> {
    let saved: Vec<Source> = std::fs::read(state::path("sources.json")).ok()
        .and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
    let mut list = vec![Source { url: BUILT_IN.into(), name: "FrizzleM's Source".into(), error: String::new() }];
    list.extend(saved.into_iter().filter(|s| s.url != BUILT_IN));
    list
}

/// The suggested sources the user's list doesn't have.
pub fn suggested(list: &[Source]) -> Vec<Source> {
    SUGGESTED.iter().filter(|(u, _)| !list.iter().any(|s| s.url == *u))
        .map(|(u, n)| Source { url: u.to_string(), name: n.to_string(), error: String::new() }).collect()
}

pub fn save_sources(list: &[Source]) {
    let list: Vec<Source> = list.iter().filter(|s| s.url != BUILT_IN)
        .map(|s| Source { error: String::new(), ..s.clone() }).collect();
    if let Ok(b) = serde_json::to_vec_pretty(&list) {
        let _ = state::write_private(&state::path("sources.json"), &b);
    }
}

/// A GET tried again (after 1 s, then 3 s) when it got no answer at all or
/// a server error: a connection can get lost (back from the background
/// especially), and a source that failed at once answered a moment later
/// (owner, 1.1.0). A request that timed out is not tried again. The error
/// names the cause (DNS, refused, TLS), as rootshell gave it.
pub async fn get(http: &http::Client, url: &str, accept: &str) -> Result<http::Response, String> {
    let mut waits = [1u64, 3].into_iter();
    loop {
        let sent = http.get(url).header("Accept", accept).send().await;
        let why = match &sent {
            Ok(r) if r.status().is_server_error() => format!("HTTP {}", r.status().as_u16()),
            Err(e) if !e.is_timeout() => e.to_string(),
            _ => return sent.map_err(|e| if e.is_timeout() { "it did not answer in time".into() } else { e.to_string() }),
        };
        match waits.next() {
            Some(wait) => {
                logf!("sources: {url}: {why}; trying again in {wait} s");
                rt::time::sleep(Duration::from_secs(wait)).await;
            }
            None => return sent.map_err(|e| e.to_string()),
        }
    }
}

fn text(v: &Json, k: &str) -> String {
    match v.get(k) {
        Some(Json::String(s)) => s.clone(),
        Some(Json::Number(n)) => n.to_string(),
        _ => String::new(),
    }
}

/// Screenshots as AltSources give them: `screenshots` as URLs, as
/// {imageURL, width, height} objects, or as {iphone: […], ipad: […]}; or
/// the legacy `screenshotURLs`.
fn screenshots(a: &Json) -> Vec<String> {
    let url = |v: &Json| match v {
        Json::String(s) => Some(s.clone()),
        Json::Object(_) => v.get("imageURL").and_then(Json::as_str).map(str::to_string),
        _ => None,
    };
    let list = |v: Option<&Json>| -> Vec<String> {
        v.and_then(Json::as_array).into_iter().flatten().filter_map(url).collect()
    };
    let mut out = match a.get("screenshots") {
        Some(Json::Object(_)) => {
            let s = a.get("screenshots");
            [list(s.and_then(|s| s.get("iphone"))), list(s.and_then(|s| s.get("ipad")))].concat()
        }
        other => list(other),
    };
    if out.is_empty() {
        out = list(a.get("screenshotURLs"));
    }
    out.retain(|u| u.starts_with("https://") || u.starts_with("http://"));
    out.truncate(6);
    out
}

/// Parses an AltSource document (versions[] or the legacy flat fields),
/// with the beta tracks of SideStore's format (`releaseChannels`: a track
/// name and its releases, newest first).
pub fn parse_source(doc: &Json, source: &Source) -> (String, Vec<App>) {
    let name = { let n = text(doc, "name"); if n.is_empty() { source.name.clone() } else { n } };
    let version = |v: &Json, channel: &str| Version {
        source: name.clone(), source_url: source.url.clone(), channel: channel.into(),
        version: text(v, "version"), date: text(v, "date"), url: text(v, "downloadURL"),
        size: v.get("size").and_then(Json::as_u64).unwrap_or(0), sha256: text(v, "sha256"),
        min_os: text(v, "minOSVersion"), notes: text(v, "localizedDescription"),
        warning: if channel.is_empty() { String::new() } else {
            format!("A beta track ({channel}): pre-release builds may be unstable.")
        },
    };
    let mut apps = Vec::new();
    for a in doc.get("apps").and_then(Json::as_array).into_iter().flatten() {
        let bundle_id = text(a, "bundleIdentifier");
        if bundle_id.is_empty() {
            continue;
        }
        let tracks: Vec<(String, &Json)> = a.get("releaseChannels").and_then(Json::as_array).into_iter().flatten()
            .filter_map(|t| Some((text(t, "track").trim().to_lowercase(), t.get("releases")?.as_array()?.first()?)))
            .filter(|(track, _)| !track.is_empty())
            .collect();
        let mut versions: Vec<Version> = a.get("versions").and_then(Json::as_array).into_iter().flatten()
            .take(1).map(|v| version(v, "")).collect();
        if versions.is_empty() {
            versions.extend(tracks.iter().filter(|(t, _)| t == "stable").map(|(_, v)| version(v, "")));
        }
        if versions.is_empty() && !text(a, "downloadURL").is_empty() {
            versions.push(Version {
                source: name.clone(), source_url: source.url.clone(), channel: String::new(),
                version: text(a, "version"), date: text(a, "versionDate"), url: text(a, "downloadURL"),
                size: a.get("size").and_then(Json::as_u64).unwrap_or(0), sha256: String::new(),
                min_os: text(a, "minOSVersion"), notes: text(a, "versionDescription"), warning: String::new(),
            });
        }
        for (track, v) in tracks.iter().filter(|(t, _)| t != "stable") {
            if !versions.iter().any(|x| x.channel == *track) {
                versions.push(version(v, track));
            }
        }
        versions.retain(|v| !v.url.is_empty());
        if versions.is_empty() {
            continue;
        }
        apps.push(App {
            key: bundle_id.clone(), bundle_id, name: text(a, "name"), developer: text(a, "developerName"),
            subtitle: text(a, "subtitle"), description: text(a, "localizedDescription"),
            icon: text(a, "iconURL"), tint: text(a, "tintColor"), category: text(a, "category").to_lowercase(),
            screenshots: screenshots(a), versions,
        });
    }
    (name, apps)
}

/// Fetches everything (concurrently); falls back to the cached catalog for
/// sources that do not answer.
pub async fn refresh() -> (Vec<App>, Vec<Source>) {
    let http = http::shared();
    let mut list = sources();
    let fetches = list.iter().map(|s| {
        let http = http.clone();
        let s = s.clone();
        async move {
            let doc = match get(&http, &s.url, "application/json").await {
                Ok(r) if r.status().is_success() => r.json::<Json>().await.map_err(|e| format!("not an AltSource: {e}")),
                Ok(r) => Err(format!("the source answered HTTP {}", r.status().as_u16())),
                Err(e) => Err(format!("could not reach the source ({e})")),
            };
            if let Err(e) = &doc {
                logf!("sources: {}: {e}", s.url);
            }
            (s, doc)
        }
    });
    let results = futures_util::future::join_all(fetches).await;
    let cached = cached_catalog();
    let mut merged: BTreeMap<String, App> = BTreeMap::new();
    for (i, (source, doc)) in results.into_iter().enumerate() {
        let apps = match doc {
            Ok(doc) => {
                let (name, apps) = parse_source(&doc, &source);
                list[i].name = name;
                list[i].error.clear();
                apps
            }
            Err(e) => {
                list[i].error = e;
                cached.iter().filter(|a| a.versions.iter().any(|v| v.source_url == source.url)).cloned().collect()
            }
        };
        for app in apps {
            match merged.get_mut(&app.key) {
                Some(existing) => {
                    for v in app.versions {
                        if !existing.versions.iter().any(|x| x.source_url == v.source_url && x.channel == v.channel) {
                            existing.versions.push(v);
                        }
                    }
                    if existing.icon.is_empty() {
                        existing.icon = app.icon;
                    }
                    if existing.screenshots.is_empty() {
                        existing.screenshots = app.screenshots;
                    }
                    if existing.category.is_empty() {
                        existing.category = app.category;
                    }
                }
                None => {
                    merged.insert(app.key.clone(), app);
                }
            }
        }
    }
    let catalog: Vec<App> = merged.into_values().collect();
    if let Ok(b) = serde_json::to_vec(&catalog) {
        let _ = std::fs::write(state::path("catalog.json"), b);
    }
    save_sources(&list);
    (catalog, list)
}

pub fn cached_catalog() -> Vec<App> {
    std::fs::read(state::path("catalog.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_versions_and_legacy() {
        let doc: Json = serde_json::json!({"name": "Demo", "apps": [
            {"name": "A", "bundleIdentifier": "a.b", "versions": [{"version": "2", "downloadURL": "https://x/a.ipa", "size": 5}]},
            {"name": "B", "bundleIdentifier": "c.d", "version": "1", "downloadURL": "https://x/b.ipa"},
            {"name": "C", "bundleIdentifier": ""}
        ]});
        let src = Source { url: "https://s".into(), name: "S".into(), error: String::new() };
        let (name, apps) = parse_source(&doc, &src);
        assert_eq!(name, "Demo");
        assert_eq!(apps.len(), 2);
        assert_eq!(apps[0].versions[0].version, "2");
        assert_eq!(apps[1].versions[0].url, "https://x/b.ipa");
    }

    #[test]
    fn beta_tracks() {
        let doc: Json = serde_json::json!({"apps": [{"name": "S", "bundleIdentifier": "s",
            "versions": [{"version": "0.6.4", "downloadURL": "https://x/s.ipa"}],
            "releaseChannels": [
                {"track": "nightly", "releases": [{"version": "0.7.0-2", "downloadURL": "https://x/n.ipa"}]},
                {"track": "Alpha", "releases": [{"version": "0.7.0-1", "downloadURL": "https://x/a.ipa"}]},
                {"track": "stable", "releases": [{"version": "0.6.4", "downloadURL": "https://x/s.ipa"}]},
                {"track": "empty", "releases": []}]},
            {"name": "T", "bundleIdentifier": "t", "releaseChannels": [
                {"track": "stable", "releases": [{"version": "1", "downloadURL": "https://x/t.ipa"}]}]}]});
        let src = Source { url: "https://s".into(), name: "S".into(), error: String::new() };
        let (_, apps) = parse_source(&doc, &src);
        let channels: Vec<(&str, &str)> = apps[0].versions.iter().map(|v| (v.channel.as_str(), v.version.as_str())).collect();
        assert_eq!(channels, [("", "0.6.4"), ("nightly", "0.7.0-2"), ("alpha", "0.7.0-1")]);
        assert!(apps[0].versions[0].warning.is_empty() && !apps[0].versions[1].warning.is_empty());
        assert_eq!(apps[1].versions[0].channel, "");
    }

    #[test]
    fn screenshots_in_every_format() {
        let doc: Json = serde_json::json!({"apps": [
            {"name": "A", "bundleIdentifier": "a", "downloadURL": "https://x/a.ipa",
             "screenshots": ["https://s/1.png", {"imageURL": "https://s/2.png", "width": 1, "height": 2}]},
            {"name": "B", "bundleIdentifier": "b", "downloadURL": "https://x/b.ipa",
             "screenshots": {"ipad": [{"imageURL": "https://s/pad.png"}], "iphone": ["https://s/phone.png"]}},
            {"name": "C", "bundleIdentifier": "c", "downloadURL": "https://x/c.ipa", "category": "Games",
             "screenshotURLs": ["https://s/old.png", "file:///etc/passwd"]}
        ]});
        let src = Source { url: "https://s".into(), name: "S".into(), error: String::new() };
        let (_, apps) = parse_source(&doc, &src);
        assert_eq!(apps[0].screenshots, ["https://s/1.png", "https://s/2.png"]);
        assert_eq!(apps[1].screenshots, ["https://s/phone.png", "https://s/pad.png"]);
        assert_eq!(apps[2].screenshots, ["https://s/old.png"]);
        assert_eq!(apps[2].category, "games");
    }

    /// A connection lost at once is tried again; the answer after it counts.
    #[test]
    fn a_lost_connection_is_tried_again() {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (first, _) = listener.accept().unwrap();
            drop(first);
            let (mut second, _) = listener.accept().unwrap();
            let mut buf = [0u8; 1024];
            let _ = second.read(&mut buf);
            second.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}").unwrap();
        });
        rt::block_on(async move {
            let started = std::time::Instant::now();
            let r = get(&http::Client::builder().build(), &format!("http://127.0.0.1:{port}/apps.json"), "application/json").await.unwrap();
            assert_eq!(r.status().as_u16(), 200);
            assert!(started.elapsed() >= Duration::from_secs(1));
            // Nothing listening at all: an error with its cause, after the tries.
            let closed = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
            let e = get(&http::Client::builder().build(), &format!("http://127.0.0.1:{closed}/"), "application/json").await.unwrap_err();
            assert!(e.contains("refused"), "{e}");
        });
        server.join().unwrap();
    }
}
