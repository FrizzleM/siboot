//! What an install hands the app it put on the iPhone, as SideInstaller does
//! (`Engine.performWritePairing`, PairingTargets.swift), and what Tools ›
//! Pairing writes into the apps that read a pairing file.
//!
//! On iOS 27 the only pairing there is is the RemotePairing (RPPairing)
//! record: lockdownd pairs no more, and no app could use a lockdown record
//! through the loopback anyway (SideInstaller's `placementPairingFile`). So
//! every app gets that record, where it reads it:
//!
//! * SideInstaller: `Library/Application Support/rp_pairing_file.plist`,
//!   marked imported, as Side by Side hands one over.
//! * SideStore (and the SideStore inside LiveContainer, under
//!   `Documents/SideStore`): `ALTPairingFile.mobiledevicepairing` for older
//!   builds, `PairingFile_RemoteRP.plist` with `isPairingReset` off and
//!   `activePairingProtocol` set for nightlies from 20 September 2026 on;
//!   its anisette settings set the way its users get past Apple's 503s; and
//!   `Account.sideconf`, the signing certificate, for builds that import it
//!   without asking for a password.
//! * AltStore Classic 2.3.1+: `Documents/ALTPairingFile.plist`.
//! * Madeira: `Documents/StikJIT/pairingFile.plist`, and, for a build that
//!   says it reads it, the sign-in it renews its own signing with
//!   (`Library/Application Support/SigningAccount.plist`): a developer-portal
//!   token and the anisette identity it was issued to, never the password.

use base64::{engine::general_purpose::STANDARD as B64, Engine};
use plist::{Dictionary, Value};

use crate::catalog::Build;
use crate::device::services::{self, Afc};
use crate::device::session::Session;
use crate::logf;
use crate::pairing::record::{plist_xml, PairingRecord};

/// SideStore's server "SideStore (New)", and the current Mac SideInstaller
/// reports, spelled "Mac OS X": Apple answers `macOS` with HTTP 503 since
/// 2026-11-20 (SideInstaller's `SideStoreAnisetteHandoff`).
const SIDESTORE_SERVER: &str = "https://new.ani.sidestore.io";
const SIDESTORE_CLIENT_INFO: &str = "<MacBookPro18,3> <Mac OS X;26.6;25F84> <com.apple.AuthKit/1 (com.apple.akd/1.0)>";
const SIDESTORE_USER_AGENT: &str = "AuthKit/1 (Macintosh; OS X 26.6) (com.apple.akd/1.0)";
/// Anisette hosts SideStore keeps when they're picked already: macOS-library
/// servers, and lillq's pool.
const KEPT_HOSTS: [&str; 6] = ["new.ani.sidestore.io", "mac-ani.jkcoxson.com", "ani.iloader.app", "ani3.stikstore.app",
                               "ani.jkcoxson.com", "anisette.lillq.me"];
/// Found only in SideStore binaries whose account importer asks for a
/// password, which would re-ask on every launch for a plain file.
const PROMPTING_IMPORTER: &[u8] = b"acctFileChecksum";
/// Madeira's Info.plist key naming the version of the sign-in it reads.
pub const MADEIRA_SIGNING_KEY: &str = "MadeiraSigningAccountVersion";
/// Anisette servers Madeira is given at most.
const MADEIRA_SERVERS: usize = 6;

/// Where SideStore lives in the app that carries it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SideStoreHome {
    Standalone,
    /// LiveContainer's built-in SideStore, at Documents/SideStore.
    LiveContainer,
}

impl SideStoreHome {
    fn documents(self) -> &'static str {
        match self {
            SideStoreHome::Standalone => "Documents/",
            SideStoreHome::LiveContainer => "Documents/SideStore/Documents/",
        }
    }

    fn preferences(self, bundle_id: &str) -> String {
        match self {
            SideStoreHome::Standalone => format!("Library/Preferences/{bundle_id}.plist"),
            SideStoreHome::LiveContainer => "Documents/SideStore/Library/Preferences/com.SideStore.SideStore.plist".into(),
        }
    }
}

