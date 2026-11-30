//! What the Install tab installs, as SideInstaller has it
//! (`SideStoreDownloader.swift`): SideInstaller itself, SideStore,
//! LiveContainer + SideStore, Madeira and AltStore, each from where
//! SideInstaller gets it, and an IPA of the user's (Custom).
//!
//! * SideInstaller, SideStore and LiveContainer + SideStore: their GitHub
//!   releases' direct download links, the stable one read off the redirect
//!   GitHub answers `releases/latest/download/…` with (no API, which is
//!   rate-limited), the nightly from the fixed `nightly` tag. LiveContainer's
//!   repository was gone from GitHub for a while (October 2026): while it is,
//!   its last nightly comes from a copy, taken only by its SHA-256.
//! * Madeira: its releases from 0.2.0 on (the first with the self-refresh
//!   SideInstaller hands its sign-in to) are its stable channel; its nightly
//!   is the newest CI build of `main`, fetched through nightly.link and taken
//!   only when it is the zip GitHub recorded the SHA-256 of.
//! * AltStore: AltStore Classic from its own source (apps.altstore.io), the
//!   newest version from 2.3 on that runs on this iPhone's iOS, checked
//!   against the SHA-256 the source lists.
//!
//! Every download is kept in ~/.siboot/downloads with what it is in a JSON
//! beside it: a later run asks only where the newest build is, and downloads
//! nothing while the kept file is it. Settings › Downloaded IPAs lists them.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::rootshell::files;
use crate::{http, logf, state};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Build {
    SideInstaller,
    SideStore,
    LiveContainer,
    Madeira,
    AltStore,
    Custom,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Channel {
    Stable,
    Nightly,
}

impl Channel {
    pub fn from_key(key: &str) -> Channel {
        if key == "nightly" { Channel::Nightly } else { Channel::Stable }
    }

    fn suffix(self) -> &'static str {
        match self {
            Channel::Stable => "",
            Channel::Nightly => "-nightly",
        }
    }
}

/// LiveContainer's last nightly before its repository went (18 September
/// 2026, 4dbe0f9), on someone else's repository: only this one file is
/// taken from there, by the hash Atticus2077/lc-sidestore-nightly-source's
/// CI recorded for the official asset before the takedown (SideInstaller's
/// `InstallSource.mirror`).
const LC_MIRROR: &str = "https://github.com/LiveContainerMirror/LiveContainer/releases/download/nightly/LiveContainer+SideStore.ipa";
const LC_MIRROR_SHA256: &str = "bec41bc21d75a0f2e85a0aa589ce5772e24e410deb017486758a3bc0503c8de7";

/// Madeira's nightly: what its CI uploads for every push to `main`.
const MADEIRA_REPO: &str = "willfaust/Madeira";
const MADEIRA_ARTIFACT: &str = "Madeira-ipa";
/// Madeira's releases before this predate the self-refresh.
const MADEIRA_FIRST_STABLE: [u64; 3] = [0, 2, 0];

/// AltStore Classic's source, and the oldest version offered: 2.3 is the
/// first with a Remote AltServer, which refreshes apps without a computer.
const ALTSTORE_SOURCE: &str = "https://apps.altstore.io";
const ALTSTORE_OLDEST: [u64; 3] = [2, 3, 0];

impl Build {
    pub const ALL: [Build; 6] = [Build::SideInstaller, Build::SideStore, Build::LiveContainer, Build::Madeira,
                                 Build::AltStore, Build::Custom];

