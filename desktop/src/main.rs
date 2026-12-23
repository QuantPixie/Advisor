#![cfg_attr(
    all(not(debug_assertions), target_os = "windows"),
    windows_subsystem = "windows"
)]

use quantpixie_advisor::{backend, runtime};

use backend::Backend;
use runtime::{Component, ManifestSet, Result};
use serde::{Deserialize, Serialize};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering::SeqCst},
        Mutex,
    },
    time::Duration,
};
use tauri::{
    menu::{MenuBuilder, SubmenuBuilder},
    tray::TrayIconBuilder,
    webview::{NewWindowResponse, PageLoadEvent},
    AppHandle, Emitter, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
};
use tauri_plugin_dialog::{
    DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult,
};

const TITLE: &str = "QuantPixie Advisor";
const COMPONENTS: &str = include_str!(concat!(env!("OUT_DIR"), "/components.json"));
fn manifests() -> Result<ManifestSet> {
    runtime::parse_manifest(COMPONENTS, env!("CARGO_PKG_VERSION"))
}
fn words(en: &'static str, zh: &'static str) -> &'static str {
    if sys_locale::get_locale().is_some_and(|l| l.starts_with("zh")) {
        zh
    } else {
        en
    }
}
fn error(e: impl std::fmt::Display) -> String {
    e.to_string()
}

#[derive(Default, Clone, Serialize, Deserialize)]
#[serde(default)]
struct Saved {
    mode: String,
    url: String,
    port: u16,
}
#[derive(Default, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct Status {
    #[serde(flatten)]
    saved: Saved,
    opening: bool,
    auto: bool,
    busy: bool,
    allow_archive: bool,
    cancellable: bool,
    stage: String,
    progress: Option<u8>,
    error: String,
    log: String,
    tool_note: String,
}
struct Desktop {
    profile: PathBuf,
    state: Mutex<Status>,
    window: Mutex<String>,
    backend: Mutex<Option<Backend>>,
    cancel: AtomicBool,
    quitting: AtomicBool,
    confirming: AtomicBool,
    sequence: AtomicU64,
}
impl Desktop {
    fn load(profile: PathBuf) -> Self {
        let saved: Saved = fs::read(profile.join("connection.json"))
            .ok()
            .and_then(|bytes| serde_json::from_slice(&bytes).ok())
            .unwrap_or_default();
        let state = Status {
            auto: matches!(saved.mode.as_str(), "local" | "remote"),
            opening: true,
            allow_archive: manifests().is_ok(),
            saved,
            ..Default::default()
        };
        Self {
            profile,
            state: Mutex::new(state),
            window: Mutex::default(),
            backend: Mutex::default(),
            cancel: false.into(),
            quitting: false.into(),
            confirming: false.into(),
            sequence: 0.into(),
        }
    }
    fn save(&self, value: &Saved) -> Result<()> {
        let file = tempfile::NamedTempFile::new_in(&self.profile).map_err(error)?;
        serde_json::to_writer(file.as_file(), value).map_err(error)?;
        file.persist(self.profile.join("connection.json"))
            .map_err(error)?;
        Ok(())
    }
    fn update(&self, app: &AppHandle, change: impl FnOnce(&mut Status)) {
        let state = {
            let mut state = self.state.lock().unwrap();
            change(&mut state);
            state.clone()
        };
        if let Some(setup) = app.get_webview_window("setup") {
            let _ = setup.emit_to("setup", "connection", state);
        }
    }
    fn active(&self, app: &AppHandle) -> Option<WebviewWindow> {
        let id = self.window.lock().unwrap().clone();
        if id.is_empty() {
            None
        } else {
            app.get_webview_window(&id)
        }
    }
}

