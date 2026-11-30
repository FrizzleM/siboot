//! `siboot` for rootshell: SideInstaller, from a terminal. It installs
//! SideInstaller, SideStore, LiveContainer + SideStore, Madeira, AltStore or
//! any IPA onto the iPhone it runs on, signed with your Apple ID, with no
//! computer, and has SideInstaller's tools: sideloaded apps and their
//! refresh, certificates, pairing, entitlements, JIT and sources.
//!
//! rootshell runs WASI Preview 1 programs in a hidden web view and lends
//! them its sockets and TLS, so this is one WebAssembly program, the way
//! BariStore runs in rootshell: its own runtime on rootshell's one thread
//! (rt), HTTP client, pairing host, tunnel, TCP stack, device services,
//! Apple sign-in and code signing. Its page looks and works like
//! SideInstaller's app, in Safari, served on this iPhone's loopback
//! (web.rs); rootshell's Location Diary Mode keeps siboot running behind
//! Safari and Settings. Open Minis, which ran siboot as a Linux binary
//! (../minis), is gone from the App Store.

mod app;
mod apple;
mod catalog;
mod der;
mod device;
mod handoff;
mod http;
mod install;
mod log;
mod mdns;
mod net;
mod pairing;
mod rootshell;
mod rt;
mod sign;
mod siphash;
mod sources;
mod srp;
mod state;
mod update;
mod web;

use sha2::{Digest, Sha256};
use std::process::ExitCode;
use std::time::Duration;

use rootshell::osc::{say, style, BOLD, CYAN, DIM, GREEN};

#[cfg(target_arch = "wasm32")]
#[global_allocator]
static ALLOCATOR: rootshell::Nudging = rootshell::Nudging;

/// Terminal lines are 34 columns at most: the smallest iPhone upright, in
/// rootshell's 13 pt font.
pub const COLUMNS: usize = 34;

const USAGE: &str = "siboot          open siboot
siboot update   update siboot
siboot log      print the log
siboot --version";

#[derive(Debug, PartialEq)]
enum Command {
    Open,
    Update,
    Log,
    Version,
    Help,
    /// The install line's step (install.sh): the `siboot` command.
    Install,
    /// `siboot verify FILE SHA256`: whether FILE is the build the install
    /// script carries the SHA-256 of (rootshell has no sha256sum).
    Verify { file: String, sha256: String },
}

fn parse(args: &[String]) -> Result<Command, String> {
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    match words.as_slice() {
        [] => Ok(Command::Open),
        ["update"] => Ok(Command::Update),
        ["log"] => Ok(Command::Log),
        ["install"] => Ok(Command::Install),
        ["-V" | "--version"] => Ok(Command::Version),
        ["-h" | "--help" | "help"] => Ok(Command::Help),
        ["verify", file, sha] => Ok(Command::Verify { file: file.to_string(), sha256: sha.to_ascii_lowercase() }),
        [other, ..] => Err(format!("unrecognised argument `{other}`")),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let _ = rootshell::files::make_dirs(&state::home());
    // A panic ends the program (WebAssembly can't unwind): its words go to
    // the log first.
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        logf!("crash: {info}");
        default_hook(info);
    }));
    if args.first().map(String::as_str) == Some("--join") {
        return rt::block_on(join(&args[1..]));
    }
    #[cfg(debug_assertions)]
    if args.first().map(String::as_str) == Some("dev") {
        return match dev(&args[1..]) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                say(&format!("dev: {e}"));
                ExitCode::FAILURE
            }
        };
    }
    match parse(&args) {
        Err(problem) => {
            say(&format!("siboot: {problem}"));
            say(USAGE);
            ExitCode::from(2)
        }
        Ok(Command::Help) => {
            say(USAGE);
            ExitCode::SUCCESS
        }
        Ok(Command::Version) => {
            say(&format!("siboot {}", env!("CARGO_PKG_VERSION")));
            ExitCode::SUCCESS
        }
        Ok(Command::Log) => {
            match std::fs::read_to_string(state::path("siboot.log")) {
                Ok(text) => say(text.trim_end()),
                Err(_) => say("siboot hasn't run yet."),
            }
            ExitCode::SUCCESS
        }
        Ok(Command::Install) => {
            set_up_command();
            ExitCode::SUCCESS
        }
        Ok(Command::Update) => rt::block_on(async {
            match update::run(&|line| say(&line)).await {
                Ok(msg) => {
                    say(&msg);
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    say(&format!("! {e}"));
                    ExitCode::FAILURE
                }
            }
        }),
        Ok(Command::Verify { file, sha256 }) => match std::fs::read(&file) {
            Ok(bytes) if hex::encode(Sha256::digest(&bytes)) == sha256 => ExitCode::SUCCESS,
            Ok(_) => {
                say("! The download isn't the build");
                say("  this install line carries.");
                ExitCode::from(1)
            }
            Err(e) => {
                say(&format!("! Couldn't read {file}: {e}"));
                ExitCode::from(1)
            }
        },
        Ok(Command::Open) => {
            let code = rt::block_on(open());
            let _ = std::fs::remove_file(state::path("running"));
            state::end(code)
        }
    }
}

