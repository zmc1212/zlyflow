//! Shared local engine discovery and lifecycle.
//!
//! One backend process serves every desktop window and CLI invocation for a
//! data directory. Callers that lose the startup race wait for the winner.

use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use fs2::FileExt;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const DEFAULT_IDLE_TIMEOUT_SECS: u64 = 600;
const START_TIMEOUT: Duration = Duration::from_secs(75);
const STOP_TIMEOUT: Duration = Duration::from_secs(15);

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct DaemonInfo {
    pub port: u16,
    pub pid: u32,
    pub version: String,
    pub data_dir: String,
    pub started_at: u64,
}

#[derive(Clone, Debug)]
pub struct Resources {
    pub backend: PathBuf,
    pub ffmpeg_dir: PathBuf,
}

#[derive(Debug)]
pub struct StartOutcome {
    pub info: DaemonInfo,
    pub started: bool,
}

#[derive(Debug)]
pub struct HttpResponse {
    pub status: u16,
    pub body: Vec<u8>,
}

pub struct WebviewProfile {
    pub path: PathBuf,
    _lock: File,
}

impl WebviewProfile {
    pub fn acquire(base: &Path) -> Result<Self, String> {
        fs::create_dir_all(base).map_err(|error| format!("无法创建窗口配置目录：{error}"))?;
        for slot in 1..=16 {
            let lock_path = base.join(format!("slot-{slot}.lock"));
            let lock = OpenOptions::new()
                .create(true)
                .read(true)
                .write(true)
                .open(&lock_path)
                .map_err(|error| format!("无法打开窗口配置锁：{error}"))?;
            if lock.try_lock_exclusive().is_ok() {
                return Ok(Self {
                    path: base.join(format!("profile-{slot}")),
                    _lock: lock,
                });
            }
        }
        Err("同时打开的窗口过多（最多 16 个），请关闭一个窗口后重试。".into())
    }
}

impl HttpResponse {
    pub fn json(&self) -> Result<Value, String> {
        serde_json::from_slice(&self.body).map_err(|error| format!("本机服务返回了无法解析的数据：{error}"))
    }

    pub fn error_message(&self) -> String {
        match self.json() {
            Ok(value) => value
                .get("detail")
                .and_then(Value::as_str)
                .map(str::to_string)
                .unwrap_or_else(|| format!("本机服务返回 HTTP {}", self.status)),
            Err(_) => format!("本机服务返回 HTTP {}", self.status),
        }
    }
}

pub fn data_dir() -> PathBuf {
    if let Ok(value) = env::var("ZLY_DRAMA_DATA_DIR") {
        if !value.trim().is_empty() {
            return PathBuf::from(value);
        }
    }
    let base = env::var("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|_| env::temp_dir());
    base.join("com.zly.dramamanager")
}

pub fn info_path(data_dir: &Path) -> PathBuf {
    data_dir.join("daemon.json")
}

pub fn log_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("logs")
}

pub fn read_info(data_dir: &Path) -> Option<DaemonInfo> {
    let raw = fs::read(info_path(data_dir)).ok()?;
    let info: DaemonInfo = serde_json::from_slice(&raw).ok()?;
    if info.port == 0 || info.pid == 0 {
        return None;
    }
    Some(info)
}

fn write_info(data_dir: &Path, info: &DaemonInfo) -> Result<(), String> {
    let target = info_path(data_dir);
    let temporary = data_dir.join("daemon.json.tmp");
    let payload = serde_json::to_vec_pretty(info).map_err(|error| format!("无法写入服务信息：{error}"))?;
    fs::write(&temporary, payload).map_err(|error| format!("无法写入服务信息：{error}"))?;
    let _ = fs::remove_file(&target);
    fs::rename(&temporary, &target).map_err(|error| format!("无法写入服务信息：{error}"))
}

pub fn free_port() -> Result<u16, String> {
    std::net::TcpListener::bind(("127.0.0.1", 0))
        .and_then(|listener| listener.local_addr())
        .map(|address| address.port())
        .map_err(|error| format!("无法分配本机端口：{error}"))
}

