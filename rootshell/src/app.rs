//! siboot while it runs: SideInstaller's app, served as a page. The state
//! the page shows, the install run with SideInstaller's eight steps, the one
//! tool task at a time, the popups it asks through, and the device and
//! Apple sessions it keeps between them (BariStore's app.rs is the model).

use plist::{Dictionary, Value};
use serde::Serialize;
use serde_json::{json, Value as Json};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::{oneshot, Mutex as AsyncMutex};

use crate::apple::{anisette, gsa, portal};
use crate::catalog::{self, Build, Channel, Release};
use crate::device::{jit, services, session::{self, OpenError, Session}};
use crate::handoff::{self, SignIn};
use crate::install::{self, Installed};
use crate::pairing::{flow, record::PairingRecord};
use crate::{logf, rt, sources, state};

/// SideInstaller's eight steps, as its Install tab names them.
const STEPS: [&str; 8] = ["network", "pair", "connect", "signin", "download", "sign", "install", "finish"];

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum StepState {
    Pending,
    Active,
    /// Running, but waiting on the user.
    Waiting,
    Done,
    Failed,
}

#[derive(Clone, Serialize)]
pub struct StepView {
    pub key: &'static str,
    pub title: String,
    pub state: StepState,
}

/// What to do about a stop, as SideInstaller's guides say it.
#[derive(Clone, Serialize)]
pub struct Guide {
    pub title: String,
    pub steps: Vec<String>,
    /// A button: an action of the page's ("devmode_show", "certs") or a link.
    pub action: Option<(String, String)>,
}

/// How an install ended well.
#[derive(Clone, Serialize)]
pub struct Done {
    pub title: String,
    pub notes: Vec<String>,
    /// The Apple ID isn't trusted on this iPhone yet.
    pub trust: bool,
    /// The app's URL scheme, for an Open button.
    pub open: Option<String>,
    /// LiveContainer's certificate import link, for its JIT-less mode.
    pub lc_certificate: Option<String>,
}

/// The Install tab's run.
#[derive(Clone, Default, Serialize)]
pub struct Run {
    pub build: String,
    pub name: String,
    pub running: bool,
    pub steps: Vec<StepView>,
    pub status: String,
    pub progress: Option<u32>,
    pub error: String,
    pub guide: Option<Guide>,
    pub done: Option<Done>,
}

/// A tool's task (a refresh, a revoke, JIT…), shown on its page.
#[derive(Clone, Default, Serialize)]
pub struct Task {
    pub tool: String,
    pub title: String,
    pub status: String,
    pub progress: Option<u32>,
    pub running: bool,
    pub error: String,
    pub result: String,
}

/// A popup waiting for an answer.
#[derive(Clone, Default, Serialize)]
pub struct Question {
    pub id: u64,
    /// "signin" | "code" | "choice" | "confirm" | "guide" | "pairing"
    pub kind: String,
    pub title: String,
    pub message: String,
    pub options: Vec<String>,
    pub steps: Vec<String>,
    pub notes: Vec<String>,
    pub button: String,
    pub email: String,
}

#[derive(Clone, Default, Serialize)]
pub struct DeviceInfo {
    pub paired: bool,
    pub name: String,
    pub udid: String,
    pub model: String,
    pub ios: String,
    pub devmode: Option<bool>,
    pub vpn: Option<bool>,
}

#[derive(Clone, Default, Serialize)]
pub struct AccountInfo {
    pub email: String,
    pub team: String,
    pub team_name: String,
    pub free: Option<bool>,
}

/// What the Install tab will install.
#[derive(Clone, Serialize)]
pub struct Choice {
    pub build: Build,
    pub channel: Channel,
    /// One picked under Advanced; None takes the newest.
    pub version: Option<Release>,
}

/// An IPA of the user's, for Custom.
#[derive(Clone, Serialize)]
pub struct Custom {
    pub path: String,
    pub name: String,
    pub bundle_id: String,
    pub version: String,
    pub size: u64,
    /// One of SideInstaller's builds, set up as its download is.
    pub recognized: Option<Build>,
}

#[derive(Default)]
struct Inner {
    device: DeviceInfo,
    account: AccountInfo,
    choice: Option<Choice>,
    custom: Option<Custom>,
    run: Run,
    task: Option<Task>,
    question: Option<Question>,
    answers: HashMap<u64, oneshot::Sender<Option<Json>>>,
    next_id: u64,
    /// While pairing waits for Settings, and the code once it asks.
    pairing: Option<Option<String>>,
    versions: Option<(String, Result<Vec<Release>, String>)>,
    madeira_stable: Option<bool>,
    apps: Option<Vec<Json>>,
    certs: Option<Vec<portal::CertSummary>>,
    targets: Option<Vec<Json>>,
    app_ids: Option<Vec<Json>>,
    jit_apps: Option<Vec<Json>>,
    catalog: Vec<sources::App>,
    sources: Vec<sources::Source>,
    refreshing: bool,
}

type Apple = (gsa::GrandSlam, gsa::Account);

#[derive(Clone)]
pub struct App {
    inner: Arc<Mutex<Inner>>,
    session: Arc<AsyncMutex<Option<Arc<Session>>>>,
    apple: Arc<AsyncMutex<Option<Arc<Apple>>>>,
    busy: Arc<AsyncMutex<()>>,
    run_handle: Arc<Mutex<Option<rt::JoinHandle<()>>>>,
    task_handle: Arc<Mutex<Option<rt::JoinHandle<()>>>>,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn text(d: &Dictionary, k: &str) -> String {
    d.get(k).and_then(Value::as_string).unwrap_or("").to_string()
}

/// An installed app's name as its Home Screen shows it.
fn display_name(d: &Dictionary) -> String {
    [text(d, "CFBundleDisplayName"), text(d, "CFBundleName"), text(d, "CFBundleIdentifier")]
        .into_iter().find(|n| !n.is_empty()).unwrap_or_default()
}

const DEVMODE_OFF: &str = "Developer Mode is off on this iPhone, and iOS installs and opens no signed app without it.";
const NO_DEVICE: &str = "siboot has no pairing with this iPhone yet: install something first, or pair under Tools › \
                         Pairing.";

impl App {
    pub fn new() -> App {
        let app = App {
            inner: Arc::new(Mutex::new(Inner::default())),
            session: Arc::default(),
            apple: Arc::default(),
            busy: Arc::default(),
            run_handle: Arc::default(),
            task_handle: Arc::default(),
        };
        {
            let mut i = lock(&app.inner);
            if let Some(r) = flow::load_record() {
                i.device.paired = true;
                i.device.udid = r.peer.udid.clone();
                i.device.name = r.peer.name.clone();
                i.device.model = r.peer.model.clone();
            }
            if let Some(a) = gsa::Account::load() {
                i.account.email = a.email;
            }
            if let Some((id, name, free)) = saved_team() {
                i.account.team = id;
                i.account.team_name = name;
                i.account.free = free;
            }
            i.catalog = sources::cached_catalog();
            i.sources = sources::sources();
            i.run.steps = steps_for(Build::SideInstaller);
        }
        let _ = std::fs::remove_file(install::signed_path());
        app
    }

    // ------------------------------------------------------------ the page

    pub fn snapshot(&self) -> Json {
        let i = lock(&self.inner);
        let choice = i.choice.clone().unwrap_or(Choice { build: Build::SideInstaller, channel: Channel::Stable, version: None });
        let builds: Vec<Json> = Build::ALL.iter().map(|b| json!({
            "key": b.key(), "name": b.name(), "short": b.short(),
            "channels": b.channels(i.madeira_stable == Some(true)),
        })).collect();
        let downloads: Vec<Json> = catalog::all_kept().into_iter().map(|(p, k)| json!({
            "file": p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default(),
            "name": k.build.name(), "channel": k.channel, "version": k.version, "size": k.size,
        })).collect();
        let installed = install::installed();
        let updates = sources_updates(&i.catalog, &installed);
        json!({
            "version": env!("CARGO_PKG_VERSION"),
            "boot": boot_id(),
            "device": i.device,
            "account": i.account,
            "choice": choice,
            "builds": builds,
            "custom": i.custom,
            "run": i.run,
            "task": i.task,
            "question": i.question,
            "pairing": i.pairing.as_ref().map(|code| json!({"code": code})),
            "versions": i.versions.as_ref().map(|(k, r)| match r {
                Ok(list) => json!({"key": k, "list": list}),
                Err(e) => json!({"key": k, "error": e}),
            }),
            "apps": i.apps,
            "certs": i.certs,
            "targets": i.targets,
            "app_ids": i.app_ids,
            "jit_apps": i.jit_apps,
            "sources": i.sources,
            "suggested": sources::suggested(&i.sources),
            "catalog": i.catalog,
            "refreshing": i.refreshing,
            "updates": updates,
            "installed": installed,
            "downloads": downloads,
            "anisette": anisette::chosen().unwrap_or_default(),
            "anisette_servers": anisette::SERVERS,
        })
    }