    pub fn key(self) -> &'static str {
        match self {
            Build::SideInstaller => "sideinstaller",
            Build::SideStore => "sidestore",
            Build::LiveContainer => "livecontainer",
            Build::Madeira => "madeira",
            Build::AltStore => "altstore",
            Build::Custom => "custom",
        }
    }

    pub fn from_key(key: &str) -> Option<Build> {
        Build::ALL.into_iter().find(|b| b.key() == key)
    }

    /// Its full name.
    pub fn name(self) -> &'static str {
        match self {
            Build::SideInstaller => "SideInstaller",
            Build::SideStore => "SideStore",
            Build::LiveContainer => "LiveContainer + SideStore",
            Build::Madeira => "Madeira",
            Build::AltStore => "AltStore",
            Build::Custom => "Custom .ipa",
        }
    }

    /// What the Install button and the steps call it.
    pub fn short(self) -> &'static str {
        match self {
            Build::LiveContainer => "SS + LiveContainer",
            other => other.name(),
        }
    }

    /// GitHub "owner/repo" it comes from.
    fn repo(self) -> Option<&'static str> {
        match self {
            Build::SideInstaller => Some("FrizzleM/SideInstaller"),
            Build::SideStore => Some("SideStore/SideStore"),
            Build::LiveContainer => Some("LiveContainer/LiveContainer"),
            Build::Madeira => Some(MADEIRA_REPO),
            Build::AltStore | Build::Custom => None,
        }
    }

    /// The release asset, for the builds that name it the same every time.
    fn asset(self) -> Option<&'static str> {
        match self {
            Build::SideInstaller => Some("SideInstaller.ipa"),
            Build::SideStore => Some("SideStore.ipa"),
            Build::LiveContainer => Some("LiveContainer+SideStore.ipa"),
            Build::Madeira | Build::AltStore | Build::Custom => None,
        }
    }

    /// The channels the picker offers. Madeira's stable once a release from
    /// 0.2.0 on is out (`stable_released`).
    pub fn channels(self, stable_released: bool) -> Vec<Channel> {
        match self {
            Build::SideStore | Build::LiveContainer => vec![Channel::Stable, Channel::Nightly],
            Build::Madeira if stable_released => vec![Channel::Stable, Channel::Nightly],
            Build::Madeira => vec![Channel::Nightly],
            Build::SideInstaller | Build::AltStore | Build::Custom => vec![Channel::Stable],
        }
    }

    /// The bundle identifier it is published under, before signing appends
    /// the team.
    pub fn bundle_id(self) -> Option<&'static str> {
        match self {
            Build::SideInstaller => Some("com.frizzlem.sideinstaller"),
            Build::SideStore => Some("com.SideStore.SideStore"),
            Build::LiveContainer => Some("com.kdt.livecontainer"),
            Build::Madeira => Some("com.willfaust.madeora"),
            Build::AltStore => Some("com.rileytestut.AltStore"),
            Build::Custom => None,
        }
    }

    /// The URL scheme that opens it, for the finished install's button.
    pub fn url_scheme(self) -> Option<&'static str> {
        match self {
            Build::SideInstaller => Some("sideinstaller://"),
            Build::SideStore => Some("sidestore://"),
            Build::LiveContainer => Some("livecontainer://"),
            Build::AltStore => Some("altstore-classic://"),
            Build::Madeira | Build::Custom => None,
        }
    }

    /// The oldest iOS it runs on, when newer than siboot needs: Madeira's
    /// JIT helper needs iOS 26.
    pub fn minimum_ios(self) -> Option<u64> {
        match self {
            Build::Madeira => Some(26),
            _ => None,
        }
    }

    /// Which of SideInstaller's builds an IPA is, by its main app's bundle
    /// identifier and whether SideStore is built in: one brought as a
    /// custom IPA is set up just like the download.
    pub fn recognize(bundle_id: &str, sidestore_inside: bool) -> Option<Build> {
        let base = |b: Build| b.bundle_id().is_some_and(|id| bundle_id == id || bundle_id.starts_with(&format!("{id}.")));
        if bundle_id.starts_with("com.rileytestut.AltStore.Beta") {
            None
        } else if base(Build::AltStore) {
            Some(Build::AltStore)
        } else if base(Build::SideStore) {
            Some(Build::SideStore)
        } else if base(Build::LiveContainer) && sidestore_inside {
            Some(Build::LiveContainer)
        } else if base(Build::Madeira) {
            Some(Build::Madeira)
        } else if base(Build::SideInstaller) {
            Some(Build::SideInstaller)
        } else {
            None
        }
    }

    /// The start of every file this build is kept under.
    fn stem(self) -> &'static str {
        match self {
            Build::SideInstaller => "SideInstaller",
            Build::SideStore => "SideStore",
            Build::LiveContainer => "LiveContainer+SideStore",
            Build::Madeira => "Madeira",
            Build::AltStore => "AltStore",
            Build::Custom => "Custom",
        }
    }
}