/// What the install signed, for the hand-off to read.
pub struct Signed<'a> {
    /// The signed app's main executable and Info.plist, and, for
    /// LiveContainer + SideStore, SideStore's framework executable.
    pub main_executable: &'a [u8],
    pub sidestore_executable: Option<&'a [u8]>,
    pub info: &'a Dictionary,
}

/// A sign-in to hand over: the certificate as a .p12 (its password is the
/// certificate's machine id), the Apple ID, the developer-portal token, and
/// the anisette identity it was issued to.
pub struct SignIn {
    pub email: String,
    pub adsid: String,
    pub team: String,
    pub token: String,
    /// Unix seconds; 0 when Apple stated none.
    pub token_expires: u64,
    pub p12: Vec<u8>,
    pub p12_password: String,
    pub anisette_identifier: [u8; 16],
    pub anisette_adi_pb: Vec<u8>,
    /// The server the identity is from first, then the others of its kind.
    pub anisette_servers: Vec<String>,
}

/// What a hand-off came to, for the finished install's popup.
#[derive(Debug, Default)]
pub struct Handed {
    pub pairing: bool,
    pub certificate: bool,
    pub sign_in: bool,
    pub notes: Vec<String>,
}

/// An app's container over house_arrest; Documents only when the whole
/// container isn't vended (an App Store app with file sharing).
async fn container(session: &Session, bundle_id: &str) -> Result<(Afc, bool), String> {
    match services::app_container(session, bundle_id, false).await {
        Ok(afc) => Ok((afc, true)),
        Err(whole) => match services::app_container(session, bundle_id, true).await {
            Ok(afc) => Ok((afc, false)),
            Err(_) => Err(whole),
        },
    }
}

/// `path` relative to what was vended: the container's root, or Documents.
fn vended(path: &str, whole: bool) -> Option<String> {
    if whole {
        Some(format!("/{path}"))
    } else {
        path.strip_prefix("Documents/").map(|p| format!("/{p}"))
    }
}

async fn make_parents(afc: &mut Afc, path: &str) {
    let mut at = String::new();
    let parent = path.rsplit_once('/').map(|(d, _)| d).unwrap_or("");
    for part in parent.split('/').filter(|p| !p.is_empty()) {
        at.push('/');
        at.push_str(part);
        let _ = afc.mkdir(&at).await;
    }
}

/// Writes `data` to `path`, then reads it back and compares.
async fn write_checked(afc: &mut Afc, path: &str, data: &[u8]) -> Result<(), String> {
    make_parents(afc, path).await;
    afc.write_file(path, &mut &data[..], data.len() as u64, &mut |_, _| {}).await?;
    let back = afc.read_file(path, 4 << 20).await?;
    if back != data {
        return Err(format!("{path} reads back different from what was written ({} bytes, not {})", back.len(), data.len()));
    }
    Ok(())
}

/// A plist in the container, edited in place (a new one when there's none).
async fn update_plist(afc: &mut Afc, path: &str, edit: impl FnOnce(&mut Dictionary)) -> Result<(), String> {
    let existing = afc.read_file(path, 4 << 20).await.unwrap_or_default();
    let mut d = if existing.is_empty() {
        Dictionary::new()
    } else {
        plist::from_bytes::<Value>(&existing).ok().and_then(Value::into_dictionary).unwrap_or_default()
    };
    edit(&mut d);
    write_checked(afc, path, &plist_xml(&d)).await
}