    // ------------------------------------------------------------ popups

    /// Shows a popup and waits for its answer (None: closed).
    pub async fn ask(&self, mut q: Question) -> Option<Json> {
        let (tx, rx) = oneshot::channel();
        {
            let mut i = lock(&self.inner);
            i.next_id += 1;
            q.id = i.next_id;
            i.answers.insert(q.id, tx);
            i.question = Some(q);
        }
        let answer = rx.await.ok().flatten();
        lock(&self.inner).question = None;
        answer
    }

    pub fn answer(&self, id: u64, value: Option<Json>) -> bool {
        let tx = lock(&self.inner).answers.remove(&id);
        tx.is_some_and(|tx| tx.send(value).is_ok())
    }

    async fn choose(&self, title: &str, message: &str, options: Vec<String>) -> Option<String> {
        self.ask(Question { kind: "choice".into(), title: title.into(), message: message.into(), options, ..Default::default() })
            .await.and_then(|v| v.as_str().map(str::to_string))
    }

    async fn confirm(&self, title: &str, message: &str, button: &str) -> bool {
        self.ask(Question { kind: "confirm".into(), title: title.into(), message: message.into(), button: button.into(),
                            ..Default::default() }).await == Some(json!(true))
    }

    async fn guide(&self, title: &str, steps: &[&str], notes: &[&str], button: &str) -> bool {
        self.ask(Question { kind: "guide".into(), title: title.into(), button: button.into(),
                            steps: steps.iter().map(|s| s.to_string()).collect(),
                            notes: notes.iter().map(|s| s.to_string()).collect(), ..Default::default() })
            .await == Some(json!(true))
    }

    /// Questions from install.rs, as choice popups.
    fn asker(&self) -> Box<install::Asker> {
        let app = self.clone();
        Box::new(move |title, message, options| {
            let app = app.clone();
            Box::pin(async move { app.choose(&title, &message, options).await })
        })
    }

    // ------------------------------------------------------------ tasks

    /// Whether the install or a tool's task is running.
    pub fn busy(&self) -> bool {
        self.busy.try_lock().is_err()
    }

    /// A tool's failure that came without a task to show it in (SideStore's
    /// answer while siboot was busy): shown unless a task is running.
    pub fn note_failure(&self, tool: &str, title: &str, error: &str) {
        logf!("{tool}: {error}");
        let mut i = lock(&self.inner);
        if !i.task.as_ref().is_some_and(|t| t.running) {
            i.task = Some(Task { tool: tool.into(), title: title.into(), error: error.into(), ..Default::default() });
        }
    }

    fn status(&self, text: impl Into<String>) {
        let text = text.into();
        let mut i = lock(&self.inner);
        if i.run.running {
            i.run.status = text;
            i.run.progress = None;
        } else if let Some(t) = i.task.as_mut() {
            t.status = text;
            t.progress = None;
        }
    }

    fn progress(&self, text: impl Into<String>, pct: u32) {
        let text = text.into();
        let mut i = lock(&self.inner);
        if i.run.running {
            i.run.status = text;
            i.run.progress = Some(pct.min(100));
        } else if let Some(t) = i.task.as_mut() {
            t.status = text;
            t.progress = Some(pct.min(100));
        }
    }

    /// Runs `job` as the one tool task; its message or error ends it.
    pub fn spawn_task<F, Fut>(&self, tool: &str, title: &str, job: F) -> Result<(), String>
    where F: FnOnce(App) -> Fut + 'static, Fut: std::future::Future<Output = Result<String, String>> + 'static {
        {
            // The busy lock is taken once the task runs: two taps before then
            // would both pass it.
            let i = lock(&self.inner);
            if self.busy() || i.run.running || i.task.as_ref().is_some_and(|t| t.running) {
                return Err("siboot is busy with something else: wait for it to finish.".into());
            }
        }
        let app = self.clone();
        let (tool, title) = (tool.to_string(), title.to_string());
        lock(&self.inner).task = Some(Task { tool: tool.clone(), title: title.clone(), running: true, ..Default::default() });
        let handle = rt::spawn(async move {
            let _guard = app.busy.lock().await;
            logf!("task: {title}");
            let result = job(app.clone()).await;
            let mut i = lock(&app.inner);
            let t = i.task.get_or_insert_with(Task::default);
            t.running = false;
            t.progress = None;
            match result {
                Ok(msg) => {
                    logf!("task: done: {msg}");
                    t.result = msg;
                }
                Err(e) => {
                    logf!("task: failed: {e}");
                    t.error = e;
                }
            }
        });
        *lock(&self.task_handle) = Some(handle);
        Ok(())
    }

    /// Stops the tool task that runs (a pairing waiting for Settings, JIT
    /// serving an app, a download), as Cancel stops an install.
    pub fn cancel_task(&self) {
        if let Some(h) = lock(&self.task_handle).take() {
            h.abort();
        }
        let mut i = lock(&self.inner);
        if let Some(t) = i.task.as_mut().filter(|t| t.running) {
            logf!("task: cancelled: {}", t.title);
            t.running = false;
            t.progress = None;
            t.error = "Cancelled.".into();
        }
        if !i.run.running {
            i.question = None;
            i.pairing = None;
            i.answers.clear();
        }
    }

    pub fn dismiss(&self) {
        let mut i = lock(&self.inner);
        if i.task.as_ref().is_some_and(|t| !t.running) {
            i.task = None;
        }
        if !i.run.running && (i.run.done.is_some() || !i.run.error.is_empty()) {
            let build = Build::from_key(&i.run.build).unwrap_or(Build::SideInstaller);
            i.run = Run { steps: steps_for(build), ..Default::default() };
        }
    }

    // ------------------------------------------------------------ the device

    /// Wi-Fi and LocalDevVPN, noted for the header.
    /// The header's tunnel dot: Wi-Fi and LocalDevVPN checked in the
    /// background, unless an install or a task is using them.
    pub fn check_network(&self) {
        if self.busy() || lock(&self.inner).run.running {
            return;
        }
        let app = self.clone();
        rt::spawn(async move {
            let route = session::route_quietly().await;
            lock(&app.inner).device.vpn = Some(route.is_ok());
        });
    }

    /// About › Check for updates: the published build put in place of this
    /// one, which runs the next time siboot is opened.
    pub async fn update_siboot(&self) -> Result<String, String> {
        let app = self.clone();
        crate::update::run(&move |line| app.status(line)).await
    }

    async fn check_route(&self) -> Result<(), &'static str> {
        let route = session::route().await;
        lock(&self.inner).device.vpn = Some(route.is_ok());
        route
    }

    /// A live session (reused while it answers), or why there's none.
    async fn device(&self) -> Result<Arc<Session>, OpenError> {
        let mut guard = self.session.lock().await;
        if let Some(s) = guard.as_ref() {
            // Bounded: after rootshell was in the background, a tunnel iOS
            // took away may never answer.
            if let Ok(Ok(dm)) = rt::time::timeout(Duration::from_secs(10), services::developer_mode(s)).await {
                lock(&self.inner).device.devmode = dm;
                return Ok(s.clone());
            }
            logf!("device: the kept tunnel doesn't answer; opening a new one");
            *guard = None;
        }
        self.check_route().await.map_err(|e| OpenError::NoVpn(e.into()))?;
        let record = flow::load_record().ok_or(OpenError::NotPaired)?;
        let s = match rt::time::timeout(Duration::from_secs(45), Session::open(&record)).await {
            Ok(opened) => Arc::new(opened?),
            Err(_) => return Err(OpenError::NoVpn(session::NO_ROUTE.into())),
        };
        let values = services::device_values(&s).await.unwrap_or_default();
        let dm = services::developer_mode(&s).await.ok().flatten();
        {
            let mut i = lock(&self.inner);
            let d = &mut i.device;
            d.devmode = dm;
            d.paired = true;
            let field = |k: &str, rsd: &str| [values.get(k), s.properties.get(rsd)].into_iter().flatten()
                .find_map(Value::as_string).map(str::to_string).filter(|v| !v.is_empty());
            d.udid = field("UniqueDeviceID", "UniqueDeviceID").unwrap_or_else(|| s.udid.clone());
            d.name = field("DeviceName", "DeviceName").unwrap_or_else(|| record.peer.name.clone());
            d.model = field("ProductType", "ProductType").unwrap_or_else(|| record.peer.model.clone());
            d.ios = field("ProductVersion", "OSVersion").unwrap_or_default();
        }
        *guard = Some(s.clone());
        Ok(s)
    }