pub fn resolve_resources(candidates: &[PathBuf]) -> Result<Resources, String> {
    let backend_name = if cfg!(windows) {
        "zly-drama-backend.exe"
    } else {
        "zly-drama-backend"
    };
    let ffmpeg_name = if cfg!(windows) { "ffmpeg.exe" } else { "ffmpeg" };
    for root in candidates {
        for backend in [
            root.join("resources").join("backend").join(backend_name),
            root.join("backend").join(backend_name),
        ] {
            for ffmpeg_dir in [
                root.join("resources").join("ffmpeg"),
                root.join("ffmpeg"),
            ] {
                if backend.is_file() && ffmpeg_dir.join(ffmpeg_name).is_file() {
                    return Ok(Resources {
                        backend,
                        ffmpeg_dir,
                    });
                }
            }
        }
    }
    Err("缺少本机剪辑运行资源（backend / ffmpeg），请重新安装 ZLY 智能剪辑".into())
}

pub fn ensure_daemon(
    data_dir: &Path,
    resources: &Resources,
    idle_timeout: u64,
) -> Result<StartOutcome, String> {
    fs::create_dir_all(data_dir).map_err(|error| format!("无法创建数据目录：{error}"))?;
    fs::create_dir_all(log_dir(data_dir)).map_err(|error| format!("无法创建日志目录：{error}"))?;
    let lock_path = data_dir.join("daemon.lock");
    let lock = OpenOptions::new()
        .create(true)
        .read(true)
        .write(true)
        .open(&lock_path)
        .map_err(|error| format!("无法打开服务锁：{error}"))?;

    if lock.try_lock_exclusive().is_err() {
        return wait_for_winner(data_dir).map(|info| StartOutcome {
            info,
            started: false,
        });
    }

    let result = ensure_locked(data_dir, resources, idle_timeout);
    let _ = FileExt::unlock(&lock);
    result.map(|info| StartOutcome {
        info,
        started: true,
    })
}

fn ensure_locked(
    data_dir: &Path,
    resources: &Resources,
    idle_timeout: u64,
) -> Result<DaemonInfo, String> {
    if let Some(info) = read_info(data_dir) {
        if let Some(health) = health_on(info.port) {
            let version = health.get("version").and_then(Value::as_str).unwrap_or("");
            if info.version == APP_VERSION && version == APP_VERSION {
                return Ok(info);
            }
            match request(info.port, "POST", "/api/daemon/shutdown", Some(&json!({}))) {
                Ok(response) if response.status == 200 => {}
                Ok(response) if response.status == 409 => {
                    return Err("旧版本本机引擎仍有导出或语音转写任务，请等待完成后再启动新版本。".into());
                }
                Ok(response) => {
                    return Err(format!(
                        "检测到无法自动关闭的旧版本本机引擎（HTTP {}），请先关闭旧版窗口后重试。",
                        response.status
                    ));
                }
                Err(_) => {}
            }
            if !wait_port_down(info.port, STOP_TIMEOUT) {
                return Err("旧版本本机引擎未能停止，请关闭旧版窗口或重启系统后重试。".into());
            }
        }
        let _ = fs::remove_file(info_path(data_dir));
    }

    let port = free_port()?;
    let log_path = log_dir(data_dir).join("daemon.log");
    let mut log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .map_err(|error| format!("无法打开服务日志：{error}"))?;
    let _ = writeln!(
        log,
        "\n=== {} start port={} version={} ===",
        epoch_seconds(),
        port,
        APP_VERSION
    );

    let mut command = Command::new(&resources.backend);
    command
        .arg("--data-dir")
        .arg(data_dir)
        .arg("--ffmpeg-dir")
        .arg(&resources.ffmpeg_dir)
        .arg("--port")
        .arg(port.to_string())
        .arg("--idle-timeout")
        .arg(idle_timeout.max(1).to_string())
        .stdin(Stdio::null())
        .stdout(Stdio::from(
            log.try_clone()
                .map_err(|error| format!("无法写入服务日志：{error}"))?,
        ))
        .stderr(Stdio::from(log));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP: no console, and the
        // daemon keeps running after every desktop window closes.
        command.creation_flags(0x0800_0000 | 0x0000_0200);
    }
    let mut child = command
        .spawn()
        .map_err(|error| format!("无法启动本机剪辑服务：{error}"))?;

    let deadline = Instant::now() + START_TIMEOUT;
    loop {
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!(
                "本机剪辑服务提前退出（{status}）。日志：{}",
                log_path.display()
            ));
        }
        if let Some(health) = health_on(port) {
            if health.get("version").and_then(Value::as_str) == Some(APP_VERSION) {
                break;
            }
            return Err(format!(
                "本机剪辑服务版本不匹配（需要 {APP_VERSION}）。日志：{}",
                log_path.display()
            ));
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err(format!(
                "本机剪辑服务启动超时（75 秒）。日志：{}",
                log_path.display()
            ));
        }
        std::thread::sleep(Duration::from_millis(250));
    }

    let info = DaemonInfo {
        port,
        pid: child.id(),
        version: APP_VERSION.to_string(),
        data_dir: data_dir.to_string_lossy().to_string(),
        started_at: epoch_seconds(),
    };
    write_info(data_dir, &info)?;
    Ok(info)
}

