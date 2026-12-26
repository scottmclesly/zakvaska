//! The zakvaska desktop app.
//!
//! zakvaska is a small web server (the Python in `app/`) and this is the thin
//! native shell around it: it starts the server, shows its pages in a window,
//! and stays in the system tray when the window is closed so that feeding and
//! bake alerts still arrive, as native notifications.
//!
//! What lives here and nowhere else:
//!   * where the notebook is kept: the user's own app-data folder;
//!   * the tray icon and its menu;
//!   * asking for the window's page again when it has gone blank;
//!   * turning alerts the server has fired into native notifications.
//!
//! Deciding *when* an alert fires is still entirely the server's job. This
//! only asks it, twice a minute, what is showing.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::collections::HashSet;
use std::fs::{self, OpenOptions};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::webview::{DownloadEvent, PageLoadEvent};
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt as _};
use tauri_plugin_notification::NotificationExt as _;
use tauri_plugin_opener::OpenerExt as _;

/// The port the app has always used, kept so bookmarks keep working. If
/// something else already has it, any free port will do.
const PREFERRED_PORT: u16 = 8420;
/// How long a first start may take. An unsigned app's first launch is slow
/// on macOS while the system checks every file in it.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(90);
const ALERT_POLL: Duration = Duration::from_secs(20);
/// How many times the window is pointed at the notebook before giving up,
/// and how long each try is given to arrive.
const LANDING_TRIES: usize = 3;
const LANDING_WAIT: Duration = Duration::from_secs(3);
/// A page is *committed* well before it is *finished*: the server has
/// answered and the old document is already gone. On a server on this same
/// machine the rest is milliseconds. Longer than this and the page is not
/// coming, and what is on screen is the nothing that replaced the last one.
const ADRIFT_WAIT: Duration = Duration::from_secs(10);
/// How often that is looked for.
const WATCH_TICK: Duration = Duration::from_secs(2);
/// How many times the page itself is asked for again before the front of
/// the notebook is tried instead: a page that will not load twice running
/// is not the page to keep asking for.
const RESCUE_TRIES: u32 = 2;
/// Passed by the "start at login" entry, so logging in does not throw a
/// window at you: the app just appears in the tray.
const HIDDEN_FLAG: &str = "--hidden";

/// Added to the browser's name so the pages can tell they are inside the
/// desktop app. `app.js` looks for it and leaves notifications to the shell
/// rather than offering the browser's own as well.
const AGENT_MARK: &str = "ZakvaskaDesktop";

struct Server {
    child: Mutex<Option<Child>>,
    base: String,
    data_dir: PathBuf,
    /// Set once `/health` has answered. Until then the window belongs on
    /// the bootstrap page and must not be sent to an address that would
    /// only give it a connection error.
    ready: AtomicBool,
    /// Set when a page finishes loading, cleared when one starts.
    ///
    /// A load that starts and never finishes is the white window, and the
    /// webview goes on reporting the address it was going to, so the
    /// address by itself says everything is fine when nothing is there.
    /// `adrift_since` is when that unfinished load began.
    landed: AtomicBool,
    adrift_since: Mutex<Option<Instant>>,
    /// The last page that did finish, to go back to when one does not.
    last_good: Mutex<Option<Url>>,
}