/// Sets SideStore's anisette the way its users get past Apple's -80046 and
/// 503s; what changed, for the log.
fn sidestore_anisette(prefs: &mut Dictionary) -> Vec<&'static str> {
    let mut changes = Vec::new();
    if prefs.get("useOnDeviceAnisette").and_then(Value::as_boolean) != Some(false) {
        prefs.insert("useOnDeviceAnisette".into(), Value::Boolean(false));
        changes.push("on-device anisette off");
    }
    if prefs.get("disableAnisetteRotation").and_then(Value::as_boolean) != Some(true) {
        prefs.insert("disableAnisetteRotation".into(), Value::Boolean(true));
        changes.push("auto-rotation off");
    }
    let picked = prefs.get("menuAnisetteURL").and_then(Value::as_string).unwrap_or("");
    if !KEPT_HOSTS.contains(&crate::catalog::host_of(picked).to_lowercase().as_str()) {
        prefs.insert("menuAnisetteURL".into(), Value::String(SIDESTORE_SERVER.into()));
        changes.push("server “SideStore (New)”");
    }
    let saved = prefs.get("customAnisetteClientInfo").and_then(Value::as_string).unwrap_or("");
    if !keeps_client_info(saved) {
        prefs.insert("customAnisetteClientInfo".into(), Value::String(SIDESTORE_CLIENT_INFO.into()));
        prefs.insert("customAnisetteUserAgent".into(), Value::String(SIDESTORE_USER_AGENT.into()));
        changes.push("client info macOS 26.6, spelled “Mac OS X”");
    }
    changes
}

/// Whether client info SideStore saved signs in as it is: a Mac spelled
/// `Mac OS X`, on 10.13 or later.
fn keeps_client_info(saved: &str) -> bool {
    let Some(at) = saved.find("<Mac OS X;") else { return false };
    let version: String = saved[at + 10..].chars().take_while(|c| *c != ';' && *c != '>').collect();
    let parts = crate::catalog::version_numbers(&version);
    parts.first().is_some_and(|major| (*major, parts.get(1).copied().unwrap_or(0)) >= (10, 13))
}

/// SideStore's `Account.sideconf` JSON: the certificate it then signs with
/// instead of making its own (and revoking siboot's), and the anisette
/// identity the sign-in passed with. No password: SideStore asks for it
/// anyway, and the file sits in Documents until it's imported.
pub fn account_config(sign_in: &SignIn) -> String {
    serde_json::json!({
        "version": "2.0",
        "email": sign_in.email,
        "certificateData": B64.encode(&sign_in.p12),
        "certType": "encrypted",
        "certificatePassword": sign_in.p12_password,
        "anisetteIdentifier": B64.encode(sign_in.anisette_identifier),
        "anisetteAdiBlob": B64.encode(&sign_in.anisette_adi_pb),
    }).to_string()
}

/// The sign-in as Madeira decodes it (its `SigningAccount`). None when the
/// server in use isn't reached over HTTPS, which Madeira refuses.
pub fn madeira_signing(sign_in: &SignIn) -> Option<Dictionary> {
    let secure: Vec<Value> = sign_in.anisette_servers.iter().filter(|s| s.starts_with("https://"))
        .take(MADEIRA_SERVERS).map(|s| Value::String(s.clone())).collect();
    if sign_in.anisette_servers.first().is_none_or(|s| !s.starts_with("https://")) || sign_in.token.is_empty() {
        return None;
    }
    let mut d = Dictionary::new();
    d.insert("version".into(), Value::Integer(1.into()));
    d.insert("teamID".into(), Value::String(sign_in.team.clone()));
    d.insert("adsID".into(), Value::String(sign_in.adsid.clone()));
    d.insert("token".into(), Value::String(sign_in.token.clone()));
    d.insert("anisetteIdentifier".into(), Value::Data(sign_in.anisette_identifier.to_vec()));
    d.insert("anisetteProvisioning".into(), Value::Data(sign_in.anisette_adi_pb.clone()));
    d.insert("anisetteServers".into(), Value::Array(secure));
    if sign_in.token_expires > 0 {
        let at = std::time::UNIX_EPOCH + std::time::Duration::from_secs(sign_in.token_expires);
        d.insert("tokenExpires".into(), Value::Date(at.into()));
    }
    Some(d)
}

/// The pairing record SideStore and the others read, alone.
fn record_xml(record: &PairingRecord) -> Vec<u8> {
    record.to_remote_only_xml()
}