/// One build to install: where it downloads from, and what it is.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Release {
    /// What the picker and the log call it: a tag ("2.2.0"), "nightly" with
    /// its date, a commit for a CI build.
    pub version: String,
    pub url: String,
    /// What the kept file is compared with: a tag, an upload's id, a SHA-256.
    pub key: String,
    /// The SHA-256 the file must have, when one is known beforehand.
    pub sha256: Option<String>,
    /// A CI build: a zip holding the IPA.
    pub zipped: bool,
    /// A date to show with it.
    pub date: String,
}

/// What `kept` describes beside each download.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Kept {
    pub build: Build,
    pub channel: Channel,
    pub version: String,
    pub key: String,
    pub size: u64,
    pub sha256: String,
}

pub fn downloads_dir() -> PathBuf {
    state::path("downloads")
}

/// Where `build` on `channel` is kept, `picked` naming a version picked
/// under Advanced (kept apart from the newest).
pub fn kept_path(build: Build, channel: Channel, picked: Option<&str>) -> PathBuf {
    let name = match picked {
        Some(v) => format!("{}{} ({}).ipa", build.stem(), channel.suffix(), v.replace(['/', ' '], "-")),
        None => format!("{}{}.ipa", build.stem(), channel.suffix()),
    };
    downloads_dir().join(name)
}

fn info_path(ipa: &Path) -> PathBuf {
    ipa.with_extension("json")
}

/// What is kept at `ipa`, while the file is still whole.
pub fn kept(ipa: &Path) -> Option<Kept> {
    let k: Kept = serde_json::from_slice(&std::fs::read(info_path(ipa)).ok()?).ok()?;
    (std::fs::metadata(ipa).ok()?.len() == k.size).then_some(k)
}

/// Every kept download, for Settings › Downloaded IPAs.
pub fn all_kept() -> Vec<(PathBuf, Kept)> {
    let mut list: Vec<(PathBuf, Kept)> = std::fs::read_dir(downloads_dir()).into_iter().flatten().flatten()
        .map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "ipa"))
        .filter_map(|p| kept(&p).map(|k| (p, k))).collect();
    list.sort_by(|a, b| a.0.cmp(&b.0));
    list
}

/// Deletes a kept download by its file name.
pub fn delete_kept(name: &str) -> Result<(), String> {
    if name.contains('/') || !name.ends_with(".ipa") {
        return Err("Not a download siboot keeps.".into());
    }
    let path = downloads_dir().join(name);
    std::fs::remove_file(&path).map_err(|e| format!("Couldn't delete {name}: {e}"))?;
    let _ = std::fs::remove_file(info_path(&path));
    Ok(())
}

fn client(limit: Duration) -> http::Client {
    http::Client::builder().user_agent(concat!("siboot/", env!("CARGO_PKG_VERSION"))).timeout(limit).build()
}

/// Where a request for `url` is redirected to, without following it.
async fn redirect_of(url: &str) -> Result<String, String> {
    let r = client(Duration::from_secs(20)).head(url).no_redirects().send().await.map_err(|e| {
        if e.is_timeout() { format!("GitHub didn't answer within 20 s, as where it's blocked ({e})") } else { e.to_string() }
    })?;
    match (r.status().as_u16(), r.headers().get("Location")) {
        (301 | 302 | 303 | 307 | 308, Some(location)) if location.starts_with('/') => Ok(format!("https://github.com{location}")),
        (301 | 302 | 303 | 307 | 308, Some(location)) => Ok(location.to_string()),
        (404, _) => Err(format!("{url} isn't there (HTTP 404)")),
        (status, _) => Err(format!("{url} answered HTTP {status}, not a redirect")),
    }
}