    /// The device for a tool: a pairing is needed already.
    async fn device_for_tool(&self) -> Result<Arc<Session>, String> {
        match self.device().await {
            Ok(s) => Ok(s),
            Err(OpenError::NotPaired) => Err(NO_DEVICE.into()),
            Err(e) => Err(e.to_string()),
        }
    }

    /// A new pairing: announced to Settings, the code shown when it asks.
    async fn pair_now(&self) -> Result<PairingRecord, String> {
        let go = self.ask(Question {
            kind: "pairing".into(), title: "Pair this iPhone with siboot".into(), button: "Start pairing".into(),
            steps: vec![
                "Tap Start pairing, then open Settings › Privacy & Security › Developer Mode.".into(),
                "Scroll to the bottom and tap Pair with siboot.".into(),
                "Enter your passcode, then the 6-digit code siboot shows. It comes as a notification too.".into(),
                "Come back to Safari once Settings says it's paired.".into(),
            ],
            notes: vec![
                "No Developer Mode under Privacy & Security? It shows once siboot is waiting to pair: look again after \
                 tapping Start pairing.".into(),
                "rootshell keeps siboot running while you're in Settings only with its Location Diary Mode on.".into(),
            ],
            ..Default::default()
        }).await == Some(json!(true));
        if !go {
            return Err("Pairing cancelled.".into());
        }
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let app = self.clone();
        let watcher = rt::spawn(async move {
            while let Some(ev) = rx.recv().await {
                match ev {
                    flow::Event::Waiting => {
                        lock(&app.inner).pairing = Some(None);
                        app.status("Waiting for Settings: tap Pair with siboot");
                    }
                    flow::Event::Code { code, attempt } => {
                        lock(&app.inner).pairing = Some(Some(code));
                        app.status(if attempt > 1 { "Type the new code in Settings" } else { "Type the code in Settings" });
                    }
                    flow::Event::WrongCode { attempts_left } => {
                        lock(&app.inner).pairing = Some(None);
                        app.status(format!("That code was wrong. Tap Pair with siboot again: a new code comes \
                                            ({attempts_left} tries left)."));
                    }
                    flow::Event::Paired { name } => app.status(format!("Paired with {name}")),
                }
            }
        });
        let result = flow::run(tx).await;
        let _ = watcher.await;
        lock(&self.inner).pairing = None;
        let record = result?;
        *self.session.lock().await = None;
        {
            let mut i = lock(&self.inner);
            i.device.paired = true;
            i.device.udid = record.peer.udid.clone();
            i.device.name = record.peer.name.clone();
            i.device.model = record.peer.model.clone();
            i.targets = None;
        }
        Ok(record)
    }

    // ------------------------------------------------------------ Apple

    /// The signed-in Apple ID: kept while its token lasts, the saved one
    /// renewed without a password, else a sign-in popup.
    async fn apple(&self) -> Result<Arc<Apple>, String> {
        let mut guard = self.apple.lock().await;
        if let Some(a) = guard.as_ref().filter(|a| a.1.token_fresh()) {
            return Ok(a.clone());
        }
        let saved = gsa::Account::load();
        if saved.is_some() {
            self.status("Signing in with the saved sign-in");
            match gsa::resume().await {
                Ok(pair) => {
                    let pair = Arc::new(pair);
                    *guard = Some(pair.clone());
                    return Ok(pair);
                }
                Err(e) => logf!("apple: the saved sign-in didn't work ({e}); asking for the password"),
            }
        }
        let email = saved.map(|a| a.email).unwrap_or_default();
        let answer = self.ask(Question {
            kind: "signin".into(), title: "Sign in with your Apple ID".into(), email,
            message: "Your password goes only to Apple, as a proof it can check, and is never saved. siboot keeps the \
                      sign-in Apple gives back, so it asks again only once that runs out.".into(),
            ..Default::default()
        }).await.ok_or("Sign-in cancelled.")?;
        let email = answer["email"].as_str().unwrap_or("").trim().to_lowercase();
        let password = answer["password"].as_str().unwrap_or("").to_string();
        if email.is_empty() || password.is_empty() {
            return Err("Sign-in cancelled.".into());
        }
        let app = self.clone();
        let ask: Box<gsa::CodeAsker> = Box::new(move |prompt| {
            let app = app.clone();
            Box::pin(async move {
                let options: Vec<String> = prompt.options.iter().map(|(v, l)| format!("{v}\t{l}")).collect();
                app.ask(Question { kind: "code".into(), title: "Verification code".into(), message: prompt.message,
                                   options, ..Default::default() })
                    .await.and_then(|v| v.as_str().map(str::to_string))
            })
        });
        let app = self.clone();
        let status = move |t: String| app.status(t);
        let (gs, account) = gsa::login(&email, &password, ask.as_ref(), &status).await.map_err(|e| match e {
            gsa::LoginError::Cancelled => "Sign-in cancelled.".to_string(),
            e => e.to_string(),
        })?;
        account.save().map_err(|e| format!("Signed in, but the sign-in couldn't be kept: {e}"))?;
        lock(&self.inner).account.email = account.email.clone();
        let pair = Arc::new((gs, account));
        *guard = Some(pair.clone());
        Ok(pair)
    }

    /// The team that signs: saved, or asked once when Apple lists several.
    async fn team(&self, apple: &Apple) -> Result<portal::Team, String> {
        if let Some((id, name, Some(free))) = saved_team() {
            return Ok(portal::Team { id, name, free });
        }
        self.status("Reading your developer teams");
        let teams = portal::Portal { gs: &apple.0, account: &apple.1 }.teams().await.map_err(|e| e.to_string())?;
        let team = match teams.len() {
            0 => return Err("This Apple ID is on no developer team, so Apple signs nothing for it.".into()),
            1 => teams[0].clone(),
            _ => {
                let labels: Vec<String> = teams.iter().map(|t| format!("{} · {} ({})", if t.free { "Free" } else { "Paid" },
                                                                      t.name, t.id)).collect();
                let pick = self.choose("Which team signs?", "A free team's apps last 7 days; a paid team's last a year. \
                                       siboot asks once for this Apple ID (Settings › Account › Team asks again).",
                                       labels.clone()).await.ok_or("Cancelled.")?;
                teams.into_iter().zip(labels).find(|(_, l)| *l == pick).map(|(t, _)| t).ok_or("Cancelled.")?
            }
        };
        let _ = state::write_private(&state::path("team"), format!("{}\n{}\n{}", team.id, team.name,
                                                                  if team.free { "free" } else { "paid" }).as_bytes());
        let mut i = lock(&self.inner);
        i.account.team = team.id.clone();
        i.account.team_name = team.name.clone();
        i.account.free = Some(team.free);
        Ok(team)
    }

    /// What SideStore and Madeira take over with a sign-in.
    async fn sign_in_handoff(&self, apple: &Apple, team: &portal::Team, cert: &portal::DevCert) -> Option<SignIn> {
        let (identifier, adi_pb, server) = {
            let a = apple.0.anisette.lock().await;
            let (id, pb) = a.identity()?;
            (id, pb, a.server().to_string())
        };
        let mut servers = vec![server.clone()];
        servers.extend(anisette::SERVERS.iter().filter(|s| **s != server && !s.contains("win.")).map(|s| s.to_string()));
        let p12 = crate::sign::p12::pkcs12(&cert.der, &cert.key, &cert.machine_id, "siboot").ok()?;
        Some(SignIn {
            email: apple.1.email.clone(), adsid: apple.1.adsid.clone(), team: team.id.clone(),
            token: apple.1.xcode_token.clone(), token_expires: apple.1.xcode_expiry_ms / 1000, p12,
            p12_password: cert.machine_id.clone(), anisette_identifier: identifier, anisette_adi_pb: adi_pb,
            anisette_servers: servers,
        })
    }

    // ------------------------------------------------------------ Install