/// Gives `build`, just installed as `bundle_id`, what it reads. Failures
/// are notes, unless the app can't work without the pairing (SideStore).
pub async fn hand_over(session: &Session, build: Build, bundle_id: &str, record: &PairingRecord, signed: &Signed<'_>,
                       sign_in: Option<&SignIn>) -> Result<Handed, String> {
    let mut handed = Handed::default();
    let rp = record_xml(record);
    match build {
        Build::SideInstaller => {
            let (mut afc, _) = container(session, bundle_id).await?;
            let _ = afc.mkdir("/Library").await;
            write_checked(&mut afc, "/Library/Application Support/rp_pairing_file.plist", &rp).await?;
            let _ = afc.remove("/Library/Application Support/combined_pairing_file.plist").await;
            match update_plist(&mut afc, &format!("/Library/Preferences/{bundle_id}.plist"), |p| {
                p.insert("importedPairingFileName".into(), Value::String("siboot.plist".into()));
            }).await {
                Ok(()) => {}
                Err(e) => handed.notes.push(format!("SideInstaller has the pairing file, but couldn't be told it's \
                                                     imported ({e}): it may offer to pair again.")),
            }
            handed.pairing = true;
        }
        Build::SideStore | Build::LiveContainer => {
            let home = if build == Build::LiveContainer { SideStoreHome::LiveContainer } else { SideStoreHome::Standalone };
            let (mut afc, whole) = container(session, bundle_id).await?;
            let docs = home.documents();
            for name in ["ALTPairingFile.mobiledevicepairing", "PairingFile_RemoteRP.plist"] {
                let path = vended(&format!("{docs}{name}"), whole).ok_or("SideStore's Documents can't be reached")?;
                write_checked(&mut afc, &path, &rp).await?;
            }
            handed.pairing = true;
            if let Some(prefs) = vended(&home.preferences(bundle_id), whole) {
                let mut changed = Vec::new();
                match update_plist(&mut afc, &prefs, |p| {
                    p.insert("isPairingReset".into(), Value::Boolean(false));
                    p.insert("activePairingProtocol".into(), Value::String("rppairing".into()));
                    changed = sidestore_anisette(p);
                }).await {
                    Ok(()) if !changed.is_empty() => logf!("handoff: SideStore's anisette: {}", changed.join(", ")),
                    Ok(()) => {}
                    Err(e) => handed.notes.push(format!("Couldn't set SideStore's settings ({e}). If its sign-in fails \
                        with -80046 or HTTP 503, turn off On-device Anisette and Auto Rotation in its settings, and pick \
                        “SideStore (New)”.")),
                }
            }
            let executable = signed.sidestore_executable.unwrap_or(signed.main_executable);
            match sign_in {
                Some(s) if !contains(executable, PROMPTING_IMPORTER) => {
                    let path = vended(&format!("{docs}Account.sideconf"), whole).unwrap_or_default();
                    match write_checked(&mut afc, &path, account_config(s).as_bytes()).await {
                        Ok(()) => handed.certificate = true,
                        Err(e) => handed.notes.push(format!("Couldn't hand SideStore the signing certificate ({e}): it \
                                                             asks to sign itself again at its first sign-in.")),
                    }
                }
                Some(_) => handed.notes.push("This SideStore asks for a file password before it imports a \
                    certificate, so none was handed over: it offers to sign itself again at its first sign-in.".into()),
                None => {}
            }
        }
        Build::AltStore => {
            let (mut afc, whole) = container(session, bundle_id).await?;
            let path = vended("Documents/ALTPairingFile.plist", whole).unwrap_or_default();
            write_checked(&mut afc, &path, &rp).await?;
            handed.pairing = true;
            handed.notes.push("AltStore takes the pairing in as its Remote AltServer is set up, which then skips \
                               pairing.".into());
        }
        Build::Madeira => {
            let (mut afc, whole) = container(session, bundle_id).await?;
            let path = vended("Documents/StikJIT/pairingFile.plist", whole).unwrap_or_default();
            match write_checked(&mut afc, &path, &rp).await {
                Ok(()) => handed.pairing = true,
                Err(e) => handed.notes.push(format!("Couldn't hand Madeira the pairing file ({e}). Pair it under its \
                                                     Settings › JIT › JIT setup, or write it again from Tools › Pairing.")),
            }
            let reads_sign_in = signed.info.get(MADEIRA_SIGNING_KEY).is_some();
            match (sign_in.and_then(madeira_signing), reads_sign_in, whole) {
                (Some(account), true, true) => {
                    match write_checked(&mut afc, "/Library/Application Support/SigningAccount.plist", &plist_xml(&account)).await {
                        Ok(()) => handed.sign_in = true,
                        Err(e) => handed.notes.push(format!("Couldn't hand Madeira the sign-in ({e}): it won't renew \
                                                             its own signing. Refresh it under Tools › Sideloaded apps.")),
                    }
                }
                (_, false, _) => handed.notes.push("This Madeira build doesn't renew its own signing: refresh it under \
                                                    Tools › Sideloaded apps.".into()),
                _ => handed.notes.push("The sign-in for Madeira couldn't be handed over: it won't renew its own \
                                        signing. Refresh it under Tools › Sideloaded apps.".into()),
            }
        }
        Build::Custom => {}
    }
    Ok(handed)
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    haystack.windows(needle.len()).any(|w| w == needle)
}