/// "v2.2.0" in ".../releases/download/v2.2.0/X.ipa" or ".../releases/tag/v2.2.0".
pub fn tag_of(url: &str) -> Option<String> {
    let path = url.split(['?', '#']).next()?;
    let parts: Vec<&str> = path.split('/').collect();
    let at = parts.iter().rposition(|p| *p == "download" || *p == "tag")?;
    (parts.get(at.checked_sub(1)?) == Some(&"releases")).then(|| parts.get(at + 1).map(|t| t.to_string())).flatten()
        .filter(|t| !t.is_empty())
}

/// The id of an upload in GitHub's release storage, which a fixed tag's
/// newest asset is told apart by.
fn upload_id(location: &str) -> String {
    location.split('?').next().unwrap_or(location).rsplit('/').next().unwrap_or(location).to_string()
}

/// "1.2.3" as numbers; the leading numbers of a version that says more.
pub fn version_numbers(text: &str) -> Vec<u64> {
    let text = text.trim().trim_start_matches('v');
    let core = text.split(['-', '+', ' ']).next().unwrap_or("");
    core.split('.').map_while(|p| p.chars().take_while(char::is_ascii_digit).collect::<String>().parse().ok()).collect()
}

fn at_least(version: &[u64], minimum: &[u64]) -> bool {
    for i in 0..version.len().max(minimum.len()) {
        let (have, need) = (version.get(i).copied().unwrap_or(0), minimum.get(i).copied().unwrap_or(0));
        if have != need {
            return have > need;
        }
    }
    true
}

/// Whether Madeira's release tagged `tag` is one its stable channel takes:
/// 0.2.0 or later, and not a pre-release of it.
pub fn madeira_stable(tag: &str) -> bool {
    let version = tag.trim_start_matches('v');
    !version.contains('-') && at_least(&version_numbers(version), &MADEIRA_FIRST_STABLE)
}

/// Whether Madeira has a stable release yet; None when GitHub couldn't be
/// asked.
pub async fn madeira_stable_released() -> Option<bool> {
    match redirect_of(&format!("https://github.com/{MADEIRA_REPO}/releases/latest")).await {
        Ok(location) => Some(tag_of(&location).is_some_and(|t| madeira_stable(&t))),
        Err(e) if e.contains("404") => Some(false),
        Err(_) => None,
    }
}

/// Whether `repo` is gone from GitHub (taken down, private): its page is
/// refused, not rate-limited.
async fn repo_gone(repo: &str) -> bool {
    match client(Duration::from_secs(15)).head(format!("https://github.com/{repo}")).send().await {
        Ok(r) => !r.status().is_success() && r.status().as_u16() != 429,
        Err(_) => false,
    }
}

