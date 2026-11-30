//! `siboot update`, and About's "Check for updates": the build the install
//! line carries (its SHA-256 in rootshell/install.sh on main), downloaded
//! from where install.sh takes it, checked, and put in place of
//! ~/bin/siboot.wasm. rootshell read the running program whole when it
//! started it, so the file can be replaced while it runs.

use sha2::{Digest, Sha256};
use std::path::PathBuf;
use std::time::Duration;

/// The branch siboot for rootshell is published on, as install.sh's BRANCH:
/// the test line's until it's the official one on main.
const BRANCH: &str = "rootshell";

/// Where install.sh and the build are published, raw.githubusercontent.com
/// first and jsDelivr where it's blocked, as install.sh tries them.
fn bases() -> [String; 2] {
    [format!("https://raw.githubusercontent.com/FrizzleM/siboot/{BRANCH}"),
     format!("https://cdn.jsdelivr.net/gh/FrizzleM/siboot@{BRANCH}")]
}

/// Where `siboot` runs siboot from.
pub fn executable() -> PathBuf {
    let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/"));
    home.join("bin").join("siboot.wasm")
}

fn client() -> crate::http::Client {
    crate::http::Client::builder().user_agent(concat!("siboot/", env!("CARGO_PKG_VERSION")))
        .timeout(Duration::from_secs(600)).build()
}

/// The SHA-256 install.sh carries.
fn published_sha256(install_sh: &str) -> Option<String> {
    install_sh.lines().find_map(|l| l.strip_prefix("SHA256=")).map(|s| s.trim().to_lowercase())
        .filter(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
}

/// Updates ~/bin/siboot.wasm to the published build; what it did.
pub async fn run(progress: &dyn Fn(String)) -> Result<String, String> {
    let http = client();
    let mut last = String::from("nothing answered");
    for base in bases() {
        let base = base.as_str();
        progress(format!("Checking {}", crate::catalog::host_of(base)));
        let script = match http.get(format!("{base}/rootshell/install.sh")).send().await {
            Ok(r) if r.status().is_success() => r.text().await.unwrap_or_default(),
            Ok(r) => {
                last = format!("{} answered HTTP {}", crate::catalog::host_of(base), r.status());
                continue;
            }
            Err(e) => {
                last = e.to_string();
                continue;
            }
        };
        let Some(want) = published_sha256(&script) else {
            last = "install.sh carries no SHA-256".into();
            continue;
        };
        let current = std::fs::read(executable()).ok().map(|b| hex::encode(Sha256::digest(&b)));
        if current.as_deref() == Some(want.as_str()) {
            return Ok(format!("siboot {} is the newest.", env!("CARGO_PKG_VERSION")));
        }
        progress("Downloading siboot".into());
        let bytes = match http.get(format!("{base}/rootshell/bin/siboot.wasm")).send().await {
            Ok(r) if r.status().is_success() => r.bytes().await.map_err(|e| e.to_string())?,
            Ok(r) => {
                last = format!("HTTP {}", r.status());
                continue;
            }
            Err(e) => {
                last = e.to_string();
                continue;
            }
        };
        if hex::encode(Sha256::digest(&bytes)) != want {
            last = "the download doesn't match install.sh's SHA-256 (a copy that's not updated yet)".into();
            continue;
        }
        let exe = executable();
        if let Some(dir) = exe.parent() {
            crate::rootshell::files::make_dirs(dir).map_err(|e| e.to_string())?;
        }
        let staged = exe.with_extension("new");
        std::fs::write(&staged, &bytes).map_err(|e| format!("Couldn't write {}: {e}", staged.display()))?;
        crate::rootshell::files::replace(&staged, &exe).map_err(|e| format!("Couldn't replace {}: {e}", exe.display()))?;
        return Ok("Updated. Type siboot to open the new one.".into());
    }
    Err(format!("Couldn't update siboot ({last}). Try again in a few minutes."))
}

#[cfg(test)]
mod tests {
    #[test]
    fn it_updates_from_install_shs_branch() {
        let script = include_str!("../install.sh");
        assert!(script.lines().any(|l| l == format!("BRANCH={}", super::BRANCH)));
        assert!(super::bases().iter().all(|b| b.ends_with(super::BRANCH)));
    }

    #[test]
    fn the_checksum_comes_from_install_sh() {
        let sha = "0df7d98d7c39e14053b8219eafd74b69deda737819a30aae7e6a029adca91280";
        assert_eq!(super::published_sha256(&format!("# x\nSHA256={sha}\nFILE=x")).as_deref(), Some(sha));
        assert_eq!(super::published_sha256("SHA256=nope"), None);
    }
}