fn wait_for_winner(data_dir: &Path) -> Result<DaemonInfo, String> {
    let deadline = Instant::now() + START_TIMEOUT;
    loop {
        if let Some(info) = read_info(data_dir) {
            if let Some(health) = health_on(info.port) {
                if health.get("version").and_then(Value::as_str) == Some(APP_VERSION) {
                    return Ok(info);
                }
            }
        }
        if Instant::now() >= deadline {
            return Err("另一个实例正在启动本机剪辑服务，等待超时，请稍后重试。".into());
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

pub fn health_on(port: u16) -> Option<Value> {
    let response = request(port, "GET", "/api/health", None).ok()?;
    if response.status != 200 {
        return None;
    }
    response.json().ok()
}

pub fn status(data_dir: &Path) -> Value {
    let info = read_info(data_dir);
    let health = info.as_ref().and_then(|item| health_on(item.port));
    json!({
        "running": health.is_some(),
        "data_dir": data_dir.to_string_lossy(),
        "info": info,
        "health": health,
    })
}

pub fn stop(data_dir: &Path, force: bool) -> Result<Value, String> {
    let Some(info) = read_info(data_dir) else {
        return Ok(json!({"stopped": false, "message": "本机剪辑服务未运行"}));
    };
    let path = format!("/api/daemon/shutdown?force={force}");
    match request(info.port, "POST", &path, Some(&json!({}))) {
        Ok(response) if response.status == 200 => {}
        Ok(response) if response.status == 409 => {
            return Err(response.error_message());
        }
        Ok(_) | Err(_) => {
            let _ = fs::remove_file(info_path(data_dir));
            return Ok(json!({"stopped": true, "pid": info.pid, "port": info.port}));
        }
    }
    let gone = wait_port_down(info.port, STOP_TIMEOUT);
    let _ = fs::remove_file(info_path(data_dir));
    if !gone {
        return Err("本机剪辑服务未在 15 秒内退出".into());
    }
    Ok(json!({"stopped": true, "pid": info.pid, "port": info.port}))
}

pub fn wait_port_down(port: u16, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    loop {
        if health_on(port).is_none() {
            return true;
        }
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

pub fn heartbeat(port: u16) {
    let _ = request(port, "GET", "/api/health", None);
}

pub fn request(
    port: u16,
    method: &str,
    path: &str,
    body: Option<&Value>,
) -> Result<HttpResponse, String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(3))
        .map_err(|error| format!("无法连接本机剪辑服务：{error}"))?;
    stream
        .set_read_timeout(Some(Duration::from_secs(600)))
        .map_err(|error| format!("无法设置读取超时：{error}"))?;
    stream
        .set_write_timeout(Some(Duration::from_secs(30)))
        .map_err(|error| format!("无法设置写入超时：{error}"))?;

    let payload = match body {
        Some(value) => serde_json::to_vec(value).map_err(|error| format!("请求序列化失败：{error}"))?,
        None => Vec::new(),
    };
    let mut head = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nContent-Length: {}\r\n",
        payload.len()
    );
    if body.is_some() {
        head.push_str("Content-Type: application/json\r\n");
    }
    head.push_str("\r\n");
    stream
        .write_all(head.as_bytes())
        .and_then(|_| stream.write_all(&payload))
        .map_err(|error| format!("发送请求失败：{error}"))?;

    let mut raw = Vec::new();
    stream
        .read_to_end(&mut raw)
        .map_err(|error| format!("读取本机服务响应失败：{error}"))?;
    parse_response(&raw)
}

pub fn download(port: u16, path: &str, target: &Path) -> Result<u64, String> {
    download_request(port, "GET", path, None, target)
}

pub fn download_request(
    port: u16,
    method: &str,
    path: &str,
    body: Option<&Value>,
    target: &Path,
) -> Result<u64, String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(3))
        .map_err(|error| format!("无法连接本机剪辑服务：{error}"))?;
    stream
        .set_read_timeout(Some(Duration::from_secs(600)))
        .map_err(|error| format!("无法设置读取超时：{error}"))?;
    let payload = match body {
        Some(value) => serde_json::to_vec(value).map_err(|error| format!("请求序列化失败：{error}"))?,
        None => Vec::new(),
    };
    let mut head = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nContent-Length: {}\r\n",
        payload.len()
    );
    if body.is_some() {
        head.push_str("Content-Type: application/json\r\n");
    }
    head.push_str("\r\n");
    stream
        .write_all(head.as_bytes())
        .and_then(|_| stream.write_all(&payload))
        .map_err(|error| format!("发送请求失败：{error}"))?;

    let mut header = Vec::new();
    let mut chunk = [0u8; 16 * 1024];
    let mut body_start = None;
    while body_start.is_none() {
        let size = stream
            .read(&mut chunk)
            .map_err(|error| format!("读取本机服务响应失败：{error}"))?;
        if size == 0 {
            return Err("本机服务未返回完整响应".into());
        }
        header.extend_from_slice(&chunk[..size]);
        if let Some(index) = header.windows(4).position(|window| window == b"\r\n\r\n") {
            body_start = Some(index + 4);
        }
    }
    let split = body_start.unwrap_or(header.len());
    let head_text = String::from_utf8_lossy(&header[..split]).to_string();
    let mut lines = head_text.split("\r\n");
    let status = lines
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|value| value.parse::<u16>().ok())
        .ok_or_else(|| "本机服务返回无效响应".to_string())?;
    if status != 200 {
        let mut rest = header[split..].to_vec();
        let _ = stream.read_to_end(&mut rest);
        let response = HttpResponse { status, body: rest };
        return Err(response.error_message());
    }
    let lowercase = head_text.to_ascii_lowercase();
    let length = lowercase
        .lines()
        .find_map(|line| line.strip_prefix("content-length:"))
        .and_then(|value| value.trim().parse::<u64>().ok());

    if let Some(parent) = target.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|error| format!("无法创建 {}：{error}", parent.display()))?;
        }
    }
    let mut file = File::create(target).map_err(|error| format!("无法写入 {}：{error}", target.display()))?;
    let mut written = 0u64;
    let pending = &header[split..];
    if !pending.is_empty() {
        file.write_all(pending)
            .map_err(|error| format!("无法写入 {}：{error}", target.display()))?;
        written += pending.len() as u64;
    }
    loop {
        let size = stream
            .read(&mut chunk)
            .map_err(|error| format!("下载中断：{error}"))?;
        if size == 0 {
            break;
        }
        file.write_all(&chunk[..size])
            .map_err(|error| format!("无法写入 {}：{error}", target.display()))?;
        written += size as u64;
    }
    if let Some(expected) = length {
        if written < expected {
            return Err(format!("下载不完整（{written}/{expected} 字节）"));
        }
    }
    Ok(written)
}