/// The newest `build` on `channel` that runs on iOS `ios` ("27.2"), without
/// downloading it.
pub async fn latest(build: Build, channel: Channel, ios: &str) -> Result<Release, String> {
    match build {
        Build::AltStore => altstore_versions(ios).await?.into_iter().next()
            .ok_or_else(|| format!("{ALTSTORE_SOURCE} lists no AltStore from 2.3 on for iOS {ios}.")),
        Build::Madeira if channel == Channel::Nightly => madeira_builds(1).await?.into_iter().next()
            .ok_or_else(|| "Madeira's CI has no build of main to install right now. Try again later.".into()),
        Build::Madeira => {
            let location = redirect_of(&format!("https://github.com/{MADEIRA_REPO}/releases/latest")).await?;
            let tag = tag_of(&location).ok_or_else(|| format!("no release tag in {location}"))?;
            if !madeira_stable(&tag) {
                return Err("Madeira has no stable release from 0.2.0 on yet: pick Nightly.".into());
            }
            let version = tag.trim_start_matches('v').to_string();
            Ok(Release { url: format!("https://github.com/{MADEIRA_REPO}/releases/download/{tag}/Madeira-{version}.ipa"),
                         key: tag.clone(), version, sha256: None, zipped: false, date: String::new() })
        }
        Build::Custom => Err("A custom IPA isn't downloaded.".into()),
        _ => {
            let (repo, asset) = (build.repo().unwrap_or_default(), build.asset().unwrap_or_default());
            let url = match channel {
                Channel::Stable => format!("https://github.com/{repo}/releases/latest/download/{asset}"),
                Channel::Nightly => format!("https://github.com/{repo}/releases/download/nightly/{asset}"),
            };
            match redirect_of(&url).await {
                Ok(location) => Ok(match channel {
                    Channel::Stable => {
                        let tag = tag_of(&location).ok_or_else(|| format!("no release tag in {location}"))?;
                        Release { version: tag.trim_start_matches('v').to_string(), url: location, key: tag,
                                  sha256: None, zipped: false, date: String::new() }
                    }
                    Channel::Nightly => Release { version: "nightly".into(), key: upload_id(&location), url: location,
                                                  sha256: None, zipped: false, date: String::new() },
                }),
                Err(e) if build == Build::LiveContainer && repo_gone(repo).await => {
                    logf!("catalog: {repo} isn't on GitHub ({e}); taking its last nightly from the copy");
                    Ok(Release { version: "nightly (18 September 2026)".into(), url: LC_MIRROR.into(),
                                 key: LC_MIRROR_SHA256.into(), sha256: Some(LC_MIRROR_SHA256.into()), zipped: false,
                                 date: "2026-09-18".into() })
                }
                Err(e) => Err(e),
            }
        }
    }
}

/// The versions the Advanced picker offers for `build` on `channel`, newest
/// first.
pub async fn versions(build: Build, channel: Channel, ios: &str) -> Result<Vec<Release>, String> {
    match (build, channel) {
        (Build::AltStore, _) => altstore_versions(ios).await,
        (Build::Madeira, Channel::Nightly) => madeira_builds(10).await,
        (Build::Custom, _) | (_, Channel::Nightly) => Ok(Vec::new()),
        _ => {
            let repo = build.repo().unwrap_or_default();
            let list: Vec<serde_json::Value> = api(&format!("repos/{repo}/releases?per_page=20")).await?;
            Ok(list.iter().filter(|r| r["draft"] != true && r["tag_name"] != "nightly")
                .filter(|r| build != Build::Madeira || r["tag_name"].as_str().is_some_and(madeira_stable))
                .filter_map(|r| {
                    let tag = r["tag_name"].as_str()?;
                    let asset = r["assets"].as_array()?.iter().find(|a| {
                        let n = a["name"].as_str().unwrap_or("");
                        match build.asset() {
                            Some(name) => n == name,
                            None => n.to_lowercase().starts_with("madeira") && n.ends_with(".ipa"),
                        }
                    })?;
                    let sha256 = asset["digest"].as_str().and_then(|d| d.strip_prefix("sha256:")).map(str::to_string);
                    Some(Release { version: tag.trim_start_matches('v').to_string(), key: tag.to_string(),
                                   url: asset["browser_download_url"].as_str()?.to_string(), sha256, zipped: false,
                                   date: r["published_at"].as_str().unwrap_or("").get(..10).unwrap_or("").to_string() })
                }).collect())
        }
    }
}

/// GitHub's API, which allows 60 requests an hour without signing in.
async fn api<T: serde::de::DeserializeOwned>(path: &str) -> Result<T, String> {
    let r = client(Duration::from_secs(20)).get(format!("https://api.github.com/{path}"))
        .header("Accept", "application/vnd.github+json").send().await.map_err(|e| e.to_string())?;
    let status = r.status().as_u16();
    if status == 403 || status == 429 {
        return Err("GitHub's API is limiting requests from this network for now. Try again in a while.".into());
    }
    if !r.status().is_success() {
        return Err(format!("GitHub's API answered HTTP {status}"));
    }
    r.json().await.map_err(|e| format!("GitHub's API: {e}"))
}