fn main() {
    let app = tauri::Builder::default()
        // A second launch brings the first one's window forward instead of
        // starting a second server on the same notebook.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_window(app);
        }))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            Some(vec![HIDDEN_FLAG]),
        ))
        .setup(|app| {
            let handle = app.handle().clone();
            let server = start_server(&handle)?;
            let base = server.base.clone();
            let log = server.data_dir.join("logs").join("server.log");
            app.manage(server);

            build_window(&handle, &base)?;
            build_tray(&handle)?;
            #[cfg(target_os = "macos")]
            build_app_menu(&handle)?;

            thread::spawn(move || {
                if !wait_until_healthy(&base) {
                    say_it_failed(&handle, &log);
                    return;
                }
                note(&handle, &format!("server ready at {base}"));
                if let Some(server) = handle.try_state::<Server>() {
                    server.ready.store(true, Ordering::Release);
                }
                if open_notebook(&handle, &base) {
                    watch_window(&handle, &base);
                    watch_alerts(&handle, &base);
                } else {
                    note(&handle, "the window would not go to the notebook");
                    say_it_failed(&handle, &log);
                }
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing the window is not quitting: the server keeps running
            // and alerts keep coming. Quit is in the tray menu.
            if let WindowEvent::CloseRequested { api, .. } = event {
                note(window.app_handle(), "window closed; still running in the tray");
                let _ = window.hide();
                api.prevent_close();
            }
        })
        .build(tauri::generate_context!())
        .expect("zakvaska could not start");

    app.run(|handle, event| match event {
        RunEvent::Exit => stop_server(handle),
        // macOS: clicking the Dock icon while the window is hidden.
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_window(handle),
        _ => {}
    });
}

// --- The server ------------------------------------------------------------

fn server_binary(app: &AppHandle) -> Result<PathBuf, Box<dyn std::error::Error>> {
    // For `tauri dev`, where nothing has been bundled yet.
    if let Ok(path) = std::env::var("ZAKVASKA_SERVER_BIN") {
        return Ok(PathBuf::from(path));
    }
    let name = if cfg!(windows) { "zakvaska-server.exe" } else { "zakvaska-server" };
    Ok(app.path().resource_dir()?.join("server").join(name))
}

fn pick_port() -> u16 {
    let preferred = SocketAddr::from(([127, 0, 0, 1], PREFERRED_PORT));
    // Ask whether anything answers there before trying to bind it. Binding
    // alone is not proof: where another program listens on every address
    // (a zakvaska started by hand with ZAKVASKA_HOST=0.0.0.0, say), a bind
    // to 127.0.0.1 can still succeed, and the two would share the port.
    let answered = TcpStream::connect_timeout(&preferred, Duration::from_millis(300)).is_ok();
    if !answered && TcpListener::bind(preferred).is_ok() {
        return PREFERRED_PORT;
    }
    TcpListener::bind(("127.0.0.1", 0))
        .and_then(|listener| listener.local_addr())
        .map(|addr| addr.port())
        .unwrap_or(PREFERRED_PORT)
}

/// Open the server's log for appending, starting a fresh one once it is big.
fn open_log(dir: &Path) -> std::io::Result<fs::File> {
    fs::create_dir_all(dir)?;
    let path = dir.join("server.log");
    if fs::metadata(&path).map(|m| m.len() > 2_000_000).unwrap_or(false) {
        let _ = fs::rename(&path, dir.join("server.log.1"));
    }
    OpenOptions::new().create(true).append(true).open(path)
}

fn start_server(app: &AppHandle) -> Result<Server, Box<dyn std::error::Error>> {
    let data_dir = app.path().app_data_dir()?;
    fs::create_dir_all(&data_dir)?;
    let log = open_log(&data_dir.join("logs"))?;
    let port = pick_port();

    let mut command = Command::new(server_binary(app)?);
    command
        .arg("--exit-with-parent")
        .env("ZAKVASKA_DATA_DIR", &data_dir)
        .env("ZAKVASKA_HOST", "127.0.0.1")
        .env("ZAKVASKA_PORT", port.to_string())
        // Held open and never written to: when this app goes away the pipe
        // closes and the server stops itself. See desktop/server.py.
        .stdin(Stdio::piped())
        .stdout(log.try_clone()?)
        .stderr(log);
    // Feeds are planned on the wall clock, so the server needs to know which
    // wall. Ask the system, unless the user has said otherwise.
    if std::env::var_os("ZAKVASKA_TZ").is_none() {
        if let Ok(zone) = iana_time_zone::get_timezone() {
            command.env("ZAKVASKA_TZ", zone);
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt as _;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let child = command.spawn()?;
    Ok(Server {
        child: Mutex::new(Some(child)),
        base: format!("http://127.0.0.1:{port}"),
        data_dir,
        ready: AtomicBool::new(false),
        landed: AtomicBool::new(false),
        adrift_since: Mutex::new(None),
        last_good: Mutex::new(None),
    })
}

fn wait_until_healthy(base: &str) -> bool {
    let started = Instant::now();
    while started.elapsed() < STARTUP_TIMEOUT {
        if ureq::get(&format!("{base}/health"))
            .timeout(Duration::from_secs(3))
            .call()
            .is_ok()
        {
            return true;
        }
        thread::sleep(Duration::from_millis(400));
    }
    false
}

fn stop_server(app: &AppHandle) {
    let Some(server) = app.try_state::<Server>() else { return };
    let Some(mut child) = server.child.lock().ok().and_then(|mut slot| slot.take()) else {
        return;
    };
    // Closing its stdin asks it to finish what it is doing and leave.
    drop(child.stdin.take());
    let asked = Instant::now();
    while asked.elapsed() < Duration::from_secs(4) {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        thread::sleep(Duration::from_millis(100));
    }
    let _ = child.kill();
    let _ = child.wait();
}

// --- The window --------------------------------------------------------------

fn build_window(app: &AppHandle, base: &str) -> tauri::Result<()> {
    let opener = app.clone();
    let home = Url::parse(base).expect("the server address is a URL");
    let start_hidden = std::env::args().any(|arg| arg == HIDDEN_FLAG);
    let saving: Arc<Mutex<Option<PathBuf>>> = Arc::new(Mutex::new(None));

    WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
        .title("zakvaska")
        .inner_size(1180.0, 820.0)
        .min_inner_size(380.0, 560.0)
        .visible(!start_hidden)
        .user_agent(&format!(
            "Mozilla/5.0 ({}) AppleWebKit/605.1.15 (KHTML, like Gecko) {AGENT_MARK}/{}",
            if cfg!(windows) { "Windows NT 10.0; Win64; x64" } else { "Macintosh; Intel Mac OS X 10_15_7" },
            app.package_info().version,
        ))
        // Whether a page arrived, which is the one thing the window cannot
        // be asked. `Started` here is WebKit's *commit*: the answer is in
        // and the document that was on screen has already been replaced, so
        // a `Started` with no `Finished` after it is a window showing
        // nothing. `watch_window` is what acts on that.
        .on_page_load(move |webview, payload| {
            let app = webview.app_handle();
            let Some(server) = app.try_state::<Server>() else { return };
            match payload.event() {
                PageLoadEvent::Started => {
                    server.landed.store(false, Ordering::Release);
                    if let Ok(mut since) = server.adrift_since.lock() {
                        *since = Some(Instant::now());
                    }
                }
                PageLoadEvent::Finished => {
                    server.landed.store(true, Ordering::Release);
                    if let Ok(mut since) = server.adrift_since.lock() {
                        *since = None;
                    }
                    if let Ok(mut good) = server.last_good.lock() {
                        *good = Some(payload.url().clone());
                    }
                }
            }
        })
        // An embedded web view saves nothing unless told where. The export
        // (Settings, Backup) and a photo's original go to the Downloads
        // folder under a name that is not already taken, and the folder
        // opens on the file when it has arrived.
        .on_download(move |webview, event| {
            match event {
                DownloadEvent::Requested { destination, .. } => {
                    let name = destination
                        .file_name()
                        .map(|name| name.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "zakvaska-download".into());
                    if let Ok(folder) = webview.path().download_dir() {
                        *destination = free_name(&folder, &name);
                    }
                    if let Ok(mut slot) = saving.lock() {
                        *slot = Some(destination.clone());
                    }
                }
                DownloadEvent::Finished { path, success, .. } => {
                    // Some systems do not say where it went, so remember.
                    let remembered = saving.lock().ok().and_then(|mut slot| slot.take());
                    if let Some(file) = path.or(remembered) {
                        let app = webview.app_handle();
                        if success {
                            note(app, &format!("saved {}", file.display()));
                            let _ = app.opener().reveal_item_in_dir(&file);
                        } else {
                            note(app, &format!("could not save {}", file.display()));
                        }
                    }
                }
                _ => {}
            }
            true
        })
        // The window is for the notebook. A link that leads anywhere else
        // (the GitHub page, a release to download) opens in the real browser.
        .on_navigation(move |url| {
            let ours = url.scheme() == "tauri"
                || url.scheme() == "about"
                || url.host_str() == Some("tauri.localhost")
                || (url.host_str() == home.host_str() && url.port() == home.port());
            if !ours {
                let _ = opener.opener().open_url(url.as_str(), None::<&str>);
            }
            ours
        })
        .build()?;
    Ok(())
}

/// `name` in `folder`, or "name (2)", "name (3)"… if that is taken: a second
/// export on the same minute must not write over the first.
fn free_name(folder: &Path, name: &str) -> PathBuf {
    let first = folder.join(name);
    if !first.exists() {
        return first;
    }
    let (stem, ext) = match name.rsplit_once('.') {
        Some((stem, ext)) => (stem, format!(".{ext}")),
        None => (name, String::new()),
    };
    (2..)
        .map(|n| folder.join(format!("{stem} ({n}){ext}")))
        .find(|candidate| !candidate.exists())
        .unwrap_or(first)
}

fn show_window(app: &AppHandle) {
    show_window_at(app, None);
}

/// Bring the window up, and nothing else.
///
/// Kept apart from `show_window_at` for the sake of the one caller that has
/// already pointed the page somewhere: a reload. Sending the window up is
/// safe at any time; deciding what it should be showing is not.
fn raise_window(app: &AppHandle) {
    let Some(window) = app.get_webview_window("main") else { return };
    let _ = window.show();
    let _ = window.unminimize();
    let _ = window.set_focus();
}

/// Bring the window up, optionally sending it to a page on the way.
///
/// Closing the window only hides it, so the webview that comes back is the
/// same one that went away, still showing whatever it was showing. If that
/// is not the notebook — an empty document left behind by a navigation that
/// never landed, say — then opening the window again is the moment to put
/// it right, because otherwise nothing ever does and the app stays blank
/// until it is quit from the tray.
///
/// `going_to` is a page the caller is itself about to ask for. It takes the
/// place of that repair rather than racing it: two navigations at once are
/// what leaves a webview with no page in the first place.
fn show_window_at(app: &AppHandle, going_to: Option<&str>) {
    if let Some(server) = app.try_state::<Server>() {
        if server.ready.load(Ordering::Acquire) {
            let base = server.base.clone();
            match going_to {
                Some(path) => {
                    go_to(app, &base, path);
                }
                None if needs_rescue(app, &base) => {
                    note(app, "the window had lost the notebook; sending it back");
                    rescue(app, &base);
                }
                None => {}
            }
        }
    }
    raise_window(app);
}

/// Point the window at a page of the notebook.
///
/// A navigation request to the webview, not `location.replace` evaluated
/// inside whatever document happens to be loaded. The two are not the same
/// thing: the window is built before the server is known to be up, so this
/// used to run against a bootstrap page that was itself still arriving, and
/// a script navigating away from a document mid-load can leave the webview
/// on no document at all — a white window, for as long as the app lives.
fn go_to(app: &AppHandle, base: &str, path: &str) -> bool {
    let Some(window) = app.get_webview_window("main") else { return false };
    let Ok(url) = Url::parse(&format!("{base}{path}")) else { return false };
    window.navigate(url).is_ok()
}

/// Point the window at a URL of the notebook it worked out for itself.
fn go_to_url(app: &AppHandle, url: &Url) -> bool {
    let Some(window) = app.get_webview_window("main") else { return false };
    window.navigate(url.clone()).is_ok()
}

/// Whether a URL belongs to this notebook's server.
fn is_notebook(url: &Url, home: &Url) -> bool {
    url.host_str() == home.host_str() && url.port() == home.port()
}

/// Whether the window is showing a page of the notebook that actually
/// arrived.
///
/// Both halves matter. The address alone is what the window answers even
/// when the page it names never loaded, and a page that loaded could be the
/// bootstrap page rather than the notebook.
fn on_the_notebook(app: &AppHandle, base: &str) -> bool {
    let Some(server) = app.try_state::<Server>() else { return false };
    if !server.landed.load(Ordering::Acquire) {
        return false;
    }
    let Some(window) = app.get_webview_window("main") else { return false };
    let Ok(home) = Url::parse(base) else { return false };
    window.url().map(|url| is_notebook(&url, &home)).unwrap_or(false)
}

/// How long a page has been part way through loading, if one is.
fn adrift_for(app: &AppHandle) -> Option<Duration> {
    let server = app.try_state::<Server>()?;
    let since = server.adrift_since.lock().ok()?;
    since.map(|at| at.elapsed())
}

/// Whether a page committed long enough ago that it is plainly not coming.
fn stranded(app: &AppHandle) -> bool {
    adrift_for(app).is_some_and(|waited| waited >= ADRIFT_WAIT)
}

/// Whether the last load finished at all, whatever it was showing.
fn landed(app: &AppHandle) -> bool {
    app.try_state::<Server>()
        .is_some_and(|server| server.landed.load(Ordering::Acquire))
}

/// Whether the window wants putting right: it is showing an empty document
/// a load left behind, or something that is not the notebook and is not on
/// its way there. A load still in flight is neither — leave it to finish.
fn needs_rescue(app: &AppHandle, base: &str) -> bool {
    if stranded(app) {
        return true;
    }
    if adrift_for(app).is_some() {
        return false;
    }
    !on_the_notebook(app, base)
}

/// Where a window that has lost its page should be sent back to: the page
/// it was going to, failing that the last one it managed to show, failing
/// that the front of the notebook. Going back to the page itself is what
/// keeps a rescue from also being a trip to the dashboard.
fn way_back(app: &AppHandle, base: &str) -> Option<Url> {
    let home = Url::parse(base).ok()?;
    if let Some(window) = app.get_webview_window("main") {
        if let Some(url) = window.url().ok().filter(|url| is_notebook(url, &home)) {
            return Some(url);
        }
    }
    let kept = app
        .try_state::<Server>()
        .and_then(|server| server.last_good.lock().ok().and_then(|good| good.clone()))
        .filter(|url| is_notebook(url, &home));
    Some(kept.unwrap_or(home))
}

/// Ask for the lost page again.
fn rescue(app: &AppHandle, base: &str) -> bool {
    match way_back(app, base) {
        Some(url) => go_to_url(app, &url),
        None => false,
    }
}

/// Ask for the window's page again, because the baker said so.
///
/// The same `way_back` the watchdog uses, so Reload and the automatic repair
/// cannot disagree about where the window belongs: the page it was going to,
/// failing that the last one that arrived, failing that the front of the
/// notebook. What this adds is not having to wait for the watchdog — ten
/// seconds is a long time in front of a white window.
///
/// The page is asked for afresh by its address rather than told to reload
/// itself: a page that is not running cannot be told anything, and reloading
/// one that arrived from a form would offer to send the form twice. And it
/// raises the window without the repair `show_window` would do, since the
/// page has just been seen to — two navigations at once are what leaves a
/// webview with no page at all.
fn reload_window(app: &AppHandle) {
    if let Some(server) = app.try_state::<Server>() {
        // Before the server answers, the window is on the bootstrap page and
        // there is nothing to ask the notebook for yet.
        if server.ready.load(Ordering::Acquire) {
            let base = server.base.clone();
            if let Some(url) = way_back(app, &base) {
                note(app, &format!("reloading {}", url.path()));
                go_to_url(app, &url);
            }
        }
    }
    raise_window(app);
}

/// Send the window to the notebook and wait until it is actually there.
///
/// Asking is not arriving. Nothing downstream would notice an empty window,
/// so the landing is checked here and the ask repeated, rather than assumed.
fn open_notebook(app: &AppHandle, base: &str) -> bool {
    for _ in 0..LANDING_TRIES {
        go_to(app, base, "/");
        let asked = Instant::now();
        while asked.elapsed() < LANDING_WAIT {
            if on_the_notebook(app, base) {
                return true;
            }
            thread::sleep(Duration::from_millis(100));
        }
    }
    false
}

/// Runs for the life of the app, watching for the window losing its page.
///
/// A load that commits and never finishes leaves the webview holding
/// nothing — the white window — and nothing on the page is left to notice,
/// because there is no page. Opening the window again used to be the only
/// moment this was looked at, which is no use at all while the window is
/// already open and in front of you. So it is looked at from out here,
/// every few seconds, for as long as the app runs.
fn watch_window(app: &AppHandle, base: &str) {
    let app = app.clone();
    let base = base.to_string();
    thread::spawn(move || {
        let mut tries: u32 = 0;
        let mut last_try = Instant::now() - ADRIFT_WAIT;
        loop {
            thread::sleep(WATCH_TICK);
            // A page that finished is the end of it, however many tries it
            // took. Only a load that is still missing counts against the
            // next one.
            if landed(&app) {
                tries = 0;
                continue;
            }
            if !stranded(&app) || last_try.elapsed() < ADRIFT_WAIT {
                continue;
            }
            last_try = Instant::now();
            tries += 1;
            // Asking for the same page a third time is asking for the same
            // answer. Fall back to the front of the notebook, which is the
            // one page that is always there.
            let target = if tries > RESCUE_TRIES {
                Url::parse(&base).ok()
            } else {
                way_back(&app, &base)
            };
            let Some(url) = target else { continue };
            // Said twice, then left alone: a window that cannot be got back
            // would otherwise write this line every ten seconds all night.
            if tries <= RESCUE_TRIES {
                note(&app, &format!("a page never arrived; asking again for {url}"));
            } else if tries == RESCUE_TRIES + 1 {
                note(&app, "the window will not keep a page; still trying, quietly");
            }
            go_to_url(&app, &url);
        }
    });
}

/// Explain, in the window, that the notebook did not open and where to read
/// why.
///
/// The bootstrap page carries the wording, but the webview may no longer be
/// on it — that is one of the failures this exists for — so the message is
/// written in place when the page that knew it has gone. Built as nodes
/// with `textContent`, because a path is not markup.
fn say_it_failed(app: &AppHandle, log: &Path) {
    let Some(window) = app.get_webview_window("main") else { return };
    let path = serde_json::to_string(&log.to_string_lossy()).unwrap_or_default();
    let _ = window.eval(&format!(
        r#"(function (path) {{
  if (typeof window.zakvaskaFailed === "function") return window.zakvaskaFailed(path);
  document.title = "zakvaska";
  var main = document.createElement("main");
  main.style.cssText = "font:16px/1.5 system-ui,sans-serif;padding:2rem;text-align:center";
  var head = document.createElement("h1");
  head.textContent = "zakvaska";
  var said = document.createElement("p");
  said.textContent = "The notebook did not open.";
  var how = document.createElement("p");
  how.textContent = "Quit zakvaska from its tray icon and start it again. If it keeps happening, the reason is written in this file:";
  var where = document.createElement("code");
  where.textContent = path;
  main.append(head, said, how, where);
  document.body.replaceChildren(main);
}})({path})"#
    ));
    let _ = window.show();
}