    pub fn choose_build(&self, build: Build, channel: Channel) {
        let mut i = lock(&self.inner);
        let channel = if build.channels(i.madeira_stable == Some(true)).contains(&channel) { channel }
                      else { build.channels(i.madeira_stable == Some(true))[0] };
        i.choice = Some(Choice { build, channel, version: None });
        i.versions = None;
        if !i.run.running {
            i.run = Run { steps: steps_for(build), ..Default::default() };
        }
        drop(i);
        if build == Build::Madeira {
            let app = self.clone();
            rt::spawn(async move {
                let released = catalog::madeira_stable_released().await;
                lock(&app.inner).madeira_stable = released;
            });
        }
    }

    pub fn choose_version(&self, index: Option<usize>) {
        let mut i = lock(&self.inner);
        let picked = index.and_then(|n| i.versions.as_ref().and_then(|(_, r)| r.as_ref().ok()?.get(n).cloned()));
        if let Some(c) = i.choice.as_mut() {
            c.version = picked;
        }
    }

    pub fn load_versions(&self) {
        let (build, channel, ios) = {
            let i = lock(&self.inner);
            let c = i.choice.clone().unwrap_or(Choice { build: Build::SideInstaller, channel: Channel::Stable, version: None });
            (c.build, c.channel, if i.device.ios.is_empty() { "27.0".to_string() } else { i.device.ios.clone() })
        };
        let key = format!("{}|{}", build.key(), serde_json::to_value(channel).unwrap_or_default().as_str().unwrap_or(""));
        lock(&self.inner).versions = None;
        let app = self.clone();
        rt::spawn(async move {
            let list = catalog::versions(build, channel, &ios).await;
            lock(&app.inner).versions = Some((key, list));
        });
    }

    /// Keeps an IPA the page sent (downloads/Custom.ipa) as Custom.
    pub fn set_custom(&self, path: &std::path::Path) -> Result<Json, String> {
        let peek = crate::sign::bundle::peek(path)?;
        let names = crate::sign::bundle::names(path).unwrap_or_default();
        let sidestore_inside = names.iter().any(|n| n.contains("/Frameworks/SideStoreApp.framework/")
                                                   || n.contains("/Frameworks/SideStore.framework/"));
        let custom = Custom {
            path: path.to_string_lossy().into_owned(), name: peek.name, bundle_id: peek.id.clone(), version: peek.version,
            size: std::fs::metadata(path).map(|m| m.len()).unwrap_or(0),
            recognized: Build::recognize(&peek.id, sidestore_inside),
        };
        let reply = json!(custom);
        let mut i = lock(&self.inner);
        i.custom = Some(custom);
        i.choice = Some(Choice { build: Build::Custom, channel: Channel::Stable, version: None });
        Ok(reply)
    }

    /// Downloads an IPA from a link as Custom.
    pub async fn custom_from_link(&self, url: &str) -> Result<String, String> {
        if !url.starts_with("https://") && !url.starts_with("http://") {
            return Err("That isn't a link to an IPA. Paste the whole https:// address.".into());
        }
        let dest = catalog::downloads_dir().join("Custom.ipa");
        crate::rootshell::files::make_dirs(&catalog::downloads_dir()).map_err(|e| e.to_string())?;
        let part = dest.with_extension("part");
        let app = self.clone();
        catalog::fetch(url, &part, &move |done, total| {
            app.progress(format!("Downloading {} of {} MB", done / 1_000_000, total / 1_000_000),
                         (done * 100).checked_div(total).unwrap_or(0) as u32);
        }).await?;
        if !catalog::is_zip(&part) {
            let _ = std::fs::remove_file(&part);
            return Err("What that link gave isn't an IPA.".into());
        }
        crate::rootshell::files::replace(&part, &dest).map_err(|e| e.to_string())?;
        let custom = self.set_custom(&dest)?;
        Ok(format!("{} is ready to install.", custom["name"].as_str().unwrap_or("The IPA")))
    }

    fn set_step(&self, key: &str, state: StepState) {
        let mut i = lock(&self.inner);
        if let Some(s) = i.run.steps.iter_mut().find(|s| s.key == key) {
            s.state = state;
        }
    }

    /// Starts the Install tab's run.
    pub fn start_install(&self) -> Result<(), String> {
        if self.busy() {
            return Err("siboot is busy with something else: wait for it to finish.".into());
        }
        let (choice, custom) = {
            let i = lock(&self.inner);
            (i.choice.clone().unwrap_or(Choice { build: Build::SideInstaller, channel: Channel::Stable, version: None }),
             i.custom.clone())
        };
        if choice.build == Build::Custom && custom.is_none() {
            return Err("Pick an IPA, or paste its link, first.".into());
        }
        {
            let mut i = lock(&self.inner);
            let name = match (&custom, choice.build) {
                (Some(c), Build::Custom) => c.name.clone(),
                (_, b) => b.short().to_string(),
            };
            i.run = Run { build: choice.build.key().into(), name, running: true, steps: steps_for(choice.build),
                          ..Default::default() };
        }
        let app = self.clone();
        let handle = rt::spawn(async move {
            let _guard = app.busy.lock().await;
            let result = app.install_run(choice, custom).await;
            let mut i = lock(&app.inner);
            i.run.running = false;
            i.run.progress = None;
            match result {
                Ok(done) => {
                    logf!("install: done: {}", done.title);
                    i.run.done = Some(done);
                }
                Err((error, guide)) => {
                    logf!("install: stopped: {error}");
                    if let Some(s) = i.run.steps.iter_mut().find(|s| matches!(s.state, StepState::Active | StepState::Waiting)) {
                        s.state = StepState::Failed;
                    }
                    i.run.error = error;
                    i.run.guide = guide;
                }
            }
            i.question = None;
            i.pairing = None;
            i.answers.clear();
        });
        *lock(&self.run_handle) = Some(handle);
        Ok(())
    }

    /// The IPA of one of SideInstaller's builds: the newest (or the version
    /// picked under Advanced), downloaded unless it's kept already. When the
    /// newest can't be asked for (GitHub blocked, or no internet), the copy
    /// kept from an earlier install is installed.
    async fn get_build(&self, build: Build, choice: &Choice, ios: &str) -> Result<(std::path::PathBuf, Option<Release>), String> {
        let ios = if ios.is_empty() { "27.0" } else { ios };
        self.status(format!("Finding the newest {}", build.name()));
        let release = match choice.version.clone() {
            Some(v) => v,
            None => match catalog::latest(build, choice.channel, ios).await {
                Ok(r) => r,
                Err(e) => {
                    let kept = catalog::kept_path(build, choice.channel, None);
                    if let Some(k) = catalog::kept(&kept) {
                        logf!("install: {e}; installing the kept {} {}", build.name(), k.version);
                        return Ok((kept, None));
                    }
                    return Err(format!("{e} Where GitHub is blocked: turn LocalDevVPN off, connect the VPN that \
                                        reaches GitHub, and tap Install. siboot gets {} first, then asks for \
                                        LocalDevVPN.", build.short()));
                }
            },
        };
        let dest = catalog::kept_path(build, choice.channel, choice.version.as_ref().map(|v| v.version.as_str()));
        let app = self.clone();
        let name = build.short();
        let path = catalog::download(build, choice.channel, &release, &dest, &move |done, total| {
            app.progress(format!("Downloading {name} · {} of {} MB", done / 1_000_000, total / 1_000_000),
                         (done * 100).checked_div(total).unwrap_or(0) as u32);
        }).await?;
        Ok((path, Some(release)))
    }

    pub fn cancel_install(&self) {
        if let Some(h) = lock(&self.run_handle).take() {
            h.abort();
        }
        let mut i = lock(&self.inner);
        if i.run.running {
            i.run.running = false;
            i.run.progress = None;
            if let Some(s) = i.run.steps.iter_mut().find(|s| matches!(s.state, StepState::Active | StepState::Waiting)) {
                s.state = StepState::Failed;
            }
            i.run.error = "Install cancelled.".into();
        }
        i.question = None;
        i.pairing = None;
        i.answers.clear();
        logf!("install: cancelled");
    }