fn server(input: &str) -> Result<Url> {
    let message = words(
        "Enter the server’s HTTPS origin. Only loopback addresses may use HTTP.",
        "请输入服务器的 HTTPS 地址。只有本机回环地址可使用 HTTP。",
    );
    let url = Url::parse(input.trim()).map_err(|_| message)?;
    let local = matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "[::1]"));
    if input.len() > 2048
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || !(url.scheme() == "https" || (local && url.scheme() == "http"))
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
        || matches!(url.host_str(), Some("tauri.localhost" | "ipc.localhost"))
    {
        return Err(message.into());
    }
    Ok(url)
}
fn bundled(url: &Url) -> bool {
    matches!(
        (url.scheme(), url.host_str()),
        ("tauri", Some("localhost")) | ("http" | "https", Some("tauri.localhost"))
    ) && matches!(url.path(), "/" | "/index.html")
}
fn check_setup(window: &WebviewWindow) -> Result<()> {
    if window.label() == "setup" && bundled(&window.url().map_err(error)?) {
        Ok(())
    } else {
        Err("Only the built-in connection window can do that.".into())
    }
}
#[tauri::command]
fn preferences(window: WebviewWindow, app: AppHandle) -> Result<Status> {
    check_setup(&window)?;
    let desktop = app.state::<Desktop>();
    let mut state = desktop.state.lock().unwrap();
    let value = state.clone();
    state.auto = false;
    Ok(value)
}
#[tauri::command]
fn cancel(window: WebviewWindow, app: AppHandle) -> Result<()> {
    check_setup(&window)?;
    app.state::<Desktop>().cancel.store(true, SeqCst);
    Ok(())
}
fn confirm_stop(app: &AppHandle) -> bool {
    app.dialog().message(words(
        "Stop local Advisor? Price and news checks will stop. Pending preauthorizations cannot trigger. Orders already placed remain active at the broker.",
        "要停止本机 Advisor 吗？退出后不再检查价位和消息，尚未触发的预授权订单也不会发出。已经挂在券商的订单仍然有效。"))
        .title(TITLE).kind(MessageDialogKind::Warning).buttons(MessageDialogButtons::OkCancel).blocking_show()
}

fn obtain(
    app: &AppHandle,
    set: &ManifestSet,
    kind: Component,
    mut offline: bool,
    auto: bool,
) -> Result<Option<PathBuf>> {
    let desktop = app.state::<Desktop>();
    let cache = desktop.profile.join("advisor-runtime");
    let manifest = set.get(kind);
    if !offline {
        if let Some(path) = runtime::installed(&cache, manifest)? {
            return Ok(Some(path));
        }
    }
    if auto {
        return Err(words(
            "Choose Continue to download this version’s local runtime or select its archive.",
            "请点继续下载这个版本的本机运行组件，或选择同一版本的组件压缩包。",
        )
        .into());
    }
    let size = manifest.bytes as f64 / 1048576.;
    if !offline {
        let name = match kind {
            Component::Runtime => "Advisor",
            Component::Opencodex => "OpenCodex",
            Component::Codex => "Codex CLI",
        };
        let download = words("Download", "下载");
        let file = words("Use archive…", "选用压缩包…");
        let reply = app
            .dialog()
            .message(format!(
                "{} {name} ({size:.1} MiB)?",
                words("Install", "安装")
            ))
            .title(TITLE)
            .buttons(MessageDialogButtons::YesNoCancelCustom(
                download.into(),
                file.into(),
                words("Cancel", "取消").into(),
            ))
            .blocking_show_with_result();
        match reply {
            MessageDialogResult::Yes => (),
            MessageDialogResult::No => offline = true,
            MessageDialogResult::Custom(s) if s == download => (),
            MessageDialogResult::Custom(s) if s == file => offline = true,
            _ => return Ok(None),
        }
    }
    let archive = if offline {
        let Some(path) = app
            .dialog()
            .file()
            .add_filter("tar.gz", &["gz"])
            .blocking_pick_file()
        else {
            return Ok(None);
        };
        Some(path.into_path().map_err(error)?)
    } else {
        None
    };
    desktop.update(app, |s| {
        s.cancellable = true;
        s.stage = if offline { "reading" } else { "downloading" }.into()
    });
    let root = runtime::install(
        &cache,
        manifest,
        archive.as_deref(),
        &desktop.cancel,
        |p| {
            desktop.update(app, |s| {
                s.stage = p.stage.into();
                s.progress = p.percentage;
            });
        },
        offline,
    )?;
    desktop.update(app, |s| {
        s.cancellable = false;
        s.stage.clear();
    });
    Ok(Some(root))
}

