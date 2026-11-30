//! siboot's page, in Safari: siboot serves it on this iPhone and opens it
//! there (main.rs); rootshell keeps siboot running behind Safari while its
//! Location Diary Mode is on.
//!
//! The page reads siboot's state (`api/state`), sends what's tapped
//! (`api/action`), uploads an IPA picked from Files (`api/upload`), and reads
//! the log (`api/log`). Its art is SideInstaller's (`assets/`).
//!
//! How the page is kept to this iPhone, and to itself:
//!
//! * Every path starts with 128 random bits, new each run (the key). Any app
//!   on the iPhone, and any website open in Safari, can reach a loopback
//!   port, but none can guess the key.
//! * rootshell's listener takes connections on every address the iPhone
//!   has, so the Host header must name the loopback and this port: nothing
//!   from the Wi-Fi gets in, and no DNS rebinding.
//! * A POST must come from this page's own origin when Safari names one, and
//!   an action must be JSON, so a form on another site can't send one.
//! * The page loads its scripts from nowhere else, can't be framed and sends
//!   no referrer: its address carries the key. Pictures may come from the
//!   sources' own https addresses (their apps' icons).
//! * What's typed (an Apple ID's password, a code) goes to the question that
//!   asked for it and no further: it's never part of the state sent back.

use serde_json::{json, Value};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use crate::app::App;
use crate::catalog::{Build, Channel};
use crate::net::{TcpListener, TcpStream};
use crate::{logf, rt};

const PAGE: &str = include_str!("web.html");
const CSP: &str = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; \
                   img-src 'self' data: https:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
/// SideInstaller's art.
const ART: &[(&str, &[u8])] = &[
    ("SibootLogo", include_bytes!("../assets/art/SibootLogo.png")),
    ("AppLogo", include_bytes!("../assets/art/AppLogo.png")),
    ("SideStoreLogo", include_bytes!("../assets/art/SideStoreLogo.png")),
    ("LiveContainerLogo", include_bytes!("../assets/art/LiveContainerLogo.png")),
    ("MadeiraLogo", include_bytes!("../assets/art/MadeiraLogo.png")),
    ("AltStoreLogo", include_bytes!("../assets/art/AltStoreLogo.png")),
    ("AppsLogo", include_bytes!("../assets/art/AppsLogo.png")),
    ("CertsLogo", include_bytes!("../assets/art/CertsLogo.png")),
    ("EntitlementsLogo", include_bytes!("../assets/art/EntitlementsLogo.png")),
    ("JITLogo", include_bytes!("../assets/art/JITLogo.png")),
    ("PairingLogo", include_bytes!("../assets/art/PairingLogo.png")),
    ("SourcesLogo", include_bytes!("../assets/art/SourcesLogo.png")),
    ("DownloadsLogo", include_bytes!("../assets/art/DownloadsLogo.png")),
];
/// A request's head must come this soon (Safari opens connections ahead of
/// need and may never use them).
const HEAD_WAIT: Duration = Duration::from_secs(15);
/// An upload that sends nothing for this long has stopped.
const BODY_WAIT: Duration = Duration::from_secs(60);
/// siboot quits after this long without the page in use or a task.
const IDLE: Duration = Duration::from_secs(10 * 60);

struct Served {
    port: u16,
    key: String,
}

static SERVED: OnceLock<Served> = OnceLock::new();
static LAST_USE: Mutex<Option<Instant>> = Mutex::new(None);

fn used() {
    *LAST_USE.lock().unwrap_or_else(|e| e.into_inner()) = Some(Instant::now());
}

/// Serves the page on `listener` under `key`, each connection in a task of
/// its own, until siboot quits.
pub async fn serve(app: App, listener: TcpListener, key: String) {
    let _ = SERVED.set(Served { port: listener.port(), key });
    used();
    let idle = app.clone();
    rt::spawn(async move {
        loop {
            rt::time::sleep(Duration::from_secs(5)).await;
            if idle.busy() {
                used();
                continue;
            }
            let since = LAST_USE.lock().unwrap_or_else(|e| e.into_inner()).map_or(Duration::ZERO, |t| t.elapsed());
            if since >= IDLE {
                logf!("idle for {} minutes: quitting", IDLE.as_secs() / 60);
                crate::rootshell::osc::say("siboot quit after 10 idle minutes.");
                crate::state::end(0);
            }
        }
    });
    app.refresh_catalog();
    loop {
        let Ok(stream) = listener.accept().await else { continue };
        let app = app.clone();
        rt::spawn(async move {
            let _ = handle(stream, app).await;
        });
    }
}