    async fn install_run(&self, choice: Choice, custom: Option<Custom>) -> Result<Done, (String, Option<Guide>)> {
        let fail = |e: String| (e, None);
        let build = choice.build;

        // 1 · Connect the VPN. Where GitHub is blocked it's reached only
        // through another VPN, and iOS runs one VPN at a time: while
        // LocalDevVPN isn't on, the IPA is got first (step 5, early), then
        // LocalDevVPN is asked for.
        self.set_step("network", StepState::Active);
        self.status("Checking Wi-Fi and LocalDevVPN");
        let mut asked = false;
        let mut early: Option<(std::path::PathBuf, Option<Release>)> = None;
        loop {
            match self.check_route().await {
                Ok(()) => break,
                Err(why) if why == session::NO_VPN && !asked => {
                    asked = true;
                    if build != Build::Custom {
                        self.set_step("download", StepState::Active);
                        let ios = lock(&self.inner).device.ios.clone();
                        match self.get_build(build, &choice, &ios).await {
                            Ok(got) => {
                                early = Some(got);
                                self.set_step("download", StepState::Done);
                            }
                            Err(e) => {
                                logf!("install: no download before LocalDevVPN: {e}");
                                self.set_step("download", StepState::Pending);
                            }
                        }
                    }
                    self.set_step("network", StepState::Waiting);
                    let go = self.guide("Connect LocalDevVPN", &[
                        "Open LocalDevVPN and tap Connect. It takes the place of any other VPN that's on.",
                        "Come back to Safari and tap Continue.",
                    ], &[], "Continue").await;
                    if !go {
                        return Err(fail("Install cancelled.".into()));
                    }
                    self.set_step("network", StepState::Active);
                }
                Err(why) => return Err((why.to_string(), Some(Guide {
                    title: "Connect LocalDevVPN".into(),
                    steps: vec!["Join Wi-Fi: on mobile data the iPhone refuses LocalDevVPN's connections.".into(),
                                "Open LocalDevVPN and tap Connect.".into(), "Tap Install again.".into()],
                    action: None,
                }))),
            }
        }
        self.set_step("network", StepState::Done);

        // 2 · Get pairing file, 3 · Open the device link.
        let mut paired_now = false;
        let session = loop {
            if flow::load_record().is_none() {
                self.set_step("pair", StepState::Waiting);
                self.pair_now().await.map_err(fail)?;
                paired_now = true;
            }
            self.set_step("pair", StepState::Done);
            self.set_step("connect", StepState::Active);
            self.status("Opening the device link");
            // An iPhone paired just now starts its pairing service then:
            // looked for again a few times.
            let mut last = None;
            for attempt in 0..if paired_now { 3 } else { 1 } {
                if attempt > 0 {
                    rt::time::sleep(Duration::from_secs(3)).await;
                }
                match self.device().await {
                    Ok(s) => {
                        last = Some(Ok(s));
                        break;
                    }
                    Err(e) => last = Some(Err(e)),
                }
            }
            match last {
                Some(Ok(s)) => break s,
                Some(Err(OpenError::NotPaired)) if !paired_now => {
                    logf!("install: the iPhone no longer takes the saved pairing; pairing again");
                    let _ = std::fs::remove_file(flow::record_path());
                    self.set_step("connect", StepState::Pending);
                }
                Some(Err(OpenError::NoVpn(why))) => return Err(fail(why)),
                Some(Err(e)) => return Err(fail(format!("Couldn't open the device link: {e}. Check LocalDevVPN, then \
                                                        tap Install again."))),
                None => unreachable!(),
            }
        };
        if lock(&self.inner).device.devmode == Some(false) {
            return Err((DEVMODE_OFF.into(), Some(Guide {
                title: "Turn on Developer Mode".into(),
                steps: vec!["Open Settings › Privacy & Security › Developer Mode and turn it on.".into(),
                            "The iPhone restarts. Once it's unlocked, tap Turn On.".into(),
                            "Open rootshell, type siboot, and install again.".into()],
                action: Some(("Show Developer Mode in Settings".into(), "devmode_show".into())),
            })));
        }
        let ios = lock(&self.inner).device.ios.clone();
        if let Some(min) = build.minimum_ios() {
            if catalog::version_numbers(&ios).first().is_some_and(|major| *major < min) {
                return Err(fail(format!("{} needs iOS {min} or later.", build.name())));
            }
        }
        self.set_step("connect", StepState::Done);

        // 4 · Sign in to Apple ID.
        self.set_step("signin", StepState::Active);
        let apple = self.apple().await.map_err(fail)?;
        let team = self.team(&apple).await.map_err(fail)?;
        self.set_step("signin", StepState::Done);

        // 5 · Download (done already when it came before LocalDevVPN).
        self.set_step("download", StepState::Active);
        let (ipa, release) = match (build, &custom, early) {
            (Build::Custom, Some(c), _) => (std::path::PathBuf::from(&c.path), None),
            (_, _, Some(got)) => got,
            _ => self.get_build(build, &choice, &ios).await.map_err(fail)?,
        };
        self.set_step("download", StepState::Done);

        // 6 · Sign the app.
        self.set_step("sign", StepState::Active);
        let record = flow::load_record();
        let (udid, device_name) = {
            let i = lock(&self.inner);
            (i.device.udid.clone(), if i.device.name.is_empty() { "iPhone".to_string() } else { i.device.name.clone() })
        };
        let ask = self.asker();
        let (app1, app2) = (self.clone(), self.clone());
        let status = move |t: String| app1.status(t);
        let progress = move |t: String, p: u32| app2.progress(t, p);
        let ctx = install::Context {
            portal: portal::Portal { gs: &apple.0, account: &apple.1 }, team: &team, udid: &udid,
            device_name: &device_name, ask: ask.as_ref(), status: &status, progress: &progress,
        };
        let mut shared = install::shared(&ctx).await.map_err(|e| sign_failure(&e))?;
        let known = custom.as_ref().and_then(|c| c.recognized).or((build != Build::Custom).then_some(build));
        if let (Build::Custom, Some(c)) = (build, &custom) {
            if let Some((new, left, next)) = install::app_id_cost(&shared, &c.bundle_id, &team) {
                self.set_step("sign", StepState::Waiting);
                let when = next.map(|e| format!(" The next one frees up on {}.", day(e))).unwrap_or_default();
                let message = format!("Signing {} registers {new} App ID. A free Apple ID gets {} in 7 days, and {left} \
                                       {} left.{when}", c.name, portal::FREE_APP_IDS, if left == 1 { "is" } else { "are" });
                if !self.confirm("Uses an App ID", &message, "Sign and install").await {
                    return Err(fail("Install cancelled.".into()));
                }
                self.set_step("sign", StepState::Active);
            }
        }
        let prepared = install::sign(&ctx, &mut shared, &ipa, known, record.as_ref()).await.map_err(|e| sign_failure(&e))?;
        self.set_step("sign", StepState::Done);

        // 7 · Install.
        self.set_step("install", StepState::Active);
        let app = self.clone();
        install::install(&session, &prepared, &move |stage, pct| {
            let what = if stage == "Uploading" { "Uploading" } else { "Installing" };
            app.progress(format!("{what} {pct}%"), pct);
        }).await.map_err(fail)?;
        self.set_step("install", StepState::Done);

        // 8 · Finish setup.
        self.set_step("finish", StepState::Active);
        self.status("Handing over the pairing");
        let mut notes = Vec::new();
        if let (Some(b), Some(record)) = (prepared.build, &record) {
            let sign_in = if matches!(b, Build::SideStore | Build::LiveContainer | Build::Madeira) {
                self.sign_in_handoff(&apple, &team, &shared.cert).await
            } else {
                None
            };
            let signed = handoff::Signed { main_executable: &prepared.executable,
                                           sidestore_executable: prepared.sidestore_executable.as_deref(),
                                           info: &prepared.info };
            match handoff::hand_over(&session, b, &prepared.bundle_id, record, &signed, sign_in.as_ref()).await {
                Ok(handed) => notes.extend(handed.notes),
                Err(e) if matches!(b, Build::SideStore | Build::LiveContainer) => {
                    return Err(fail(format!("{} is installed, but couldn't be given the pairing file ({e}). Write it \
                                             from Tools › Pairing.", prepared.name)));
                }
                Err(e) => notes.push(format!("Couldn't hand {} the pairing file ({e}).", prepared.name)),
            }
        }
        let first = install::installed().iter().all(|e| e.team != team.id);
        install::remember(Installed {
            bundle_id: prepared.bundle_id.clone(), original_id: prepared.original_id.clone(), name: prepared.name.clone(),
            version: prepared.version.clone(), build: prepared.build.map(|b| b.key().to_string()).unwrap_or_default(),
            channel: serde_json::to_value(choice.channel).ok().and_then(|v| v.as_str().map(str::to_string)).unwrap_or_default(),
            ipa: ipa.to_string_lossy().into_owned(), team: team.id.clone(), cert_serial: prepared.cert_serial.clone(),
            expires: prepared.expires, installed_at: install::now(),
        });
        {
            let mut i = lock(&self.inner);
            i.apps = None;
            i.targets = None;
            i.jit_apps = None;
        }
        self.set_step("finish", StepState::Done);
        if let Some(r) = &release {
            logf!("install: {} {} installed as {}", build.name(), r.version, prepared.bundle_id);
        }
        let lc_certificate = (prepared.build == Some(Build::LiveContainer) || prepared.original_id == "com.kdt.livecontainer")
            .then(|| crate::sign::p12::pkcs12(&shared.cert.der, &shared.cert.key, &shared.cert.machine_id, "siboot").ok())
            .flatten().map(|p12| livecontainer_certificate_url(&p12, &shared.cert.machine_id));
        Ok(Done {
            title: format!("{} is installed", prepared.name),
            notes,
            trust: first,
            open: prepared.build.and_then(Build::url_scheme).map(str::to_string),
            lc_certificate,
        })
    }