fn build_dashboard(app: &AppHandle, origin: Url, local: bool) -> Result<WebviewWindow> {
    let desktop = app.state::<Desktop>();
    let id = format!("dashboard-{}", desktop.sequence.fetch_add(1, SeqCst));
    let expected = origin.origin();
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    let allowed = expected.clone();
    let loaded = expected.clone();
    let label = if local {
        words("This computer", "本机").into()
    } else {
        expected.ascii_serialization()
    };
    let profile = if local { "local" } else { "remote" };
    let win = WebviewWindowBuilder::new(app, id, WebviewUrl::External(origin))
        .title(format!("{TITLE} — {label}"))
        .inner_size(1360., 900.)
        .min_inner_size(380., 570.)
        .visible(false)
        .disable_drag_drop_handler()
        .data_directory(desktop.profile.join("webview").join(profile))
        .profile_identifier(if local {
            *b"qp-advisor-local"
        } else {
            *b"qp-advisor-cloud"
        })
        .on_navigation(move |url| url.origin() == allowed)
        .on_new_window(|url, _| {
            if matches!(url.scheme(), "https" | "http")
                && url.username().is_empty()
                && url.password().is_none()
            {
                let _ = opener::open_browser(url.as_str());
            }
            NewWindowResponse::Deny
        })
        .on_page_load(move |_, load| {
            if load.event() == PageLoadEvent::Finished {
                let _ = tx.try_send(load.url().origin() == loaded);
            }
        })
        .build()
        .map_err(error)?;
    if rx.recv_timeout(Duration::from_secs(30)) != Ok(true)
        || !win.url().is_ok_and(|u| u.origin() == expected)
    {
        let _ = win.destroy();
        return Err(words(
            "The dashboard did not load at this address.",
            "无法在此地址打开仪表盘。",
        )
        .into());
    }
    Ok(win)
}
fn show(window: WebviewWindow) {
    let _ = window.unminimize();
    let _ = window.show();
    let _ = window.set_focus();
}
fn open_setup(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("setup") {
        show(win)
    }
}
fn reopen(app: &AppHandle) {
    if let Some(win) = app.try_state::<Desktop>().and_then(|s| s.active(app)) {
        show(win)
    } else {
        open_setup(app)
    }
}

fn start(app: &AppHandle, mode: &str, url: &str) -> Result<()> {
    let desktop = app.state::<Desktop>();
    let mut saved = desktop.state.lock().unwrap().saved.clone();
    let auto = mode == "resume";
    let mode = if auto {
        saved.mode.clone()
    } else {
        mode.into()
    };
    let online = mode == "remote";
    let cache = desktop.profile.join("advisor-runtime");
    let mut child = None;
    let origin = match mode.as_str() {
        "opencodex" | "codex" => {
            let kind = if mode == "opencodex" {
                Component::Opencodex
            } else {
                Component::Codex
            };
            if obtain(app, &manifests()?, kind, false, false)?.is_some() {
                desktop.update(app, |s| {
                    s.tool_note = words(
                        "Installed. Available on the next local start.",
                        "已安装，下次启动本机 Advisor 时可用。",
                    )
                    .into()
                });
            }
            return Ok(());
        }
        "remote" => {
            let target = server(if auto { &saved.url } else { url })?;
            if desktop.backend.lock().unwrap().is_some() && !confirm_stop(app) {
                return Ok(());
            }
            saved.url = target.origin().ascii_serialization();
            target
        }
        "local" | "archive" => {
            if desktop.backend.lock().unwrap().is_some() {
                if mode == "archive" {
                    return Err(words(
                        "Quit local Advisor before reinstalling.",
                        "请先退出本机 Advisor 再重新安装。",
                    )
                    .into());
                }
                reopen(app);
                if let Some(setup) = app.get_webview_window("setup") {
                    let _ = setup.hide();
                }
                return Ok(());
            }
            let set = manifests()?;
            let Some(root) = obtain(app, &set, Component::Runtime, mode == "archive", auto)? else {
                return Ok(());
            };
            let tools = runtime::cached_tools(&cache, &set);
            let mut backend = Backend::launch(
                &root,
                &desktop.profile.join("advisor-data"),
                saved.port,
                &tools,
            )?;
            let address = backend
                .ready()
                .inspect_err(|_| desktop.update(app, |s| s.log = backend.tail()))?;
            let target = server(&address)?;
            if target.host_str() != Some("127.0.0.1") {
                return Err("Invalid local runtime address".into());
            }
            saved.port = target.port_or_known_default().unwrap_or_default();
            child = Some(backend);
            target
        }
        _ => return Err("Invalid connection mode".into()),
    };
    saved.mode = if online { "remote" } else { "local" }.into();
    let new = build_dashboard(app, origin, !online)?;
    // Keep ownership of the local service until its exit is confirmed. A failed
    // switch leaves the original connection visible and available for a retry.
    if let Some(old) = desktop.backend.lock().unwrap().as_mut() {
        if let Err(reason) = old.stop() {
            let _ = new.destroy();
            return Err(format!(
                "{} {reason}",
                words(
                    "Could not stop local Advisor.",
                    "无法确认本机 Advisor 已停止。"
                )
            ));
        }
    }
    if let Err(reason) = desktop.save(&saved) {
        let _ = new.destroy();
        return Err(reason);
    }
    let old = desktop.active(app);
    *desktop.window.lock().unwrap() = new.label().into();
    if let Some(old) = old {
        let _ = old.destroy();
    }
    *desktop.backend.lock().unwrap() = child;
    desktop.update(app, |s| {
        s.saved = saved;
        s.opening = true;
    });
    if let Some(setup) = app.get_webview_window("setup") {
        let _ = setup.hide();
    }
    show(new);
    Ok(())
}
#[tauri::command]
async fn connect(window: WebviewWindow, app: AppHandle, mode: String, url: String) -> Result<()> {
    check_setup(&window)?;
    tauri::async_runtime::spawn_blocking(move || {
        let desktop = app.state::<Desktop>();
        {
            let mut state = desktop.state.lock().unwrap();
            if state.busy || desktop.confirming.load(SeqCst) {
                return;
            }
            desktop.cancel.store(false, SeqCst);
            state.busy = true;
            state.opening = false;
            state.error.clear();
            state.log.clear();
            state.tool_note.clear();
        }
        desktop.update(&app, |_| {});
        let result = start(&app, &mode, &url);
        desktop.update(&app, |s| {
            s.busy = false;
            s.cancellable = false;
            s.stage.clear();
            if let Err(reason) = result {
                s.error = if desktop.cancel.load(SeqCst) {
                    words("Installation canceled.", "已取消安装。").into()
                } else {
                    reason
                };
            }
        });
    })
    .await
    .map_err(error)
}