/// One app that reads a pairing file, and where: iLoader's PAIRING_APPS
/// table, StikDebug's and idevice_pair's, as SideInstaller has it.
pub struct Target {
    pub name: &'static str,
    /// Relative to the app's Documents.
    pub path: &'static str,
    /// Restricts the entry to bundle ids containing this.
    pub bundle_contains: Option<&'static str>,
}

pub const TARGETS: &[Target] = &[
    Target { name: "SideStore", path: "ALTPairingFile.mobiledevicepairing", bundle_contains: None },
    Target { name: "LiveContainer", path: "SideStore/Documents/ALTPairingFile.mobiledevicepairing", bundle_contains: None },
    Target { name: "SideInstaller", path: "", bundle_contains: Some("sideinstaller") },
    Target { name: "Feather", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "Ksign", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "StikDebug", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "StikDebug (Sideloaded)", path: "pairingFile.plist", bundle_contains: Some("com.stik.stikdebug") },
    Target { name: "StosDebug", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "StikTest", path: "stiktest_pairing.plist", bundle_contains: None },
    Target { name: "Protokolle", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "Antrag", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "SparseBox", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "StikStore", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "ByeTunes", path: "pairing file/pairingFile.plist", bundle_contains: None },
    Target { name: "Reynard", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "Auto Capture", path: "rpPairingFile.plist", bundle_contains: None },
    Target { name: "PanicAnalyzer", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "Madeira", path: "StikJIT/pairingFile.plist", bundle_contains: None },
    Target { name: "ARMSX3", path: "pairingFile.plist", bundle_contains: None },
    Target { name: "AltStore", path: "ALTPairingFile.plist", bundle_contains: None },
];