/// Madeira's newest CI builds of `main`, one per commit, newest first: only
/// uploads by a run of the branch in the repository itself (a fork's pull
/// request uploads the artifact too), and only those GitHub records a
/// SHA-256 for, since nothing else vouches for what nightly.link hands over.
async fn madeira_builds(count: usize) -> Result<Vec<Release>, String> {
    let list: serde_json::Value = api(&format!("repos/{MADEIRA_REPO}/actions/artifacts?name={MADEIRA_ARTIFACT}&per_page=100")).await?;
    let mut seen = Vec::new();
    let mut out = Vec::new();
    let mut artifacts: Vec<&serde_json::Value> = list["artifacts"].as_array().into_iter().flatten().collect();
    artifacts.sort_by(|a, b| b["created_at"].as_str().unwrap_or("").cmp(a["created_at"].as_str().unwrap_or("")));
    for a in artifacts {
        let run = &a["workflow_run"];
        let own = run["head_branch"] == "main" && run["head_repository_id"] == run["repository_id"];
        let sha = a["digest"].as_str().and_then(|d| d.strip_prefix("sha256:")).map(str::to_lowercase);
        let commit = run["head_sha"].as_str().unwrap_or("");
        let (Some(id), Some(sha)) = (a["id"].as_u64(), sha) else { continue };
        if !own || a["expired"] == true || a["name"] != MADEIRA_ARTIFACT || commit.len() < 7 || sha.len() != 64
            || seen.contains(&commit.to_string()) {
            continue;
        }
        seen.push(commit.to_string());
        out.push(Release { version: commit[..7].to_string(), key: sha.clone(), sha256: Some(sha), zipped: true,
                           url: format!("https://nightly.link/{MADEIRA_REPO}/actions/artifacts/{id}.zip"),
                           date: a["created_at"].as_str().unwrap_or("").get(..10).unwrap_or("").to_string() });
        if out.len() >= count {
            break;
        }
    }
    Ok(out)
}

/// AltStore Classic's versions in its source that run on iOS `ios`, newest
/// first: from 2.3 on, over HTTPS, inside the source's min/max iOS.
async fn altstore_versions(ios: &str) -> Result<Vec<Release>, String> {
    let r = client(Duration::from_secs(20)).get(ALTSTORE_SOURCE).send().await
        .map_err(|e| format!("Couldn't reach AltStore's source ({e})."))?;
    if !r.status().is_success() {
        return Err(format!("AltStore's source answered HTTP {}.", r.status()));
    }
    let doc: serde_json::Value = r.json().await.map_err(|e| format!("AltStore's source isn't readable: {e}"))?;
    let app = doc["apps"].as_array().into_iter().flatten()
        .find(|a| a["bundleIdentifier"] == "com.rileytestut.AltStore")
        .ok_or("AltStore's source doesn't list AltStore.")?;
    let os = version_numbers(ios);
    Ok(app["versions"].as_array().into_iter().flatten().filter_map(|v| {
        let version = v["version"].as_str()?;
        let url = v["downloadURL"].as_str().filter(|u| u.starts_with("https://"))?;
        let fits = |bound: &str, low: bool| {
            let b = version_numbers(bound);
            b.is_empty() || os.is_empty() || if low { at_least(&os, &b) } else { at_least(&b, &os) }
        };
        if !at_least(&version_numbers(version), &ALTSTORE_OLDEST) || !fits(v["minOSVersion"].as_str().unwrap_or(""), true)
            || !fits(v["maxOSVersion"].as_str().unwrap_or(""), false) {
            return None;
        }
        let sha256 = v["sha256"].as_str().map(str::to_lowercase).filter(|s| s.len() == 64);
        Some(Release { version: version.to_string(), url: url.to_string(),
                       key: sha256.clone().unwrap_or_else(|| url.to_string()), sha256, zipped: false,
                       date: v["date"].as_str().unwrap_or("").get(..10).unwrap_or("").to_string() })
    }).collect())
}