    // ------------------------------------------------------------ Tools

    /// Tools › Sideloaded apps: apps installed with a profile, each with
    /// the profile that expires last.
    pub async fn load_apps(&self) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        self.status("Reading the iPhone's apps and profiles");
        let apps = services::installed_apps(&s).await?;
        let profiles: Vec<Dictionary> = services::profiles(&s).await.unwrap_or_default().iter()
            .filter_map(|p| crate::sign::bundle::profile_plist(p).ok()).collect();
        let kept = install::installed();
        let mut list: Vec<Json> = apps.iter().filter(|a| a.get("ProfileValidated").and_then(Value::as_boolean) == Some(true))
            .filter(|a| text(a, "SignerIdentity") != "Apple iPhone OS Application Signing").map(|a| {
                let id = text(a, "CFBundleIdentifier");
                let app_id = a.get("Entitlements").and_then(Value::as_dictionary)
                    .map(|e| text(e, "application-identifier")).unwrap_or_default();
                let expires = profiles.iter().filter(|p| {
                    let pid = p.get("Entitlements").and_then(Value::as_dictionary)
                        .map(|e| text(e, "application-identifier")).unwrap_or_default();
                    !pid.is_empty() && (pid == app_id || pid.ends_with(&format!(".{id}"))
                        || pid.strip_suffix('*').is_some_and(|w| app_id.starts_with(w)))
                }).filter_map(|p| match p.get("ExpirationDate") {
                    Some(Value::Date(d)) => std::time::SystemTime::from(*d).duration_since(std::time::UNIX_EPOCH)
                        .ok().map(|d| d.as_secs()),
                    _ => None,
                }).max().unwrap_or(0);
                let record = kept.iter().find(|e| e.bundle_id == id);
                json!({
                    "bundle_id": id, "name": display_name(a),
                    "version": text(a, "CFBundleShortVersionString"), "app_id": app_id, "expires": expires,
                    "refreshable": record.is_some_and(|r| std::path::Path::new(&r.ipa).is_file()),
                    "by_siboot": record.is_some(),
                })
            }).collect();
        list.sort_by_key(|a| (a["expires"].as_u64().unwrap_or(u64::MAX), a["name"].as_str().unwrap_or("").to_string()));
        let count = list.len();
        lock(&self.inner).apps = Some(list);
        Ok(format!("{count} sideloaded app{}.", if count == 1 { "" } else { "s" }))
    }

    /// Refreshes apps siboot installed: a new profile when it's signed with
    /// the certificate siboot signs with, else signed and installed again
    /// from the IPA it was installed from.
    pub async fn refresh(&self, only: Option<String>) -> Result<String, String> {
        let list: Vec<Installed> = install::installed().into_iter()
            .filter(|e| only.as_ref().is_none_or(|b| *b == e.bundle_id)).collect();
        if list.is_empty() {
            return Err("siboot didn't install this app, so it has no IPA to sign it again from.".into());
        }
        let session = self.device_for_tool().await?;
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        let (udid, device_name) = {
            let i = lock(&self.inner);
            (i.device.udid.clone(), i.device.name.clone())
        };
        let ask = self.asker();
        let (app1, app2) = (self.clone(), self.clone());
        let status = move |t: String| app1.status(t);
        let progress = move |t: String, p: u32| app2.progress(t, p);
        let ctx = install::Context { portal: portal::Portal { gs: &apple.0, account: &apple.1 }, team: &team, udid: &udid,
                                     device_name: &device_name, ask: ask.as_ref(), status: &status, progress: &progress };
        let mut shared = install::shared(&ctx).await?;
        let on_device: Vec<String> = services::installed_apps(&session).await.unwrap_or_default().iter()
            .map(|a| text(a, "CFBundleIdentifier")).collect();
        let (mut done, mut failed) = (Vec::new(), Vec::new());
        let record = flow::load_record();
        for mut entry in list {
            if !on_device.is_empty() && !on_device.contains(&entry.bundle_id) {
                logf!("refresh: {} is gone from the iPhone; forgetting it", entry.bundle_id);
                let mut kept = install::installed();
                kept.retain(|e| e.bundle_id != entry.bundle_id);
                install::save(&kept);
                continue;
            }
            self.status(format!("Refreshing {}", entry.name));
            let quick = install::refresh_profile(&ctx, &session, &shared, &entry).await;
            let result = match quick {
                Ok(expires) => Ok(expires),
                Err(why) => {
                    logf!("refresh: {} needs signing again: {why}", entry.name);
                    let path = std::path::PathBuf::from(&entry.ipa);
                    if !path.is_file() {
                        Err(format!("{}: its IPA is gone; install it again from the Install tab", entry.name))
                    } else {
                        let build = Build::from_key(&entry.build);
                        match install::sign(&ctx, &mut shared, &path, build, record.as_ref()).await {
                            Ok(prepared) => {
                                let app = self.clone();
                                install::install(&session, &prepared, &move |stage, pct| {
                                    app.progress(format!("{stage} {pct}%"), pct);
                                }).await.map(|()| {
                                    entry.cert_serial = prepared.cert_serial.clone();
                                    prepared.expires
                                })
                            }
                            Err(e) => Err(e),
                        }
                    }
                }
            };
            match result {
                Ok(expires) => {
                    entry.expires = expires;
                    done.push(entry.name.clone());
                    install::remember(entry);
                }
                Err(e) => failed.push(format!("{}: {e}", entry.name)),
            }
        }
        lock(&self.inner).apps = None;
        if failed.is_empty() {
            Ok(format!("Refreshed {}.", if done.is_empty() { "nothing".into() } else { done.join(", ") }))
        } else {
            Err(format!("Refreshed {} of {}. {}", done.len(), done.len() + failed.len(), failed.join(" ")))
        }
    }

    pub async fn delete_app(&self, bundle_id: &str) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        self.status("Deleting the app");
        services::uninstall(&s, bundle_id).await?;
        let mut kept = install::installed();
        kept.retain(|e| e.bundle_id != bundle_id);
        install::save(&kept);
        lock(&self.inner).apps = None;
        Ok("Deleted.".into())
    }

    /// Tools › Certificates.
    pub async fn load_certs(&self) -> Result<String, String> {
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        self.status("Reading the certificates");
        let list = portal::Portal { gs: &apple.0, account: &apple.1 }.certificate_list(&team.id).await.map_err(|e| e.to_string())?;
        let n = list.len();
        lock(&self.inner).certs = Some(list);
        Ok(format!("{n} certificate{}.", if n == 1 { "" } else { "s" }))
    }

    /// Tools › Certificates › Use SideStore's certificate: SideStore's
    /// answer (the .p12 it keeps) checked against the team's certificates,
    /// then signed with from now on once the user says yes, so on a free
    /// Apple ID siboot and SideStore stop revoking each other's.
    pub async fn use_certificate(&self, p12: Vec<u8>, password: String) -> Result<String, String> {
        let key = crate::sign::p12::key(&p12, &password)?;
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        self.status("Checking the certificate");
        let portal = portal::Portal { gs: &apple.0, account: &apple.1 };
        let Some(cert) = portal.certificate_with_key(&team.id, &key).await.map_err(|e| e.to_string())? else {
            return Err("That certificate isn't one of this Apple ID's: it has been revoked, or it belongs to another \
                        Apple ID (SideStore may be signed in with a different one). Nothing was changed.".into());
        };
        if portal::signs_with(&key) {
            return Ok(format!("siboot signs with “{}” already.", cert.name));
        }
        let message = format!("siboot signs with “{}” (…{}), SideStore's certificate, from now on instead of a \
            certificate of its own. Nothing is revoked, so the apps signed with either keep working.",
            cert.name, &cert.serial[cert.serial.len().saturating_sub(6)..]);
        if !self.confirm("Sign with this certificate?", &message, "Sign with it").await {
            return Err("Nothing was changed.".into());
        }
        portal::use_key(&key)?;
        logf!("certs: signing with {} ({}) from now on", cert.name, cert.serial);
        let _ = self.load_certs().await;
        Ok(format!("siboot signs with “{}” from now on. Nothing was revoked.", cert.name))
    }

    pub async fn revoke(&self, serial: &str) -> Result<String, String> {
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        self.status("Revoking");
        portal::Portal { gs: &apple.0, account: &apple.1 }.revoke(&team.id, serial).await.map_err(|e| e.to_string())?;
        self.load_certs().await?;
        Ok("Revoked. Apps signed with it stop opening until they're signed again.".into())
    }

    /// The certificate siboot signs with, as a .p12 for another signer.
    pub async fn export_certificate(&self, password: &str) -> Result<Json, String> {
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        let cert = portal::Portal { gs: &apple.0, account: &apple.1 }.own_certificate(&team.id).await
            .map_err(|e| e.to_string())?
            .ok_or("siboot has no certificate on this Apple ID yet: install an app first, which makes it.")?;
        let p12 = crate::sign::p12::pkcs12(&cert.der, &cert.key, password, "siboot")?;
        use base64::Engine;
        Ok(json!({"name": format!("siboot {}.p12", team.id),
                  "data": base64::engine::general_purpose::STANDARD.encode(p12), "type": "application/x-pkcs12"}))
    }

    /// Tools › Pairing: the installed apps that read a pairing file.
    pub async fn load_targets(&self) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        self.status("Scanning the apps");
        let apps = services::installed_apps(&s).await?;
        let list: Vec<Json> = handoff::match_targets(&apps).into_iter()
            .map(|(t, id, shown)| json!({"target": t.name, "bundle_id": id, "name": shown})).collect();
        let n = list.len();
        lock(&self.inner).targets = Some(list);
        Ok(format!("{n} app{} can take the pairing file.", if n == 1 { "" } else { "s" }))
    }

    pub async fn write_pairing(&self, bundle_id: Option<String>) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        let record = flow::load_record().ok_or(NO_DEVICE)?;
        let apps = services::installed_apps(&s).await?;
        let targets = handoff::match_targets(&apps);
        let mut written = Vec::new();
        for (target, id, shown) in targets.iter().filter(|(_, id, _)| bundle_id.as_ref().is_none_or(|b| b == id)) {
            self.status(format!("Writing the pairing into {shown}"));
            handoff::write_into(&s, target, id, &record).await.map_err(|e| format!("{shown}: {e}"))?;
            written.push(shown.clone());
        }
        if written.is_empty() {
            return Err("No app here takes a pairing file.".into());
        }
        Ok(format!("Written into {}. An app that's open picks it up once it's closed in the app switcher and opened \
                    again.", written.join(", ")))
    }

    pub fn export_pairing(&self) -> Result<Json, String> {
        let record = flow::load_record().ok_or(NO_DEVICE)?;
        use base64::Engine;
        Ok(json!({"name": "rp_pairing_file.plist", "type": "application/x-plist",
                  "data": base64::engine::general_purpose::STANDARD.encode(record.to_remote_only_xml())}))
    }

    pub async fn pair_again(&self) -> Result<String, String> {
        self.check_route().await.map_err(str::to_string)?;
        let record = self.pair_now().await?;
        Ok(format!("Paired with {}.", record.peer.name))
    }

    /// Tools › Entitlements: the team's App IDs.
    pub async fn load_app_ids(&self) -> Result<String, String> {
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        self.status("Reading the App IDs");
        let ids = portal::Portal { gs: &apple.0, account: &apple.1 }.app_ids(&team.id).await.map_err(|e| e.to_string())?;
        let list: Vec<Json> = ids.iter().map(|a| json!({"id": a.id, "identifier": a.identifier, "name": a.name,
                                                        "expires": a.expires})).collect();
        let n = list.len();
        lock(&self.inner).app_ids = Some(list);
        Ok(format!("{n} App ID{}.", if n == 1 { "" } else { "s" }))
    }

    pub async fn add_capabilities(&self, app_id: &str, capabilities: Vec<String>) -> Result<String, String> {
        let apple = self.apple().await?;
        let team = self.team(&apple).await?;
        let p = portal::Portal { gs: &apple.0, account: &apple.1 };
        let ids = p.app_ids(&team.id).await.map_err(|e| e.to_string())?;
        let app = ids.iter().find(|a| a.id == app_id).ok_or("That App ID is gone.")?;
        let (mut ok, mut refused) = (Vec::new(), Vec::new());
        for cap in &capabilities {
            self.status(format!("Asking Apple for {cap}"));
            match p.add_capability(&team.id, app, cap).await {
                Ok(()) => ok.push(cap.clone()),
                Err(e) => refused.push(e.to_string()),
            }
        }
        let mut msg = if ok.is_empty() { String::new() } else {
            format!("{} on for {}. The app gets it once it's signed and installed again (Tools › Sideloaded apps › \
                     Refresh, or install it again).", ok.join(", "), app.identifier)
        };
        if !refused.is_empty() {
            msg.push(' ');
            msg.push_str(&refused.join(" "));
        }
        if ok.is_empty() { Err(msg.trim().to_string()) } else { Ok(msg) }
    }

    /// Tools › JIT: the apps that can be debugged (get-task-allow).
    pub async fn load_jit_apps(&self) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        self.status("Reading the apps");
        let apps = services::installed_apps(&s).await?;
        let mut list: Vec<Json> = apps.iter().filter(|a| a.get("Entitlements").and_then(Value::as_dictionary)
            .and_then(|e| e.get("get-task-allow")).and_then(Value::as_boolean) == Some(true))
            .map(|a| json!({"bundle_id": text(a, "CFBundleIdentifier"),
                            "name": display_name(a)})).collect();
        list.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
        let n = list.len();
        lock(&self.inner).jit_apps = Some(list);
        Ok(format!("{n} app{} can get JIT.", if n == 1 { "" } else { "s" }))
    }

    pub async fn enable_jit(&self, bundle_id: &str, name: &str) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        if !jit::ddi_installed(&s).await.unwrap_or(false) && !state::path("ddi").join("BuildManifest.plist").is_file() {
            let size = jit::ddi_download_size().await.unwrap_or(0);
            let mb = if size > 0 { format!(" ({} MB)", size / 1_000_000) } else { String::new() };
            if !self.confirm("Developer Disk Image", &format!("JIT needs Apple's Developer Disk Image on this iPhone. siboot \
                downloads it once{mb} from doronz88/DeveloperDiskImage, as StikDebug does, and Apple personalizes it for \
                this iPhone."), "Download it").await {
                return Err("JIT cancelled.".into());
            }
        }
        let app = self.clone();
        let progress = move |t: String| app.status(t);
        let s = if jit::ensure_ddi(&s, &progress).await? {
            // debugserver appears with the image: RSD is asked again.
            *self.session.lock().await = None;
            self.device_for_tool().await?
        } else {
            s
        };
        jit::enable(&s, bundle_id, name, &progress).await
    }

    /// Tools › Sources.
    pub fn refresh_catalog(&self) {
        if std::mem::replace(&mut lock(&self.inner).refreshing, true) {
            return;
        }
        let app = self.clone();
        rt::spawn(async move {
            let (catalog, list) = sources::refresh().await;
            let mut i = lock(&app.inner);
            i.catalog = catalog;
            i.sources = list;
            i.refreshing = false;
        });
    }

    pub fn add_source(&self, url: &str) -> Result<(), String> {
        let url = url.trim().trim_end_matches('/');
        if !url.starts_with("https://") && !url.starts_with("http://") {
            return Err("That isn't a source link. Paste the whole https:// address of the source.".into());
        }
        let mut list = sources::sources();
        if list.iter().any(|s| s.url == url) {
            return Err("That source is in the list already.".into());
        }
        list.push(sources::Source { url: url.into(), name: catalog::host_of(url), error: String::new() });
        sources::save_sources(&list);
        lock(&self.inner).sources = sources::sources();
        self.refresh_catalog();
        Ok(())
    }

    pub fn remove_source(&self, url: &str) {
        let mut list = sources::sources();
        list.retain(|s| s.url != url);
        sources::save_sources(&list);
        lock(&self.inner).sources = sources::sources();
        self.refresh_catalog();
    }

    /// Downloads a source's version, then sets it up as Custom for the
    /// Install tab, as SideInstaller installs a source's app.
    pub async fn source_download(&self, key: &str, index: usize) -> Result<String, String> {
        let (app, v) = {
            let i = lock(&self.inner);
            let app = i.catalog.iter().find(|a| a.key == key).cloned().ok_or("That app is no longer listed.")?;
            let v = app.versions.get(index).cloned().ok_or("That version is no longer listed.")?;
            (app, v)
        };
        let dest = catalog::downloads_dir().join("Custom.ipa");
        crate::rootshell::files::make_dirs(&catalog::downloads_dir()).map_err(|e| e.to_string())?;
        let part = dest.with_extension("part");
        let me = self.clone();
        let (_, sha) = catalog::fetch(&v.url, &part, &move |done, total| {
            me.progress(format!("Downloading {} of {} MB", done / 1_000_000, total / 1_000_000),
                        (done * 100).checked_div(total).unwrap_or(0) as u32);
        }).await?;
        if !v.sha256.is_empty() && v.sha256.to_lowercase() != sha {
            let _ = std::fs::remove_file(&part);
            return Err(format!("The download isn't the file {} lists (SHA-256), so it isn't installed.", v.source));
        }
        if !catalog::is_zip(&part) {
            let _ = std::fs::remove_file(&part);
            return Err("What the source gave isn't an IPA.".into());
        }
        crate::rootshell::files::replace(&part, &dest).map_err(|e| e.to_string())?;
        self.set_custom(&dest)?;
        Ok(format!("{} {} is ready: tap Install on the Install tab.", app.name, v.version))
    }

    // ------------------------------------------------------------ Settings

    pub async fn sign_out(&self) {
        *self.apple.lock().await = None;
        for f in ["account.plist", "team", "anisette-server"] {
            let _ = std::fs::remove_file(state::path(f));
        }
        let mut i = lock(&self.inner);
        i.account = AccountInfo::default();
        i.certs = None;
        i.app_ids = None;
    }

    pub fn forget_team(&self) {
        let _ = std::fs::remove_file(state::path("team"));
        let mut i = lock(&self.inner);
        i.account.team.clear();
        i.account.team_name.clear();
        i.account.free = None;
    }

    pub async fn forget_pairing(&self) {
        *self.session.lock().await = None;
        let _ = std::fs::remove_file(flow::record_path());
        let _ = std::fs::remove_file(state::path("device-port"));
        let mut i = lock(&self.inner);
        i.device = DeviceInfo::default();
        i.targets = None;
        i.apps = None;
        i.jit_apps = None;
    }

    pub async fn developer_mode(&self, turn_on: bool) -> Result<String, String> {
        let s = self.device_for_tool().await?;
        if services::developer_mode(&s).await.ok().flatten() == Some(true) {
            return Ok("Developer Mode is on already.".into());
        }
        let request = if turn_on { services::DeveloperMode::TurnOn } else { services::DeveloperMode::Show };
        match services::developer_mode_request(&s, request).await {
            Ok(()) if turn_on => Ok("This iPhone restarts now, and siboot stops with it. Once it's unlocked, tap Turn \
                                     On.".into()),
            Ok(()) => Ok("Developer Mode now shows under Settings › Privacy & Security, near the bottom. Turn it on \
                          there; the iPhone restarts.".into()),
            Err(e) if turn_on => Err(format!("iOS turns Developer Mode on from here only while the iPhone has no \
                                              passcode ({e}). Show it in Settings instead.")),
            Err(e) => Err(e),
        }
    }
}

