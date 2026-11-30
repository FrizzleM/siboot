//! Where siboot keeps its files, and how secrets are written.

use std::io::Write;
use std::path::{Path, PathBuf};

/// `$SIBOOT_HOME`, else `~/.siboot` (rootshell gives a program `HOME=/`,
/// its Documents folder; the Files app doesn't show a folder that starts
/// with a dot).
pub fn home() -> PathBuf {
    if let Some(dir) = std::env::var_os("SIBOOT_HOME") {
        return PathBuf::from(dir);
    }
    let base = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    base.join(".siboot")
}

pub fn path(name: &str) -> PathBuf {
    home().join(name)
}

/// There while a run goes on (and after one was stopped by Ctrl-C): the
/// `siboot` command then asks it first (main.rs `join`).
pub fn live_path() -> PathBuf {
    path("live")
}

/// Ends siboot: no longer running.
pub fn end(code: i32) -> ! {
    let _ = std::fs::remove_file(live_path());
    std::process::exit(code)
}

/// Writes `data` whole or not at all (pairing records, sessions, keys): to
/// a file beside it, then in its place. They stay in rootshell's own folder
/// (~ is rootshell's Documents), in .siboot.
pub fn write_private(path: &Path, data: &[u8]) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        crate::rootshell::files::make_dirs(dir)?;
    }
    let tmp = path.with_extension("tmp");
    {
        let mut file = std::fs::File::create(&tmp)?;
        file.write_all(data)?;
        file.sync_all()?;
    }
    crate::rootshell::files::replace(&tmp, path)
}

/// A new path for a test's files: the system's temporary folder, or
/// rootshell's /tmp (WASI has no `temp_dir` and no process id).
#[cfg(test)]
pub fn scratch(name: &str) -> PathBuf {
    let base = if cfg!(target_os = "wasi") { PathBuf::from("/tmp") } else { std::env::temp_dir() };
    base.join(format!("siboot-{:08x}-{name}", rand::random::<u32>()))
}