/// Where siboot answers: "<port> <key>" in ~/.siboot/running.
struct Running {
    port: u16,
    key: String,
}

impl Running {
    fn load() -> Option<Running> {
        let text = std::fs::read_to_string(state::path("running")).ok()?;
        let mut parts = text.split_whitespace();
        Some(Running { port: parts.next()?.parse().ok()?, key: parts.next()?.to_string() })
    }

    fn save(&self) {
        let _ = state::write_private(&state::path("running"), format!("{} {}", self.port, self.key).as_bytes());
    }

    fn url(&self) -> String {
        format!("http://127.0.0.1:{}/{}/", self.port, self.key)
    }
}

/// Whether a siboot answers at `r` (one running in another tab).
async fn answers(r: &Running) -> bool {
    let client = http::Client::builder().timeout(Duration::from_secs(4)).fresh_connections().build();
    match client.get(format!("{}api/ping", r.url())).send().await {
        Ok(reply) => reply.status().is_success(),
        Err(_) => false,
    }
}

/// `siboot.wasm --join …`, which the `siboot` command runs first while
/// siboot may be running in another tab (`live`): rootshell holds a new
/// tab's ifconfig, curl and mkdir until the program in another tab ends, so
/// the command runs none of them before this. Opens the running one's page
/// (the install line also sets up the command) and ends with success; ends
/// with 1 when none answers, and the command then starts one.
async fn join(args: &[String]) -> ExitCode {
    match Running::load() {
        Some(r) if answers(&r).await => {
            if args.first().map(String::as_str) == Some("install") {
                set_up_command();
            }
            say(&style(BOLD, "siboot is running already."));
            open_page(&r.url());
            ExitCode::SUCCESS
        }
        _ => {
            let _ = std::fs::remove_file(state::live_path());
            ExitCode::from(1)
        }
    }
}

/// Opens the page in Safari: rootshell does it with its Settings › Terminal
/// › Open Links from Programs on; else the link below opens with a touch
/// and hold (the address is too long for a line).
fn open_page(url: &str) {
    rootshell::osc::open_url(url);
    say(&format!("{} {}", style(GREEN, "▶"), style(BOLD, &rootshell::osc::link(url, "Open siboot"))));
    say(&style(DIM, "(no Safari? touch and hold it)"));
}

/// What to set once, before the first start: lines of 34 columns at most.
/// The README says the same in more words.
const CHECKLIST: &[&str] = &[
    "Before you start:",
    "",
    "1. Developer Mode: On",
    "   Settings › Privacy & Security",
    "   (not there? it shows once",
    "   siboot starts pairing)",
    "2. LocalDevVPN: Connect, on Wi-Fi",
    "3. rootshell › Settings › General",
    "   Location Diary Mode: On",
    "   Terminal Notifications: On",
    "4. rootshell › Settings › Terminal",
    "   Open Links from Programs: On",
    "5. Local Network: Allow",
    "   (when rootshell asks)",
];

/// The checklist, the first time siboot starts, until Return.
fn first_start() {
    let seen = state::path("welcomed");
    if seen.exists() {
        return;
    }
    for (i, line) in CHECKLIST.iter().enumerate() {
        say(&if i == 0 { style(&format!("{BOLD};{CYAN}"), line) } else { line.to_string() });
    }
    say("");
    say(&style(BOLD, "Press Return to open siboot."));
    let mut line = String::new();
    let _ = std::io::stdin().read_line(&mut line);
    let _ = state::write_private(&seen, b"");
    say("");
}