/// `release` as `dest`, unless the file kept there is it already; checked
/// against its SHA-256 when one is known, and to be an IPA. `progress` gets
/// bytes done and the total.
pub async fn download(build: Build, channel: Channel, release: &Release, dest: &Path,
                      progress: &dyn Fn(u64, u64)) -> Result<PathBuf, String> {
    if let Some(k) = kept(dest).filter(|k| k.key == release.key) {
        logf!("catalog: {} is {} {} already: not downloaded again", dest.display(), build.name(), k.version);
        return Ok(dest.to_path_buf());
    }
    files::make_dirs(&downloads_dir()).map_err(|e| format!("Couldn't make siboot's downloads folder: {e}"))?;
    let part = dest.with_extension("part");
    let (size, sha256) = fetch(&release.url, &part, progress).await?;
    if let Some(want) = release.sha256.as_deref().filter(|w| *w != sha256) {
        let _ = std::fs::remove_file(&part);
        return Err(format!("The download isn't the file expected (SHA-256 {sha256}, not {want}), so it isn't installed."));
    }
    let (size, sha256) = if release.zipped {
        let ipa = dest.with_extension("unzipping");
        let unpacked = crate::rt::block_in_place(|| unzip_ipa(&part, &ipa));
        let _ = std::fs::remove_file(&part);
        let size = unpacked?;
        files::replace(&ipa, &part).map_err(|e| e.to_string())?;
        (size, hash_file(&part)?)
    } else {
        (size, sha256)
    };
    if !is_zip(&part) {
        let _ = std::fs::remove_file(&part);
        return Err(format!("What came from {} isn't an IPA (an error page, say).", host_of(&release.url)));
    }
    files::replace(&part, dest).map_err(|e| format!("Couldn't keep the download: {e}"))?;
    let kept = Kept { build, channel, version: release.version.clone(), key: release.key.clone(), size, sha256 };
    let _ = state::write_private(&info_path(dest), &serde_json::to_vec_pretty(&kept).unwrap_or_default());
    Ok(dest.to_path_buf())
}

pub fn host_of(url: &str) -> String {
    url.split("://").nth(1).and_then(|rest| rest.split(['/', ':', '?']).next()).unwrap_or(url).to_string()
}

/// `url` into `dest`, written a few MB at a time (each write is a call to
/// rootshell); its size and SHA-256.
pub async fn fetch(url: &str, dest: &Path, progress: &dyn Fn(u64, u64)) -> Result<(u64, String), String> {
    let mut response = client(Duration::from_secs(20 * 60)).get(url).send().await
        .map_err(|e| format!("Couldn't download from {}: {e}", host_of(url)))?;
    if !response.status().is_success() {
        return Err(format!("{} answered HTTP {}", host_of(url), response.status()));
    }
    let total = response.content_length().unwrap_or(0);
    let mut file = std::fs::File::create(dest).map_err(|e| format!("Couldn't write the download: {e}"))?;
    let mut hasher = Sha256::new();
    let (mut received, mut pending) = (0u64, Vec::with_capacity(4 << 20));
    loop {
        match response.chunk().await {
            Ok(Some(chunk)) => {
                hasher.update(&chunk);
                received += chunk.len() as u64;
                pending.extend_from_slice(&chunk);
                if pending.len() >= 4 << 20 {
                    file.write_all(&pending).map_err(|e| format!("Couldn't write the download: {e}"))?;
                    pending.clear();
                }
                progress(received, total.max(received));
            }
            Ok(None) => break,
            Err(e) => {
                drop(file);
                let _ = std::fs::remove_file(dest);
                return Err(format!("The download broke off: {e}"));
            }
        }
    }
    file.write_all(&pending).map_err(|e| format!("Couldn't write the download: {e}"))?;
    if total > 0 && received != total {
        let _ = std::fs::remove_file(dest);
        return Err(format!("The download stopped at {received} of {total} bytes."));
    }
    Ok((received, hex::encode(hasher.finalize())))
}

fn hash_file(path: &Path) -> Result<String, String> {
    let mut file = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = file.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
        crate::rt::check_in();
    }
    Ok(hex::encode(hasher.finalize()))
}