fn quit(app: &AppHandle) {
    let desktop = app.state::<Desktop>();
    if desktop.state.lock().unwrap().busy || desktop.confirming.swap(true, SeqCst) {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let desktop = app.state::<Desktop>();
        let local = desktop.backend.lock().unwrap().is_some();
        if local && !confirm_stop(&app) {
            desktop.confirming.store(false, SeqCst);
            return;
        }
        desktop.quitting.store(true, SeqCst);
        if let Some(win) = desktop.active(&app) {
            let _ = win.destroy();
        }
        let backend = desktop.backend.lock().unwrap().take();
        if let Some(mut backend) = backend {
            if let Err(reason) = backend.stop() {
                *desktop.backend.lock().unwrap() = Some(backend);
                desktop.quitting.store(false, SeqCst);
                desktop.confirming.store(false, SeqCst);
                desktop.update(&app, |s| {
                    s.error = format!(
                        "{} {reason}",
                        words(
                            "Local Advisor may still be running. Retry Quit Advisor.",
                            "无法确认本机服务已经停止。请再次选择退出 Advisor。"
                        )
                    )
                });
                open_setup(&app);
                return;
            }
        }
        app.exit(0);
    });
}

fn watch_process(app: AppHandle) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(1));
        let desktop = app.state::<Desktop>();
        if desktop.quitting.load(SeqCst) {
            continue;
        }
        if desktop.state.lock().unwrap().busy {
            continue;
        }
        let ended = {
            let mut slot = desktop.backend.lock().unwrap();
            slot.as_mut()
                .and_then(Backend::poll)
                .and_then(|_| slot.take())
        };
        if let Some(backend) = ended {
            if let Some(win) = desktop.active(&app) {
                let _ = win.destroy();
            }
            desktop.update(&app, |s| {
                s.error = words(
                    "Local Advisor stopped. You can start it again.",
                    "本机 Advisor 已停止，可以重新启动。",
                )
                .into();
                s.log = backend.tail();
            });
            open_setup(&app);
        }
    });
}

