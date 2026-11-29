use std::path::PathBuf;
use std::process::Command;
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};

pub mod daemon;

#[derive(Clone, Serialize)]
struct BackendFailure {
    message: String,
    log_dir: String,
}

fn report_failure(app: &AppHandle, message: String, log_dir: Option<PathBuf>) {
    let _ = app.emit(
        "backend-error",
        BackendFailure {
            message,
            log_dir: log_dir
                .map(|path| path.to_string_lossy().to_string())
                .unwrap_or_default(),
        },
    );
}

fn create_main_window(app: &tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    let base = match std::env::var("ZLY_DRAMA_WEBVIEW_DIR") {
        Ok(value) if !value.trim().is_empty() => PathBuf::from(value),
        _ => app.path().app_local_data_dir()?,
    };
    let mut config = app
        .config()
        .app
        .windows
        .first()
        .cloned()
        .ok_or("缺少主窗口配置")?;
    if cfg!(debug_assertions) && app.config().build.dev_url.is_some() {
        config.title.push_str("（开发版）");
    }
    let profile = daemon::WebviewProfile::acquire(&base).map_err(std::io::Error::other)?;
    let data_directory = profile.path.clone();
    app.manage(profile);
    tauri::WebviewWindowBuilder::from_config(app.handle(), &config)?
        .data_directory(data_directory)
        .build()?;
    Ok(())
}

fn launch_backend(app: AppHandle) {
    let data_dir = match std::env::var("ZLY_DRAMA_DATA_DIR") {
        Ok(value) if !value.trim().is_empty() => PathBuf::from(value),
        _ => match app.path().app_local_data_dir() {
            Ok(path) => path,
            Err(error) => {
                report_failure(&app, format!("无法定位本机数据目录：{error}"), None);
                return;
            }
        },
    };
    let log_directory = daemon::log_dir(&data_dir);

    let mut roots = Vec::new();
    if let Ok(root) = app.path().resource_dir() {
        roots.push(root);
    }
    roots.push(PathBuf::from(env!("CARGO_MANIFEST_DIR")));
    let resources = match daemon::resolve_resources(&roots) {
        Ok(resources) => resources,
        Err(message) => {
            report_failure(&app, message, Some(log_directory));
            return;
        }
    };

    let outcome = match daemon::ensure_daemon(&data_dir, &resources, daemon::DEFAULT_IDLE_TIMEOUT_SECS) {
        Ok(outcome) => outcome,
        Err(message) => {
            report_failure(&app, message, Some(log_directory));
            return;
        }
    };
    let port = outcome.info.port;

    let url = format!("http://127.0.0.1:{port}/");
    for _ in 0..80 {
        if let Some(window) = app.get_webview_window("main") {
            if let Ok(parsed) = tauri::Url::parse(&url) {
                let _ = window.navigate(parsed);
            }
            std::thread::spawn(move || loop {
                std::thread::sleep(Duration::from_secs(60));
                daemon::heartbeat(port);
            });
            return;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    report_failure(&app, "无法创建桌面窗口。".into(), Some(log_directory));
}

#[tauri::command]
async fn pick_media_files() -> Option<Vec<String>> {
    let files = rfd::AsyncFileDialog::new()
        .set_title("选择视频、图片或音频")
        .add_filter("视频", &["mp4", "mov", "webm", "mkv"])
        .add_filter("图片", &["png", "jpg", "jpeg", "webp"])
        .add_filter("音频", &["mp3", "wav", "m4a", "ogg", "flac"])
        .pick_files()
        .await?;
    Some(
        files
            .into_iter()
            .map(|file| file.path().to_string_lossy().to_string())
            .collect(),
    )
}

#[tauri::command]
async fn pick_media_folder() -> Option<String> {
    rfd::AsyncFileDialog::new()
        .set_title("选择素材文件夹")
        .pick_folder()
        .await
        .map(|folder| folder.path().to_string_lossy().to_string())
}

#[tauri::command]
async fn pick_directory(title: Option<String>) -> Option<String> {
    let mut dialog = rfd::AsyncFileDialog::new();
    if let Some(title) = title {
        dialog = dialog.set_title(title);
    }
    dialog
        .pick_folder()
        .await
        .map(|folder| folder.path().to_string_lossy().to_string())
}

#[tauri::command]
fn reveal_path(path: String) -> Result<(), String> {
    let target = PathBuf::from(&path);
    if !target.exists() {
        return Err(format!("路径不存在：{path}"));
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        Command::new("explorer.exe")
            .raw_arg(format!("/select,\"{}\"", target.display()))
            .spawn()
            .map_err(|error| format!("无法打开文件夹：{error}"))?;
        Ok(())
    }
    #[cfg(target_os = "macos")]
    {
        // Finder reveal, equivalent to Explorer's /select.
        Command::new("open")
            .arg("-R")
            .arg(&target)
            .spawn()
            .map_err(|error| format!("无法打开文件夹：{error}"))?;
        Ok(())
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        let folder = target.parent().map(PathBuf::from).unwrap_or(target);
        open::that(folder).map_err(|error| format!("无法打开文件夹：{error}"))
    }
}

#[tauri::command]
fn open_path(path: String) -> Result<(), String> {
    let target = PathBuf::from(&path);
    if !target.exists() {
        return Err(format!("路径不存在：{path}"));
    }
    open::that(target).map_err(|error| format!("无法打开文件：{error}"))
}

pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            pick_media_files,
            pick_media_folder,
            pick_directory,
            reveal_path,
            open_path
        ])
        .setup(|app| {
            if let Err(error) = create_main_window(app) {
                let message = format!("无法创建应用窗口：{error}");
                rfd::MessageDialog::new()
                    .set_title("ZLY 漫剧管理")
                    .set_description(&message)
                    .set_level(rfd::MessageLevel::Error)
                    .show();
                return Err(error);
            }
            // Development loads Vite directly. Its source backend is supervised by dev.mjs;
            // starting the packaged daemon here would navigate back to stale bundled assets.
            if !(cfg!(debug_assertions) && app.config().build.dev_url.is_some()) {
                let handle = app.handle().clone();
                std::thread::spawn(move || launch_backend(handle));
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("failed to build ZLY Smart Edit desktop app");
}