/// A port no program on the iPhone listens on: the last one while it's
/// free, so a page left open in Safari finds siboot again.
fn free_port(saved: Option<u16>) -> u16 {
    if let Some(p) = saved.filter(|p| !net::in_use(*p)) {
        return p;
    }
    loop {
        let p = 49200 + rand::random::<u16>() % 12000;
        if p != 62078 && !net::in_use(p) {
            return p;
        }
    }
}

/// siboot: serves its page until it's quit (its page's ⏻, Ctrl-C, ten
/// idle minutes).
async fn open() -> i32 {
    if !rootshell::has_recv_timeouts() {
        say("Update rootshell from the App Store");
        say("first: this one is too old for");
        say("siboot.");
        return 1;
    }
    let saved = Running::load();
    if let Some(r) = saved.as_ref() {
        if answers(r).await {
            say(&style(BOLD, "siboot is running already."));
            open_page(&r.url());
            return 0;
        }
    }
    say(&style(BOLD, &format!("siboot {}", env!("CARGO_PKG_VERSION"))));
    say(&style(DIM, "an app by Frizzle"));
    say("");
    first_start();
    let running = Running {
        port: free_port(saved.as_ref().map(|r| r.port)),
        key: saved.map(|r| r.key).filter(|k| k.len() == 32).unwrap_or_else(|| hex::encode(rand::random::<[u8; 16]>())),
    };
    let listener = match net::TcpListener::bind(running.port) {
        Ok(l) => l,
        Err(e) => {
            say(&format!("siboot can't serve its page on port {}: {e}", running.port));
            return 1;
        }
    };
    running.save();
    let _ = state::write_private(&state::live_path(), app::boot_id().as_bytes());
    device::session::note_wifi();
    logf!("siboot {} starting on port {}", env!("CARGO_PKG_VERSION"), running.port);
    open_page(&running.url());
    say("");
    say("siboot runs in this tab. It quits");
    say(&style(DIM, "after 10 idle minutes, with Quit"));
    say(&style(DIM, "in its Settings, or with Ctrl-C."));
    web::serve(app::App::new(), listener, running.key).await;
    0
}