fn setup(app: &mut tauri::App) -> std::result::Result<(), Box<dyn std::error::Error>> {
    let profile = backend::legacy_profile().unwrap_or(app.path().app_config_dir()?);
    runtime::private_directory(&profile)?;
    app.manage(Desktop::load(profile));
    let open = words("Show dashboard", "显示仪表盘");
    let change = words("Change connection…", "更改连接…");
    let exit = words("Quit Advisor", "退出 Advisor");
    let actions = SubmenuBuilder::new(app, TITLE)
        .text("show", open)
        .text("connection", change)
        .separator()
        .text("exit", exit)
        .build()?;
    let edit = SubmenuBuilder::new(app, words("Edit", "编辑"))
        .undo()
        .redo()
        .separator()
        .cut()
        .copy()
        .paste()
        .select_all()
        .build()?;
    app.set_menu(MenuBuilder::new(app).items(&[&actions, &edit]).build()?)?;
    let menu = MenuBuilder::new(app)
        .text("show", open)
        .text("connection", change)
        .separator()
        .text("exit", exit)
        .build()?;
    if let Some(icon) = app.default_window_icon() {
        let _ = TrayIconBuilder::new()
            .menu(&menu)
            .icon(icon.clone())
            .tooltip(TITLE)
            .build(app);
    }
    app.on_menu_event(|app, event| match event.id().as_ref() {
        "show" => reopen(app),
        "connection" => open_setup(app),
        "exit" => quit(app),
        _ => (),
    });
    WebviewWindowBuilder::new(app, "setup", WebviewUrl::App("index.html".into()))
        .title(TITLE)
        .inner_size(600., 640.)
        .min_inner_size(420., 435.)
        .on_navigation(bundled)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .build()?;
    watch_process(app.handle().clone());
    Ok(())
}

fn main() {
    let mut args = std::env::args_os().skip(1);
    if args.next().as_deref() == Some(std::ffi::OsStr::new("--smoke")) {
        let result = manifests().and_then(|set| {
            let path = args.next().ok_or("Expected archive directory")?;
            backend::smoke(&set, Path::new(&path))
        });
        if let Err(reason) = result {
            eprintln!("{reason}");
            std::process::exit(1)
        }
        return;
    }
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| reopen(app)))
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![preferences, connect, cancel])
        .setup(setup)
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let app = window.app_handle();
                let desktop = app.state::<Desktop>();
                if desktop.quitting.load(SeqCst) {
                    return;
                }
                api.prevent_close();
                if window.label() == "setup" {
                    if desktop.state.lock().unwrap().busy {
                        return;
                    }
                    if desktop.active(app).is_some() {
                        let _ = window.hide();
                    } else {
                        quit(app)
                    }
                } else {
                    // Keep background monitoring alive even without a desktop tray.
                    let _ = window.minimize();
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("Failed to start QuantPixie Advisor");
    app.run(|app, event| match event {
        tauri::RunEvent::ExitRequested { api, .. }
            if !app.state::<Desktop>().quitting.load(SeqCst) =>
        {
            api.prevent_exit();
            quit(app)
        }
        #[cfg(target_os = "macos")]
        tauri::RunEvent::Reopen { .. } => reopen(app),
        _ => (),
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn remote_has_one_origin_and_no_native_authority() {
        for input in [
            "https://example.com",
            "http://localhost:8080",
            "http://[::1]:80",
            "http://127.0.0.1:9800",
        ] {
            assert!(!bundled(&server(input).unwrap()));
        }
        for input in [
            "http://example.com",
            "https://user:pw@example.com",
            "https://example.com/other",
            "https://example.com?token=x",
            "file:///tmp",
            "tauri://localhost",
            "https://tauri.localhost",
            "https://ipc.localhost",
        ] {
            assert!(server(input).is_err(), "{input}");
        }
    }
    #[test]
    fn remote_preferences_leave_components_and_existing_data_alone() {
        let dir = tempfile::tempdir().unwrap();
        let profile = dir.path().to_path_buf();
        let desktop = Desktop::load(profile.clone());
        desktop
            .save(&Saved {
                mode: "remote".into(),
                url: "https://example.com".into(),
                port: 1234,
            })
            .unwrap();
        let loaded = Desktop::load(profile.clone());
        let s = loaded.state.lock().unwrap();
        assert!(s.auto);
        assert_eq!(s.saved.port, 1234);
        assert!(!profile.join("advisor-data").exists());
        assert!(!profile.join("advisor-runtime").exists());
    }
}