fn parse_response(raw: &[u8]) -> Result<HttpResponse, String> {
    let split = raw
        .windows(4)
        .position(|window| window == b"\r\n\r\n")
        .ok_or_else(|| "本机服务返回无效响应".to_string())?;
    let head = String::from_utf8_lossy(&raw[..split]).to_string();
    let mut lines = head.split("\r\n");
    let status = lines
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|value| value.parse::<u16>().ok())
        .ok_or_else(|| "本机服务返回无效状态码".to_string())?;
    let mut body = raw[split + 4..].to_vec();
    if head.to_ascii_lowercase().contains("transfer-encoding: chunked") {
        body = decode_chunked(&body)?;
    }
    Ok(HttpResponse { status, body })
}

fn decode_chunked(mut raw: &[u8]) -> Result<Vec<u8>, String> {
    let mut output = Vec::new();
    loop {
        let line_end = raw
            .windows(2)
            .position(|window| window == b"\r\n")
            .ok_or_else(|| "本机服务返回无效分块数据".to_string())?;
        let line = String::from_utf8_lossy(&raw[..line_end]);
        let size_text = line.split(';').next().unwrap_or("").trim();
        let size = usize::from_str_radix(size_text, 16)
            .map_err(|_| "本机服务返回无效分块长度".to_string())?;
        raw = &raw[line_end + 2..];
        if size == 0 {
            break;
        }
        if raw.len() < size + 2 {
            return Err("本机服务返回不完整分块数据".into());
        }
        output.extend_from_slice(&raw[..size]);
        raw = &raw[size + 2..];
    }
    Ok(output)
}

fn epoch_seconds() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or(0)
}