/// The `siboot` command, as `siboot install` puts it in rootshell's startup
/// file, ~/.rootshellrc (sourced in every new tab; the functions it defines
/// stay in the tab's shell). One line, so rootshell's line-by-line fallback
/// reads it too. A siboot may be running in another tab: rootshell then
/// holds this tab's mkdir and ifconfig until that one ends, so only the
/// shell's own `[` and `cd` come before `siboot.wasm --join`, which opens
/// the running one's page. Otherwise it saves `ifconfig`'s output: whether
/// the iPhone is on Wi-Fi, and its address for pairing's announcement,
/// which a WebAssembly program can't ask for (mdns.rs, device/session.rs).
/// An update ends siboot with `update::UPDATED`: the new build starts at
/// once.
const ROOTSHELLRC: &str = "# >>> siboot >>> (https://github.com/FrizzleM/siboot)
siboot() { cd ~ || return 1; if [ -f .siboot/live ] && siboot.wasm --join \"$@\"; then return 0; fi; [ -d .siboot ] || mkdir .siboot; ifconfig > .siboot/ifconfig.txt 2>/dev/null; while siboot.wasm \"$@\"; [ $? -eq 75 ]; do set --; done; }
# <<< siboot <<<
";

/// `siboot install`: the `siboot` command in ~/.rootshellrc (an older one
/// replaced).
fn set_up_command() {
    let home = std::env::var_os("HOME").map(std::path::PathBuf::from).unwrap_or_else(|| "/".into());
    let rc = home.join(".rootshellrc");
    let old = std::fs::read_to_string(&rc).unwrap_or_default();
    match std::fs::write(&rc, with_command(&old)) {
        Ok(()) => say(&format!("{} siboot command set up", style(GREEN, "✓"))),
        Err(e) => say(&format!("Couldn't set up the siboot command: {e}")),
    }
}

/// `old` (a ~/.rootshellrc) with siboot's lines in place of any earlier ones.
fn with_command(old: &str) -> String {
    let mut kept = String::new();
    let mut ours = false;
    for line in old.lines() {
        if line.starts_with("# >>> siboot >>>") {
            ours = true;
        } else if line.starts_with("# <<< siboot <<<") {
            ours = false;
        } else if !ours {
            kept.push_str(line);
            kept.push('\n');
        }
    }
    if !kept.is_empty() && !kept.ends_with("\n\n") {
        kept.push('\n');
    }
    kept.push_str(ROOTSHELLRC);
    kept
}

/// `siboot dev sign <in.ipa> <out.ipa> <cert.der> <key.pk8.der> <team>`
/// (debug builds only): signs an IPA as an install does, with a stand-in
/// profile and the entitlements every profile has, for checking the
/// signatures off the iPhone.
#[cfg(debug_assertions)]
fn dev(args: &[String]) -> Result<(), String> {
    use plist::Value;
    use sign::bundle::{self, Kind, Plan, Signing};
    let usage = "dev sign <in.ipa> <out.ipa> <cert.der> <key.pk8.der> <team>";
    let [what, input, output, cert, key, team] = args else { return Err(usage.into()) };
    if what != "sign" {
        return Err(usage.into());
    }
    let leaf = std::fs::read(cert).map_err(|e| e.to_string())?;
    let key = {
        use rsa::pkcs8::DecodePrivateKey;
        rsa::RsaPrivateKey::from_pkcs8_der(&std::fs::read(key).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?
    };
    let started = std::time::Instant::now();
    let mut ipa = bundle::Ipa::read(std::path::Path::new(input), &|_, _| {})?;
    let main = ipa.main_app()?;
    let main_new = install::new_identifier(&main.id, team);
    let mut entitlements = plist::Dictionary::new();
    entitlements.insert("application-identifier".into(), Value::String(format!("{team}.{main_new}")));
    entitlements.insert("com.apple.developer.team-identifier".into(), Value::String(team.clone()));
    entitlements.insert("get-task-allow".into(), Value::Boolean(true));
    let mut planned = std::collections::HashMap::new();
    for b in ipa.bundles()?.iter().filter(|b| b.kind != Kind::Framework) {
        let new_id = if b.dir == main.dir { main_new.clone() }
                     else { b.id.replacen(&main.id, &main_new, 1) };
        say(&format!("{} {} -> {new_id}", b.dir, b.id));
        planned.insert(b.dir.clone(), Signing { new_id, profile: b"profile".to_vec(), entitlements: entitlements.clone() });
    }
    let common_name = der::cert_info(&leaf).ok().and_then(|i| der::name_value(i.subject, "2.5.4.3")).unwrap_or_default();
    let plan = Plan {
        identity: sign::codesign::Identity { leaf, chain: vec![], key, team: team.clone(), common_name },
        bundles: planned, info_edits: Default::default(), add_files: vec![],
    };
    bundle::sign(&mut ipa, &plan, &mut |n, t| say(&format!("signed {n} of {t}")))?;
    let size = ipa.write(std::path::Path::new(output))?;
    say(&format!("{size} bytes in {:.1} s", started.elapsed().as_secs_f64()));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(text: &str) -> Vec<String> {
        text.split_whitespace().map(String::from).collect()
    }

    #[test]
    fn commands_parse() {
        assert_eq!(parse(&[]).unwrap(), Command::Open);
        assert_eq!(parse(&line("update")).unwrap(), Command::Update);
        assert_eq!(parse(&line("log")).unwrap(), Command::Log);
        assert_eq!(parse(&line("verify bin/x.wasm ABC")).unwrap(),
                   Command::Verify { file: "bin/x.wasm".into(), sha256: "abc".into() });
        for bad in ["check", "log now", "pair", "verify x"] {
            assert!(parse(&line(bad)).is_err(), "{bad}");
        }
    }

    #[test]
    fn the_command_replaces_an_older_one_and_keeps_the_rest() {
        let first = with_command("alias ll='ls -l'\n");
        assert!(first.starts_with("alias ll='ls -l'\n\n# >>> siboot >>>"));
        assert_eq!(with_command(&first.replace("set --; done; }", "old; }")), first);
        assert_eq!(with_command("").matches("siboot() {").count(), 1);
        assert!(CHECKLIST.iter().chain(USAGE.lines().collect::<Vec<_>>().iter()).all(|l| l.chars().count() <= COLUMNS));
    }
}