async fn respond(stream: &mut TcpStream, status: &str, kind: &str, body: &[u8], cache: &str) -> std::io::Result<()> {
    let mut out = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nCache-Control: {cache}\r\n\
         Content-Security-Policy: {CSP}\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n\
         Connection: close\r\n\r\n",
        body.len()
    ).into_bytes();
    out.extend_from_slice(body);
    stream.write_all(&out).await?;
    stream.flush().await
}

async fn json_reply(stream: &mut TcpStream, value: &Value) -> std::io::Result<()> {
    respond(stream, "200 OK", "application/json", value.to_string().as_bytes(), "no-store").await
}

async fn read_some(stream: &mut TcpStream, buf: &mut [u8], wait: Duration) -> std::io::Result<usize> {
    rt::time::timeout(wait, stream.read(buf)).await
        .unwrap_or_else(|_| Err(std::io::Error::new(std::io::ErrorKind::TimedOut, "nothing came")))
}

async fn handle(mut stream: TcpStream, app: App) -> std::io::Result<()> {
    let Some(served) = SERVED.get() else { return Ok(()) };
    let mut buf = Vec::new();
    let mut chunk = vec![0u8; 16 * 1024];
    let end = loop {
        let n = read_some(&mut stream, &mut chunk, HEAD_WAIT).await?;
        if n == 0 {
            return Ok(());
        }
        buf.extend_from_slice(&chunk[..n]);
        if let Some(p) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break p + 4;
        }
        if buf.len() > 16 * 1024 {
            return respond(&mut stream, "431 Too Large", "text/plain", b"", "no-store").await;
        }
    };
    let head = String::from_utf8_lossy(&buf[..end]).to_string();
    let mut lines = head.split("\r\n");
    let mut first = lines.next().unwrap_or("").split(' ');
    let (method, path) = (first.next().unwrap_or("").to_string(), first.next().unwrap_or("").to_string());
    let (mut host, mut origin, mut kind, mut length) = (String::new(), None, String::new(), 0usize);
    for line in lines {
        let Some((k, v)) = line.split_once(':') else { continue };
        let v = v.trim();
        match k.trim().to_ascii_lowercase().as_str() {
            "host" => host = v.to_string(),
            "origin" => origin = Some(v.to_string()),
            "content-type" => kind = v.split(';').next().unwrap_or("").trim().to_ascii_lowercase(),
            "content-length" => length = v.parse().unwrap_or(usize::MAX),
            _ => {}
        }
    }
    let ours = [format!("127.0.0.1:{}", served.port), format!("localhost:{}", served.port)];
    if !ours.contains(&host) {
        return respond(&mut stream, "403 Forbidden", "text/plain", b"", "no-store").await;
    }
    let rest = path.strip_prefix('/').unwrap_or(&path);
    let (key, route) = rest.find('/').map_or((rest, ""), |i| (&rest[..i], &rest[i..]));
    if key != served.key {
        return respond(&mut stream, "404 Not Found", "text/plain", b"", "no-store").await;
    }
    if route.is_empty() {
        let head = format!("HTTP/1.1 301 Moved Permanently\r\nLocation: /{key}/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        return stream.write_all(head.as_bytes()).await;
    }
    if method == "POST" && origin.as_deref().is_some_and(|o| !ours.iter().any(|h| o == format!("http://{h}"))) {
        return respond(&mut stream, "403 Forbidden", "text/plain", b"", "no-store").await;
    }
    let (route, query) = route.split_once('?').unwrap_or((route, ""));
    if method == "POST" && route == "/api/upload" {
        used();
        let reply = upload(&mut stream, &app, &buf[end..], length).await;
        used();
        return json_reply(&mut stream, &reply).await;
    }
    if length > 1 << 20 {
        return respond(&mut stream, "413 Too Large", "text/plain", b"", "no-store").await;
    }
    let mut body = buf[end..].to_vec();
    while body.len() < length {
        let n = read_some(&mut stream, &mut chunk, BODY_WAIT).await?;
        if n == 0 {
            break;
        }
        body.extend_from_slice(&chunk[..n]);
    }
    body.truncate(length);
    match (method.as_str(), route) {
        ("GET", "/") => respond(&mut stream, "200 OK", "text/html; charset=utf-8", PAGE.as_bytes(), "no-store").await,
        ("GET", r) if r.starts_with("/assets/") => {
            let name = r.trim_start_matches("/assets/").trim_end_matches(".png");
            match ART.iter().find(|(n, _)| *n == name) {
                Some((_, png)) => respond(&mut stream, "200 OK", "image/png", png, "private, max-age=86400").await,
                None => respond(&mut stream, "404 Not Found", "text/plain", b"", "no-store").await,
            }
        }
        ("GET", "/certificate") => {
            // SideStore's answer to sidestore://certificate?callback_template=…,
            // opened in Safari: checked as a task, and nothing changes until
            // the user says yes to its popup.
            let started = match certificate_link(query) {
                Some((p12, password)) => app.spawn_task("certs", "Checking SideStore's certificate", move |app| async move {
                    app.use_certificate(p12, password).await
                }),
                None => Err("SideStore's answer carried no certificate siboot can read.".into()),
            };
            if let Err(e) = started {
                app.note_failure("certs", "Use SideStore's certificate", &e);
            }
            let head = format!("HTTP/1.1 303 See Other\r\nLocation: /{key}/#certs\r\nContent-Length: 0\r\n\
                                Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n");
            stream.write_all(head.as_bytes()).await
        }
        ("GET", "/api/state") => json_reply(&mut stream, &app.snapshot()).await,
        ("GET", "/api/ping") => json_reply(&mut stream, &json!({"siboot": true, "boot": crate::app::boot_id()})).await,
        ("GET", "/api/log") => {
            let text = std::fs::read_to_string(crate::state::path("siboot.log")).unwrap_or_default();
            let tail: String = text.lines().rev().take(400).collect::<Vec<_>>().into_iter().rev()
                .map(|l| format!("{l}\n")).collect();
            respond(&mut stream, "200 OK", "text/plain; charset=utf-8", tail.as_bytes(), "no-store").await
        }
        ("POST", "/api/use") => {
            used();
            json_reply(&mut stream, &json!({})).await
        }
        ("POST", "/api/action") if kind == "application/json" => {
            used();
            let request: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
            let reply = action(&app, &request).await;
            json_reply(&mut stream, &reply).await
        }
        _ => respond(&mut stream, "404 Not Found", "text/plain", b"", "no-store").await,
    }
}