/// The IPA inside a CI build's zip, written to `dest`; its size.
fn unzip_ipa(zip_path: &Path, dest: &Path) -> Result<u64, String> {
    let file = std::fs::File::open(zip_path).map_err(|e| e.to_string())?;
    let mut zip = zip::ZipArchive::new(std::io::BufReader::with_capacity(1 << 20, file))
        .map_err(|_| "The CI build isn't a zip.".to_string())?;
    let name = zip.file_names().find(|n| n.to_lowercase().ends_with(".ipa")).map(str::to_string)
        .ok_or("The CI build holds no IPA.")?;
    let mut entry = zip.by_name(&name).map_err(|e| e.to_string())?;
    let mut out = std::fs::File::create(dest).map_err(|e| e.to_string())?;
    let mut buf = vec![0u8; 4 << 20];
    let mut size = 0u64;
    loop {
        let n = entry.read(&mut buf).map_err(|e| format!("Couldn't unpack {name}: {e}"))?;
        if n == 0 {
            break;
        }
        out.write_all(&buf[..n]).map_err(|e| e.to_string())?;
        size += n as u64;
        crate::rt::check_in();
    }
    Ok(size)
}

/// An IPA is a zip: an error page or a cut-off download isn't.
pub fn is_zip(path: &Path) -> bool {
    let mut magic = [0u8; 4];
    std::fs::File::open(path).and_then(|mut f| f.read_exact(&mut magic)).is_ok() && &magic == b"PK\x03\x04"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tags_and_versions() {
        assert_eq!(tag_of("https://github.com/x/y/releases/download/v2.2.0/SideInstaller.ipa").as_deref(), Some("v2.2.0"));
        assert_eq!(tag_of("https://github.com/x/y/releases/tag/0.7.0-alpha").as_deref(), Some("0.7.0-alpha"));
        assert_eq!(tag_of("https://github.com/x/y/releases/latest"), None);
        assert_eq!(upload_id("https://release-assets.githubusercontent.com/github-production-release-asset/1/abc-def?sp=r"),
                   "abc-def");
        assert_eq!(version_numbers("v0.2.0"), [0, 2, 0]);
        assert_eq!(version_numbers("2.3rc"), [2, 3]);
        assert!(madeira_stable("v0.2.0") && madeira_stable("0.10.1"));
        assert!(!madeira_stable("v0.1.3") && !madeira_stable("v0.2.0-beta") && !madeira_stable("nightly"));
        assert!(at_least(&[27, 2], &[17, 4]) && !at_least(&[2, 2, 9], &[2, 3]));
    }

    #[test]
    fn builds_are_recognized_by_their_bundle_id() {
        assert_eq!(Build::recognize("com.SideStore.SideStore", false), Some(Build::SideStore));
        assert_eq!(Build::recognize("com.SideStore.SideStore.ABCDE12345", false), Some(Build::SideStore));
        assert_eq!(Build::recognize("com.kdt.livecontainer", true), Some(Build::LiveContainer));
        assert_eq!(Build::recognize("com.kdt.livecontainer", false), None);
        assert_eq!(Build::recognize("com.willfaust.madeora", false), Some(Build::Madeira));
        assert_eq!(Build::recognize("com.rileytestut.AltStore", false), Some(Build::AltStore));
        assert_eq!(Build::recognize("com.rileytestut.AltStore.Beta", false), None);
        assert_eq!(Build::recognize("com.frizzlem.sideinstaller", false), Some(Build::SideInstaller));
        assert_eq!(Build::recognize("com.example.app", false), None);
        assert_eq!(Build::Madeira.channels(false), [Channel::Nightly]);
        assert_eq!(kept_path(Build::SideStore, Channel::Nightly, None).file_name().unwrap(), "SideStore-nightly.ipa");
        assert_eq!(kept_path(Build::AltStore, Channel::Stable, Some("2.3.3")).file_name().unwrap(), "AltStore (2.3.3).ipa");
    }
}