fn steps_for(build: Build) -> Vec<StepView> {
    let name = build.short();
    STEPS.iter().map(|k| StepView {
        key: k,
        title: match *k {
            "network" => "Connect the VPN".into(),
            "pair" => "Get pairing file".into(),
            "connect" => "Open the device link".into(),
            "signin" => "Sign in to Apple ID".into(),
            "download" if build == Build::Custom => "Use your imported IPA".into(),
            "download" => format!("Download {name}"),
            "sign" => "Sign the app".into(),
            "install" if build == Build::Custom => "Install it".into(),
            "install" => format!("Install {name}"),
            _ => "Finish setup".into(),
        },
        state: StepState::Pending,
    }).collect()
}

/// A signing failure, with SideInstaller's guide for it when there's one.
fn sign_failure(e: &str) -> (String, Option<Guide>) {
    let m = e.to_lowercase();
    let guide = if m.contains("app id") && (m.contains("all 10") || m.contains("no app id left")) {
        Some(Guide { title: "Out of App IDs".into(), action: None, steps: vec![
            "A free Apple ID can register 10 App IDs in 7 days; each app siboot installs uses one.".into(),
            "Wait for one to expire, or sign in with another Apple ID (Settings › Account).".into()] })
    } else if m.contains("1102") {
        Some(Guide { title: "Apple won't sign for this Apple ID".into(), action: None, steps: vec![
            "Apple's developer services need the Apple ID's owner to be old enough for them.".into(),
            "Sign in with another Apple ID.".into()] })
    } else if m.contains("2160") {
        Some(Guide { title: "Verify the Apple ID's email".into(), action: None, steps: vec![
            "Apple signs nothing until the Apple ID's email address is verified.".into(),
            "Verify it at account.apple.com, then install again.".into()] })
    } else if m.contains("register this iphone") || m.contains("8220") {
        Some(Guide { title: "Apple wouldn't register this iPhone".into(), action: None, steps: vec![
            "A team can register 100 devices a year; a free one registers devices as it signs.".into(),
            "Try again in a while, or sign in with another Apple ID.".into()] })
    } else {
        None
    };
    (e.to_string(), guide)
}