/// The installed apps the table names: (target, bundle id, display name),
/// by display name, sideloaded StikDebug by its bundle id. In table order.
pub fn match_targets(apps: &[Dictionary]) -> Vec<(&'static Target, String, String)> {
    let text = |d: &Dictionary, k: &str| d.get(k).and_then(Value::as_string).unwrap_or("").to_string();
    let mut out: Vec<(&'static Target, String, String)> = Vec::new();
    for target in TARGETS {
        for app in apps {
            let id = text(app, "CFBundleIdentifier");
            let shown = [text(app, "CFBundleDisplayName"), text(app, "CFBundleName")].into_iter()
                .find(|n| !n.is_empty()).unwrap_or_default();
            let hit = match target.bundle_contains {
                Some(part) => id.to_lowercase().contains(part),
                None => shown == target.name && !(target.name == "StikDebug" && id.contains("com.stik.stikdebug")),
            };
            if hit && !out.iter().any(|(_, b, _)| *b == id) {
                out.push((target, id, shown));
            }
        }
    }
    out
}

/// Writes the pairing into one app of the table (Tools › Pairing): the
/// record where it reads it, and for SideStore and LiveContainer their
/// newer files and settings too.
pub async fn write_into(session: &Session, target: &Target, bundle_id: &str, record: &PairingRecord) -> Result<(), String> {
    let build = match target.name {
        "SideStore" => Some(Build::SideStore),
        "LiveContainer" => Some(Build::LiveContainer),
        "SideInstaller" => Some(Build::SideInstaller),
        _ => None,
    };
    if let Some(build) = build {
        let empty = Dictionary::new();
        let signed = Signed { main_executable: &[], sidestore_executable: None, info: &empty };
        return hand_over(session, build, bundle_id, record, &signed, None).await.map(|_| ());
    }
    let (mut afc, whole) = container(session, bundle_id).await?;
    let path = vended(&format!("Documents/{}", target.path), whole).ok_or("the app's Documents can't be reached")?;
    write_checked(&mut afc, &path, &record_xml(record)).await
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sign_in() -> SignIn {
        SignIn { email: "a@b.c".into(), adsid: "000123-45-6789".into(), team: "ABCDE12345".into(), token: "tok".into(),
                 token_expires: 1_900_000_000, p12: vec![1, 2, 3], p12_password: "MACHINE-ID".into(),
                 anisette_identifier: [7; 16], anisette_adi_pb: vec![9; 40],
                 anisette_servers: vec!["https://ani.example".into(), "http://insecure.example".into()] }
    }

    #[test]
    fn sidestore_gets_its_certificate_and_its_anisette() {
        let json: serde_json::Value = serde_json::from_str(&account_config(&sign_in())).unwrap();
        assert_eq!(json["version"], "2.0");
        assert_eq!(json["certificateData"], "AQID");
        assert_eq!(json["certificatePassword"], "MACHINE-ID");
        assert_eq!(json["anisetteIdentifier"].as_str().map(|s| B64.decode(s).unwrap()), Some(vec![7; 16]));
        assert!(json.get("password").is_none());
        let mut prefs = Dictionary::new();
        prefs.insert("menuAnisetteURL".into(), Value::String("https://ani.sidestore.io".into()));
        prefs.insert("customAnisetteClientInfo".into(), Value::String("<MacBookPro18,3> <macOS;26.6;25F84>".into()));
        assert_eq!(sidestore_anisette(&mut prefs).len(), 4);
        assert_eq!(prefs["menuAnisetteURL"].as_string(), Some(SIDESTORE_SERVER));
        assert_eq!(sidestore_anisette(&mut prefs), Vec::<&str>::new(), "a second pass changes nothing");
        assert!(keeps_client_info("<MacBookPro16,1> <Mac OS X;10.15.7;19H2>"));
        assert!(!keeps_client_info("<MacBookPro13,3> <Mac OS X;10.12.6;16G29>"));
    }

    #[test]
    fn madeira_gets_only_https_servers() {
        let d = madeira_signing(&sign_in()).unwrap();
        assert_eq!(d["teamID"].as_string(), Some("ABCDE12345"));
        assert_eq!(d["anisetteIdentifier"].as_data().map(<[u8]>::len), Some(16));
        assert_eq!(d["anisetteServers"].as_array().unwrap().len(), 1);
        assert!(d.get("tokenExpires").is_some());
        let mut insecure = sign_in();
        insecure.anisette_servers.reverse();
        assert!(madeira_signing(&insecure).is_none(), "the server in use must be https");
    }

    #[test]
    fn apps_are_matched_by_name_and_stikdebug_by_bundle() {
        let app = |id: &str, name: &str| {
            let mut d = Dictionary::new();
            d.insert("CFBundleIdentifier".into(), Value::String(id.into()));
            d.insert("CFBundleDisplayName".into(), Value::String(name.into()));
            d
        };
        let apps = [app("com.SideStore.SideStore.T", "SideStore"), app("com.stik.stikdebug.T", "StikDebug"),
                    app("com.example.x", "Feather"), app("com.other", "Notes")];
        let found: Vec<&str> = match_targets(&apps).iter().map(|(t, _, _)| t.name).collect();
        assert_eq!(found, ["SideStore", "Feather", "StikDebug (Sideloaded)"]);
        assert_eq!(vended("Documents/pairingFile.plist", false).as_deref(), Some("/pairingFile.plist"));
        assert_eq!(vended("Library/x.plist", false), None);
        assert!(contains(b"..acctFileChecksum..", PROMPTING_IMPORTER));
    }
}