/// `%XX` decoded (a `+` stays a `+`: SideStore encodes base64's).
fn percent_decode(text: &str) -> Vec<u8> {
    let hex = |c: u8| (c as char).to_digit(16).map(|d| d as u8);
    let b = text.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if let (b'%', Some(Some(hi)), Some(Some(lo))) = (b[i], b.get(i + 1).map(|c| hex(*c)), b.get(i + 2).map(|c| hex(*c))) {
            out.push(hi << 4 | lo);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    out
}

/// The .p12 and password in SideStore's callback, `data=<base64,
/// percent-encoded>&password=<as it is>`: the password comes last and may
/// hold an `&`.
fn certificate_link(query: &str) -> Option<(Vec<u8>, String)> {
    use base64::Engine;
    let (fields, password) = match query.find("password=") {
        Some(at) if at == 0 || query.as_bytes()[at - 1] == b'&' => (&query[..at], &query[at + "password=".len()..]),
        _ => (query, ""),
    };
    let data = fields.split('&').find_map(|f| f.strip_prefix("data="))?;
    let text: String = String::from_utf8(percent_decode(data)).ok()?.chars().filter(|c| !c.is_whitespace()).collect();
    let p12 = base64::engine::general_purpose::STANDARD.decode(&text)
        .or_else(|_| base64::engine::general_purpose::STANDARD_NO_PAD.decode(text.trim_end_matches('=')))
        .or_else(|_| base64::engine::general_purpose::URL_SAFE.decode(&text)).ok()?;
    let password = String::from_utf8(percent_decode(password)).unwrap_or_default();
    (p12.len() > 64 && p12.len() < 64 * 1024).then_some((p12, password))
}

fn s(r: &Value, k: &str) -> String {
    r.get(k).and_then(Value::as_str).unwrap_or("").to_string()
}

fn reply(result: Result<(), String>) -> Value {
    match result {
        Ok(()) => json!({"ok": true}),
        Err(e) => json!({"ok": false, "message": e}),
    }
}

/// What a tap on the page asks for. Long work runs as a task, and the
/// page follows it in the state.
async fn action(app: &App, r: &Value) -> Value {
    let a = s(r, "action");
    match a.as_str() {
        "choose" => {
            let build = Build::from_key(&s(r, "build")).unwrap_or(Build::SideInstaller);
            app.choose_build(build, Channel::from_key(&s(r, "channel")));
            json!({"ok": true})
        }
        "version" => {
            app.choose_version(r.get("index").and_then(Value::as_u64).map(|n| n as usize));
            json!({"ok": true})
        }
        "load_versions" => {
            app.load_versions();
            json!({"ok": true})
        }
        "install" => reply(app.start_install()),
        "cancel" => {
            app.cancel_install();
            json!({"ok": true})
        }
        "cancel_task" => {
            app.cancel_task();
            json!({"ok": true})
        }
        "dismiss" => {
            app.dismiss();
            json!({"ok": true})
        }
        "answer" => {
            let id = r.get("id").and_then(Value::as_u64).unwrap_or(0);
            let value = r.get("value").cloned().filter(|v| !v.is_null());
            json!({"ok": app.answer(id, value)})
        }
        "custom_link" => {
            let url = s(r, "url");
            reply(app.spawn_task("install", "Downloading the IPA", move |app| async move {
                app.custom_from_link(url.trim()).await
            }))
        }
        "apps" => reply(app.spawn_task("apps", "Reading the iPhone", |app| async move { app.load_apps().await })),
        "refresh" => {
            let only = r.get("bundle_id").and_then(Value::as_str).map(str::to_string);
            reply(app.spawn_task("apps", "Refreshing", move |app| async move { app.refresh(only).await }))
        }
        "delete_app" => {
            let id = s(r, "bundle_id");
            reply(app.spawn_task("apps", "Deleting", move |app| async move { app.delete_app(&id).await }))
        }
        "certs" => reply(app.spawn_task("certs", "Reading the certificates", |app| async move { app.load_certs().await })),
        "revoke" => {
            let serial = s(r, "serial");
            reply(app.spawn_task("certs", "Revoking", move |app| async move { app.revoke(&serial).await }))
        }
        "export_cert" => match app.export_certificate(&s(r, "password")).await {
            Ok(file) => json!({"ok": true, "file": file}),
            Err(e) => json!({"ok": false, "message": e}),
        },
        "targets" => reply(app.spawn_task("pairing", "Scanning", |app| async move { app.load_targets().await })),
        "write_pairing" => {
            let only = r.get("bundle_id").and_then(Value::as_str).map(str::to_string);
            reply(app.spawn_task("pairing", "Writing the pairing", move |app| async move { app.write_pairing(only).await }))
        }
        "export_pairing" => match app.export_pairing() {
            Ok(file) => json!({"ok": true, "file": file}),
            Err(e) => json!({"ok": false, "message": e}),
        },
        "pair_again" => reply(app.spawn_task("pairing", "Pairing", |app| async move { app.pair_again().await })),
        "app_ids" => reply(app.spawn_task("entitlements", "Reading the App IDs", |app| async move { app.load_app_ids().await })),
        "capabilities" => {
            let id = s(r, "app_id");
            let caps: Vec<String> = r.get("capabilities").and_then(Value::as_array).into_iter().flatten()
                .filter_map(|c| c.as_str().map(str::to_string)).collect();
            reply(app.spawn_task("entitlements", "Asking Apple", move |app| async move { app.add_capabilities(&id, caps).await }))
        }
        "jit_apps" => reply(app.spawn_task("jit", "Reading the apps", |app| async move { app.load_jit_apps().await })),
        "jit" => {
            let (id, name) = (s(r, "bundle_id"), s(r, "name"));
            reply(app.spawn_task("jit", &format!("JIT for {name}"), move |app| async move { app.enable_jit(&id, &name).await }))
        }
        "sources_refresh" => {
            app.refresh_catalog();
            json!({"ok": true})
        }
        "add_source" => reply(app.add_source(&s(r, "url"))),
        "remove_source" => {
            app.remove_source(&s(r, "url"));
            json!({"ok": true})
        }
        "source_get" => {
            let (key, index) = (s(r, "key"), r.get("index").and_then(Value::as_u64).unwrap_or(0) as usize);
            reply(app.spawn_task("install", "Downloading from the source", move |app| async move {
                app.source_download(&key, index).await
            }))
        }
        "sign_out" => {
            app.sign_out().await;
            json!({"ok": true})
        }
        "forget_team" => {
            app.forget_team();
            json!({"ok": true})
        }
        "forget_pairing" => {
            app.forget_pairing().await;
            json!({"ok": true})
        }
        "anisette" => reply(crate::apple::anisette::choose(&s(r, "url"))),
        "delete_download" => reply(crate::catalog::delete_kept(&s(r, "file"))),
        "devmode_show" | "devmode_on" => {
            let on = a == "devmode_on";
            reply(app.spawn_task("settings", "Developer Mode", move |app| async move { app.developer_mode(on).await }))
        }
        "check" => {
            app.check_network();
            json!({"ok": true})
        }
        "update" => reply(app.spawn_task("about", "Checking for updates", |app| async move { app.update_siboot().await })),
        "quit" => {
            logf!("quit from the page");
            rt::spawn(async {
                rt::time::sleep(Duration::from_millis(300)).await;
                crate::state::end(0);
            });
            json!({"ok": true})
        }
        _ => json!({"ok": false, "message": format!("siboot doesn't know “{a}”.")}),
    }
}

/// An IPA picked from Files: written to downloads/Custom.ipa a few MB at a
/// time (never all in memory), then read for what it is.
async fn upload(stream: &mut TcpStream, app: &App, first: &[u8], length: usize) -> Value {
    use std::io::Write;
    const PIECE: usize = 4 << 20;
    let fail = |m: &str| json!({"ok": false, "message": m});
    if length == 0 || length == usize::MAX {
        return fail("The file is empty.");
    }
    if app.busy() {
        return fail("siboot is busy. Try again when it’s done.");
    }
    let dir = crate::catalog::downloads_dir();
    let _ = crate::rootshell::files::make_dirs(&dir);
    let part = dir.join("Custom.part");
    let Ok(mut file) = std::fs::File::create(&part) else { return fail("Couldn't save the file.") };
    let mut piece = vec![0u8; PIECE];
    let mut filled = first.len().min(length);
    piece[..filled].copy_from_slice(&first[..filled]);
    let mut received = filled;
    let mut saved = true;
    while received < length {
        let want = (PIECE - filled).min(length - received);
        let n = read_some(stream, &mut piece[filled..filled + want], BODY_WAIT).await.unwrap_or(0);
        if n == 0 {
            break;
        }
        filled += n;
        received += n;
        if filled == PIECE {
            saved = rt::block_in_place(|| file.write_all(&piece)).is_ok();
            filled = 0;
            if !saved {
                break;
            }
        }
    }
    if saved && filled > 0 {
        saved = rt::block_in_place(|| file.write_all(&piece[..filled])).is_ok();
    }
    drop(file);
    if !saved || received < length {
        let _ = std::fs::remove_file(&part);
        return fail(if saved { "The upload stopped before the end." } else { "Couldn't save the file (is the iPhone full?)." });
    }
    if !crate::catalog::is_zip(&part) {
        let _ = std::fs::remove_file(&part);
        return fail("That file isn't an IPA.");
    }
    let dest = dir.join("Custom.ipa");
    if let Err(e) = crate::rootshell::files::replace(&part, &dest) {
        return fail(&e.to_string());
    }
    match app.set_custom(&dest) {
        Ok(custom) => json!({"ok": true, "custom": custom}),
        Err(e) => {
            let _ = std::fs::remove_file(&dest);
            fail(&e)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use base64::Engine;

    #[test]
    fn sidestores_answer_is_read() {
        let p12: Vec<u8> = (0..300u32).map(|i| (i * 7 % 256) as u8).collect();
        let b64 = base64::engine::general_purpose::STANDARD.encode(&p12);
        let encoded: String = b64.chars().map(|c| match c {
            '+' => "%2B".to_string(), '/' => "%2F".to_string(), '=' => "%3D".to_string(), c => c.to_string(),
        }).collect();
        let (got, password) = certificate_link(&format!("data={encoded}&password=A1&B2")).unwrap();
        assert_eq!((got, password.as_str()), (p12.clone(), "A1&B2"));
        let (got, password) = certificate_link(&format!("data={b64}")).unwrap();
        assert_eq!((got, password.as_str()), (p12, ""));
        assert!(certificate_link("password=x").is_none());
        assert!(certificate_link("data=%%%").is_none());
        assert_eq!(percent_decode("a%2Bb%zz%4"), b"a+b%zz%4");
    }

    #[test]
    fn the_page_sets_text_never_markup() {
        for risky in ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"] {
            assert!(!PAGE.contains(risky), "{risky}");
        }
        for (name, png) in ART {
            assert!(png.starts_with(b"\x89PNG"), "{name}");
            assert!(PAGE.contains(name), "{name} is unused");
        }
    }
}