fn day(unix: u64) -> String {
    let (y, m, d) = crate::der::civil_from_days((unix / 86400) as i64);
    format!("{y}-{m:02}-{d:02}")
}

/// The team saved for the signed-in Apple ID: id, name, free.
fn saved_team() -> Option<(String, String, Option<bool>)> {
    let t = std::fs::read_to_string(state::path("team")).ok()?;
    let mut lines = t.lines().map(str::trim);
    let id = lines.next().filter(|l| !l.is_empty())?.to_string();
    let name = lines.next().unwrap_or("").to_string();
    let free = match lines.next() {
        Some("free") => Some(true),
        Some("paid") => Some(false),
        _ => None,
    };
    Some((id, name, free))
}

/// Updates the sources offer for apps siboot installed.
fn sources_updates(catalog: &[sources::App], installed: &[Installed]) -> Vec<Json> {
    installed.iter().filter_map(|e| {
        let app = catalog.iter().find(|a| a.bundle_id == e.original_id)?;
        let newest = app.versions.iter().find(|v| v.channel.is_empty())?;
        let newer = catalog::version_numbers(&newest.version) > catalog::version_numbers(&e.version)
            && !catalog::version_numbers(&newest.version).is_empty();
        newer.then(|| json!({"bundle_id": e.bundle_id, "key": app.key, "name": app.name, "version": newest.version}))
    }).collect()
}

/// LiveContainer's certificate import (its `livecontainer://certificate`
/// link, SideStore's export callback): the .p12 and its password, which it
/// keeps for its JIT-less mode.
pub fn livecontainer_certificate_url(p12: &[u8], password: &str) -> String {
    use base64::Engine;
    let cert = base64::engine::general_purpose::STANDARD.encode(p12);
    format!("livecontainer://certificate?cert={}&password={}", percent_encode(&cert), percent_encode(password))
}

pub fn percent_encode(text: &str) -> String {
    text.bytes().map(|b| match b {
        b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' => (b as char).to_string(),
        _ => format!("%{b:02X}"),
    }).collect()
}

/// This run's id: the page reloads when it changes (a new siboot).
pub fn boot_id() -> &'static str {
    static ID: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    ID.get_or_init(|| hex::encode(rand::random::<[u8; 6]>()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn steps_name_the_build() {
        let steps = steps_for(Build::SideStore);
        assert_eq!(steps.len(), 8);
        assert_eq!(steps[4].title, "Download SideStore");
        assert_eq!(steps[6].title, "Install SideStore");
        assert_eq!(steps_for(Build::Custom)[4].title, "Use your imported IPA");
        assert_eq!(steps_for(Build::LiveContainer)[4].title, "Download SS + LiveContainer");
    }

    #[test]
    fn guides_for_apples_refusals() {
        assert_eq!(sign_failure("Your Apple ID has used all 10 App IDs").1.map(|g| g.title).as_deref(), Some("Out of App IDs"));
        assert!(sign_failure("Apple refused: developer error 2160").1.is_some());
        assert!(sign_failure("something else").1.is_none());
        assert_eq!(livecontainer_certificate_url(&[0xFB, 0xFF], "a b"), "livecontainer://certificate?cert=%2B%2F8%3D&password=a%20b");
    }
}