// --- The tray ----------------------------------------------------------------

/// The menu bar the system gives the app, with Reload (Cmd+R) added to View.
///
/// macOS only: anywhere else, setting a menu puts a menu bar inside the
/// window itself, and the tray's Reload is the same thing.
#[cfg(target_os = "macos")]
fn build_app_menu(app: &AppHandle) -> tauri::Result<()> {
    let menu = Menu::default(app)?;
    let reload = MenuItem::with_id(app, "reload", "Reload", true, Some("CmdOrCtrl+R"))?;
    for item in menu.items()? {
        if let Some(view) = item.as_submenu() {
            if view.text()? == "View" {
                view.insert(&reload, 0)?;
            }
        }
    }
    app.set_menu(menu)?;
    app.on_menu_event(|app, event| {
        if event.id.as_ref() == "reload" {
            reload_window(app);
        }
    });
    Ok(())
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let autostart = app.autolaunch().is_enabled().unwrap_or(false);

    let open = MenuItem::with_id(app, "open", "Open zakvaska", true, None::<&str>)?;
    let reload = MenuItem::with_id(app, "tray-reload", "Reload the window", true, None::<&str>)?;
    let updates = MenuItem::with_id(app, "updates", "Check for updates…", true, None::<&str>)?;
    let folder = MenuItem::with_id(app, "folder", "Show notebook folder", true, None::<&str>)?;
    let login = CheckMenuItem::with_id(app, "login", "Start at login", true, autostart, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit zakvaska", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &open,
            &reload,
            &updates,
            &folder,
            &PredefinedMenuItem::separator(app)?,
            &login,
            &PredefinedMenuItem::separator(app)?,
            &quit,
        ],
    )?;

    let mut tray = TrayIconBuilder::with_id("zakvaska")
        .tooltip("zakvaska")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(move |app, event| match event.id.as_ref() {
            "open" => show_window(app),
            "tray-reload" => reload_window(app),
            "updates" => show_window_at(app, Some("/settings?check-updates=1#updates")),
            "folder" => {
                if let Some(server) = app.try_state::<Server>() {
                    let _ = app
                        .opener()
                        .open_path(server.data_dir.to_string_lossy(), None::<&str>);
                }
            }
            "login" => {
                let launcher = app.autolaunch();
                let on = launcher.is_enabled().unwrap_or(false);
                let _ = if on { launcher.disable() } else { launcher.enable() };
                let _ = login.set_checked(launcher.is_enabled().unwrap_or(!on));
            }
            "quit" => app.exit(0),
            _ => {}
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

/// One line in logs/app.log beside the notebook: what the shell did, for
/// the day someone asks why a notification never came.
fn note(app: &AppHandle, line: &str) {
    use std::io::Write as _;
    let Some(server) = app.try_state::<Server>() else { return };
    let path = server.data_dir.join("logs").join("app.log");
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let secs = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(file, "{secs} {line}");
    }
}

// --- Alerts ------------------------------------------------------------------

/// What the server is showing right now, as (id, title, body).
fn showing_alerts(base: &str) -> Option<Vec<(i64, String, String)>> {
    let body: serde_json::Value = ureq::get(&format!("{base}/api/alerts"))
        .timeout(Duration::from_secs(5))
        .call()
        .ok()?
        .into_json()
        .ok()?;
    let alerts = body.get("alerts")?.as_array()?;
    Some(
        alerts
            .iter()
            .filter_map(|alert| {
                let id = alert.get("id")?.as_i64()?;
                let subject = alert.get("subject")?.as_str()?.to_string();
                let when = alert.get("overdue_by").and_then(|v| v.as_str()).unwrap_or("");
                let kind = alert.get("kind").and_then(|v| v.as_str());
                let feed = kind == Some("feed_due");
                if kind == Some("timer_due") {
                    return Some((id, format!("Time's up: {subject}"), "The timer is done.".to_string()));
                }
                // The same words the page uses for its own notifications.
                Some(if feed {
                    (id, format!("Feed {subject}"), format!("{subject} is {when}."))
                } else {
                    (id, subject.clone(), format!("Due {when}."))
                })
            })
            .collect(),
    )
}

/// Runs for the life of the app. An alert is announced when it appears in
/// what the server is showing and was not there on the last look, so one
/// that was snoozed and has come back is announced again, and one that is
/// simply still there is not.
fn watch_alerts(app: &AppHandle, base: &str) {
    let mut last: HashSet<i64> = HashSet::new();
    loop {
        if let Some(alerts) = showing_alerts(base) {
            for (id, title, body) in &alerts {
                if !last.contains(id) {
                    let shown = app.notification().builder().title(title).body(body).show();
                    note(app, &match shown {
                        Ok(()) => format!("notified: {title}"),
                        Err(err) => format!("could not notify ({err}): {title}"),
                    });
                }
            }
            last = alerts.into_iter().map(|(id, _, _)| id).collect();
        }
        thread::sleep(ALERT_POLL);
    }
}
