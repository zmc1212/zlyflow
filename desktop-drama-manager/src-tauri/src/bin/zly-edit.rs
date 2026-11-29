//! ZLY 智能剪辑命令行：与本机桌面端共享同一引擎和工程数据。

use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Duration;

use clap::{Args, Parser, Subcommand};
use serde_json::{json, Value};
use zly_smart_edit_lib::daemon::{self, DaemonInfo};

#[derive(Parser)]
#[command(
    name = "zly-edit",
    version,
    about = "ZLY 智能剪辑命令行（本机工程、素材、时间线、字幕与导出）",
    disable_help_subcommand = true
)]
struct Cli {
    /// 本机数据目录；默认与桌面端一致（Windows `%LOCALAPPDATA%`、macOS `~/Library/Application Support`，应用目录 `com.zly.dramamanager`）
    #[arg(long, global = true, value_name = "DIR")]
    data_dir: Option<PathBuf>,
    /// 输出 JSON，适合脚本和智能体
    #[arg(long, global = true)]
    json: bool,
    /// 引擎未运行时直接报错，不自动启动
    #[arg(long, global = true)]
    no_start: bool,
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// 查看、启动或停止共享的本机引擎
    Daemon {
        #[command(subcommand)]
        action: DaemonAction,
    },
    /// 检查引擎和 FFmpeg 状态
    Health,
    /// 工程管理
    Project {
        #[command(subcommand)]
        action: ProjectAction,
    },
    /// 引用本机视频、图片或音频（不复制、不上传）
    Media {
        #[command(subcommand)]
        action: MediaAction,
    },
    /// 读取或保存时间线工程
    Timeline {
        #[command(subcommand)]
        action: TimelineAction,
    },
    /// 智能剪辑动作：预览、查询、调整顺序和确认
    Action {
        #[command(subcommand)]
        action: ActionAction,
    },
    /// 添加标题或字幕
    Text {
        #[command(subcommand)]
        action: TextAction,
    },
    /// 语音转写字幕
    Transcript {
        #[command(subcommand)]
        action: TranscriptAction,
    },
    /// 导出 MP4 成片
    Export {
        #[command(subcommand)]
        action: ExportAction,
    },
    /// 导出 JSON / XML / OTIO / 剪映工程包
    Bundle {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        #[arg(long, default_value = "json", value_parser = ["json", "xml", "otio", "jianying"])]
        format: String,
        /// 将时间线使用的原始素材一并打包
        #[arg(long)]
        include_media: bool,
        /// 工程文档文件；默认使用已保存的时间线
        #[arg(long, value_name = "FILE")]
        file: Option<PathBuf>,
        /// 输出 ZIP 路径或目录
        #[arg(long, short, value_name = "PATH")]
        out: Option<PathBuf>,
    },
    /// 导出目录与语音转写设置
    Settings {
        #[command(subcommand)]
        action: SettingsAction,
    },
}

#[derive(Subcommand)]
enum DaemonAction {
    /// 查看共享引擎状态
    Status,
    /// 启动引擎（已在运行则复用）
    Start,
    /// 停止引擎
    Stop {
        /// 忽略正在进行的导出或转写
        #[arg(long)]
        force: bool,
    },
}

#[derive(Subcommand)]
enum ProjectAction {
    List,
    Get {
        id: String,
    },
    Create {
        name: String,
    },
    Rename {
        id: String,
        name: String,
    },
    Copy {
        id: String,
    },
    Delete {
        id: String,
        /// 确认删除工程记录（本机素材文件不会被删除）
        #[arg(long)]
        yes: bool,
    },
}

#[derive(Subcommand)]
enum MediaAction {
    /// 按输入顺序引用一个或多个文件/文件夹
    Import {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        /// 本机绝对路径；可一次传入多个，按输入顺序引用
        #[arg(required = true, value_name = "PATH")]
        paths: Vec<PathBuf>,
        /// 文件夹包含子目录
        #[arg(long)]
        recursive: bool,
    },
}

#[derive(Subcommand)]
enum TimelineAction {
    /// 读取已保存的时间线与版本号
    Get {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
    },
    /// 保存时间线；自动使用最新版本，冲突时可用 --revision 重试
    Save {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        /// 完整工程 JSON；- 表示标准输入
        #[arg(long, value_name = "FILE")]
        file: PathBuf,
        /// 指定期望版本；默认读取当前版本
        #[arg(long)]
        revision: Option<i64>,
    },
}

#[derive(Subcommand)]
enum ActionAction {
    /// 预览智能铺轨清单，不修改时间线
    Preview {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        /// 剪辑动作：video_arrange、subtitle_arrange、audio_subtitle、dialogue_cut、quick_cut、highlight_cut、hook_cut
        #[arg(long, default_value = "video_arrange")]
        operation: String,
        /// 期望版本；默认读取当前时间线版本
        #[arg(long)]
        revision: Option<i64>,
        /// 按给定顺序铺轨的视频素材 ID，可重复
        #[arg(long = "asset-id", value_name = "ID")]
        asset_ids: Vec<String>,
        /// 引流剪辑策略：conflict_3s、climax_only、quote_open、ending_hook、trailer
        #[arg(long)]
        strategy: Option<String>,
    },
    /// 查询剪辑动作清单与执行结果
    Get {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        action_id: String,
    },
    /// 按目标顺序重新生成待确认的铺轨清单
    Reorder {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        action_id: String,
        /// 按目标顺序排列的素材 ID，可重复
        #[arg(long = "asset-id", value_name = "ID", required = true)]
        asset_ids: Vec<String>,
    },
    /// 确认并原子写入时间线
    Confirm {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        action_id: String,
    },
}

#[derive(Subcommand)]
enum TextAction {
    /// 向标题轨或字幕轨添加文字
    Add {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        /// 文字内容，最多 1000 字
        #[arg(long, value_name = "TEXT")]
        text: String,
        /// title 写入标题轨，subtitle 写入字幕轨
        #[arg(long, default_value = "title", value_parser = ["title", "subtitle"])]
        preset: String,
        #[arg(long, default_value_t = 0.0)]
        start: f64,
        #[arg(long, default_value_t = 3.0)]
        duration: f64,
        /// 字号；留空使用预设值
        #[arg(long)]
        font_size: Option<f64>,
        /// 颜色 #RRGGBB；留空使用预设值
        #[arg(long)]
        color: Option<String>,
        #[arg(long, default_value_t = 0.0)]
        x: f64,
        /// 纵向位置；留空使用预设值
        #[arg(long)]
        y: Option<f64>,
    },
}

#[derive(Subcommand)]
enum TranscriptAction {
    /// 读取转写结果
    Get {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
    },
    /// 开始或重新开始转写
    Start {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        #[arg(long)]
        force: bool,
    },
}

#[derive(Subcommand)]
enum ExportAction {
    /// 创建 MP4 导出任务
    Start {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        #[arg(long, default_value_t = 1080)]
        quality: u32,
        /// 本机绝对导出目录；默认使用设置中的目录
        #[arg(long, value_name = "DIR")]
        output_dir: Option<String>,
        /// 工程文档文件；默认使用已保存的时间线
        #[arg(long, value_name = "FILE")]
        file: Option<PathBuf>,
        /// 等待导出完成后返回
        #[arg(long)]
        wait: bool,
    },
    /// 查询导出任务
    Status {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        job: String,
    },
    /// 下载导出文件到指定路径
    Download {
        project: String,
        #[arg(long, default_value = "main")]
        sequence: String,
        job: String,
        #[arg(long, short, value_name = "PATH")]
        out: PathBuf,
    },
}

#[derive(Subcommand)]
enum SettingsAction {
    /// 读取导出目录、FFmpeg 与转写状态
    Get,
    /// 更新导出目录或转写模型
    Set {
        #[arg(long, value_name = "DIR")]
        export_dir: Option<String>,
        /// 留空字符串恢复默认模型
        #[arg(long, value_name = "MODEL")]
        asr_model: Option<String>,
    },
    /// OpenAI 兼容语音转写服务
    Llm {
        #[command(subcommand)]
        action: LlmAction,
    },
}

#[derive(Subcommand)]
enum LlmAction {
    Get,
    Set(LlmSetArgs),
    Test(LlmTestArgs),
}

#[derive(Args)]
struct LlmSetArgs {
    #[arg(long)]
    base_url: Option<String>,
    #[arg(long)]
    model: Option<String>,
    #[arg(long)]
    api_key: Option<String>,
    #[arg(long)]
    asr_model: Option<String>,
    #[arg(long, conflicts_with = "disable")]
    enable: bool,
    #[arg(long, conflicts_with = "enable")]
    disable: bool,
}

#[derive(Args)]
struct LlmTestArgs {
    #[arg(long)]
    base_url: Option<String>,
    #[arg(long)]
    api_key: Option<String>,
}

struct CliError(String);

impl From<String> for CliError {
    fn from(value: String) -> Self {
        CliError(value)
    }
}

impl From<&str> for CliError {
    fn from(value: &str) -> Self {
        CliError(value.to_string())
    }
}

type Result<T> = std::result::Result<T, CliError>;

fn main() {
    let cli = Cli::parse();
    if let Err(CliError(message)) = run(cli) {
        eprintln!("错误：{message}");
        std::process::exit(1);
    }
}

fn run(cli: Cli) -> Result<()> {
    let json = cli.json;
    let auto_start = !cli.no_start;
    let data_dir = cli.data_dir.unwrap_or_else(daemon::data_dir);
    match cli.command {
        Commands::Daemon { action } => run_daemon(json, auto_start, &data_dir, action),
        Commands::Health => {
            let info = engine(&data_dir, auto_start)?;
            let health = call(&info, "GET", "/api/health", None)?;
            emit(json, &health, |value| {
                format!(
                    "引擎运行中 · v{} · 端口 {} · FFmpeg {} · 数据目录 {}",
                    text(value, "version"),
                    info.port,
                    if value.get("ffmpeg").and_then(Value::as_bool).unwrap_or(false) {
                        "可用"
                    } else {
                        "不可用"
                    },
                    text(value, "data_dir")
                )
            })
        }
        Commands::Project { action } => run_project(json, auto_start, &data_dir, action),
        Commands::Media { action } => run_media(json, auto_start, &data_dir, action),
        Commands::Timeline { action } => run_timeline(json, auto_start, &data_dir, action),
        Commands::Action { action } => run_action(json, auto_start, &data_dir, action),
        Commands::Text { action } => run_text(json, auto_start, &data_dir, action),
        Commands::Transcript { action } => run_transcript(json, auto_start, &data_dir, action),
        Commands::Export { action } => run_export(json, auto_start, &data_dir, action),
        Commands::Bundle {
            project,
            sequence,
            format,
            include_media,
            file,
            out,
        } => run_bundle(json, auto_start, &data_dir, project, sequence, format, include_media, file, out),
        Commands::Settings { action } => run_settings(json, auto_start, &data_dir, action),
    }
}

fn run_daemon(json: bool, auto_start: bool, data_dir: &Path, action: DaemonAction) -> Result<()> {
    let _ = auto_start;
    match action {
        DaemonAction::Status => {
            let status = daemon::status(data_dir);
            emit(json, &status, |value| {
                if value.get("running").and_then(Value::as_bool).unwrap_or(false) {
                    let port = value.pointer("/info/port").and_then(Value::as_u64).unwrap_or(0);
                    let pid = value.pointer("/info/pid").and_then(Value::as_u64).unwrap_or(0);
                    format!("引擎运行中 · 端口 {port} · PID {pid} · 数据目录 {}", data_dir.display())
                } else {
                    format!("引擎未运行 · 数据目录 {}", data_dir.display())
                }
            })
        }
        DaemonAction::Start => {
            let info = engine(data_dir, true)?;
            let status = daemon::status(data_dir);
            emit(json, &status, |_| {
                format!("引擎已就绪 · 端口 {} · PID {}", info.port, info.pid)
            })
        }
        DaemonAction::Stop { force } => {
            let value = daemon::stop(data_dir, force)?;
            emit(json, &value, |result| {
                if result.get("stopped").and_then(Value::as_bool).unwrap_or(false) {
                    format!(
                        "引擎已停止 · PID {}",
                        result.get("pid").and_then(Value::as_u64).unwrap_or(0)
                    )
                } else {
                    "引擎未运行".to_string()
                }
            })
        }
    }
}

fn run_project(json: bool, auto_start: bool, data_dir: &Path, action: ProjectAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        ProjectAction::List => {
            let value = call(&info, "GET", "/api/standalone/projects", None)?;
            emit(json, &value, |items| {
                let rows = items.as_array().cloned().unwrap_or_default();
                if rows.is_empty() {
                    return "还没有剪辑工程，使用 project create <名称> 新建。".into();
                }
                let mut lines = vec![format!("{:<22} {:<28} {:>6} {:>10}  {}", "ID", "名称", "片段", "时长", "更新时间")];
                for item in rows {
                    lines.push(format!(
                        "{:<22} {:<28} {:>6} {:>9.1}s  {}",
                        text(&item, "id"),
                        text(&item, "name"),
                        item.get("clip_count").and_then(Value::as_u64).unwrap_or(0),
                        item.get("duration").and_then(Value::as_f64).unwrap_or(0.0),
                        text(&item, "updated_at")
                    ));
                }
                lines.join("\n")
            })
        }
        ProjectAction::Get { id } => {
            let value = call(&info, "GET", &format!("/api/standalone/projects/{}", path_segment(&id)), None)?;
            emit(json, &value, |item| {
                format!(
                    "{} · {} · {} 个片段 · {:.1}s · {} 个素材",
                    text(item, "id"),
                    text(item, "name"),
                    item.get("clip_count").and_then(Value::as_u64).unwrap_or(0),
                    item.get("duration").and_then(Value::as_f64).unwrap_or(0.0),
                    item.get("asset_count").and_then(Value::as_u64).unwrap_or(0)
                )
            })
        }
        ProjectAction::Create { name } => {
            let value = call(&info, "POST", "/api/standalone/projects", Some(&json!({ "name": name })))?;
            emit(json, &value, |item| format!("已创建工程 {} · {}", text(item, "id"), text(item, "name")))
        }
        ProjectAction::Rename { id, name } => {
            let value = call(
                &info,
                "PATCH",
                &format!("/api/standalone/projects/{}", path_segment(&id)),
                Some(&json!({ "name": name })),
            )?;
            emit(json, &value, |item| format!("已重命名工程 {} · {}", text(item, "id"), text(item, "name")))
        }
        ProjectAction::Copy { id } => {
            let value = call(
                &info,
                "POST",
                &format!("/api/standalone/projects/{}/copy", path_segment(&id)),
                Some(&json!({})),
            )?;
            emit(json, &value, |item| format!("已复制为 {} · {}", text(item, "id"), text(item, "name")))
        }
        ProjectAction::Delete { id, yes } => {
            if !yes {
                return Err("删除工程需要显式添加 --yes；本机素材文件不会被删除".into());
            }
            let value = call(
                &info,
                "DELETE",
                &format!("/api/standalone/projects/{}", path_segment(&id)),
                None,
            )?;
            emit(json, &value, |_| format!("已删除工程记录 {id}（原始素材未删除）"))
        }
    }
}

fn run_media(json: bool, auto_start: bool, data_dir: &Path, action: MediaAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        MediaAction::Import {
            project,
            sequence,
            paths,
            recursive,
        } => {
            let path_texts = paths
                .iter()
                .map(|path| path.to_string_lossy().to_string())
                .collect::<Vec<_>>();
            let value = call(
                &info,
                "POST",
                &format!("/api/standalone/projects/{}/media", path_segment(&project)),
                Some(&json!({ "paths": path_texts, "recursive": recursive, "sequence_id": sequence })),
            )?;
            emit(json, &value, |result| {
                let assets = result.get("assets").and_then(Value::as_array).cloned().unwrap_or_default();
                let mut lines = vec![format!("已引用 {} 个素材（按输入顺序）：", assets.len())];
                for asset in assets {
                    lines.push(format!(
                        "  {} · {} · {}s · {}",
                        text(&asset, "id"),
                        text(&asset, "name"),
                        asset.get("duration").and_then(Value::as_f64).unwrap_or(0.0),
                        text(&asset, "kind")
                    ));
                }
                let skipped = result.get("skipped").cloned().unwrap_or(Value::Null);
                if !skipped.is_null() {
                    if let Some(items) = skipped.as_array() {
                        if !items.is_empty() {
                            lines.push(format!("跳过 {} 个不支持的文件", items.len()));
                        }
                    } else if let Some(count) = skipped.as_u64() {
                        if count > 0 {
                            lines.push(format!("跳过 {count} 个不支持的文件"));
                        }
                    }
                }
                lines.join("\n")
            })
        }
    }
}

fn run_timeline(json: bool, auto_start: bool, data_dir: &Path, action: TimelineAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        TimelineAction::Get { project, sequence } => {
            let value = call(&info, "GET", &timeline_path(&project, &sequence), None)?;
            emit(json, &value, |result| {
                format!(
                    "工程 {} · revision {} · {} 个片段 · {:.1}s",
                    project,
                    result.get("revision").and_then(Value::as_i64).unwrap_or(0),
                    result
                        .pointer("/document/clips")
                        .and_then(Value::as_array)
                        .map(|items| items.len())
                        .unwrap_or(0),
                    result
                        .pointer("/document/clips")
                        .and_then(Value::as_array)
                        .map(|items| {
                            items.iter().fold(0.0, |total, clip| {
                                total + clip.get("duration").and_then(Value::as_f64).unwrap_or(0.0)
                            })
                        })
                        .unwrap_or(0.0)
                )
            })
        }
        TimelineAction::Save {
            project,
            sequence,
            file,
            revision,
        } => {
            let parsed = read_json(&file)?;
            let (document, file_revision) = split_timeline(parsed)?;
            let revision = match revision.or(file_revision) {
                Some(value) => value,
                None => {
                    let current = call(&info, "GET", &timeline_path(&project, &sequence), None)?;
                    current.get("revision").and_then(Value::as_i64).unwrap_or(0)
                }
            };
            let value = call(
                &info,
                "PUT",
                &timeline_path(&project, &sequence),
                Some(&json!({ "revision": revision, "document": document })),
            )?;
            emit(json, &value, |result| {
                format!(
                    "已保存工程 {} · revision {}",
                    project,
                    result.get("revision").and_then(Value::as_i64).unwrap_or(0)
                )
            })
        }
    }
}

fn run_action(json: bool, auto_start: bool, data_dir: &Path, action: ActionAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        ActionAction::Preview {
            project,
            sequence,
            operation,
            revision,
            asset_ids,
            strategy,
        } => {
            let revision = match revision {
                Some(value) => value,
                None => {
                    let current = call(&info, "GET", &timeline_path(&project, &sequence), None)?;
                    current.get("revision").and_then(Value::as_i64).unwrap_or(0)
                }
            };
            let mut payload = json!({ "operation": operation, "revision": revision });
            if !asset_ids.is_empty() {
                payload["asset_ids"] = json!(asset_ids);
            }
            if let Some(strategy) = strategy {
                payload["strategy"] = json!(strategy);
            }
            let value = call(
                &info,
                "POST",
                &format!("{}/preview", actions_path(&project, &sequence)),
                Some(&payload),
            )?;
            emit(json, &value, |result| {
                format!(
                    "已生成铺轨清单 {} · {} · {} 个片段 · {:.1}s · 状态 {}",
                    text(result, "id"),
                    text(result, "title"),
                    result.get("count").and_then(Value::as_u64).unwrap_or(0),
                    result.get("total_duration").and_then(Value::as_f64).unwrap_or(0.0),
                    text(result, "status")
                )
            })
        }
        ActionAction::Get {
            project,
            sequence,
            action_id,
        } => {
            let value = call(
                &info,
                "GET",
                &action_path(&project, &sequence, &action_id),
                None,
            )?;
            emit(json, &value, |result| {
                format!(
                    "{} · {} · {} 个片段 · 状态 {} · revision {}",
                    text(result, "id"),
                    text(result, "title"),
                    result.get("count").and_then(Value::as_u64).unwrap_or(0),
                    text(result, "status"),
                    result.get("base_revision").and_then(Value::as_i64).unwrap_or(0)
                )
            })
        }
        ActionAction::Reorder {
            project,
            sequence,
            action_id,
            asset_ids,
        } => {
            let value = call(
                &info,
                "POST",
                &format!("{}/reorder", action_path(&project, &sequence, &action_id)),
                Some(&json!({ "asset_ids": asset_ids })),
            )?;
            emit(json, &value, |result| {
                format!(
                    "已调整铺轨顺序 {} · {} 个片段 · {:.1}s",
                    text(result, "id"),
                    result.get("count").and_then(Value::as_u64).unwrap_or(0),
                    result.get("total_duration").and_then(Value::as_f64).unwrap_or(0.0)
                )
            })
        }
        ActionAction::Confirm {
            project,
            sequence,
            action_id,
        } => {
            let value = call(
                &info,
                "POST",
                &format!("{}/confirm", action_path(&project, &sequence, &action_id)),
                Some(&json!({})),
            )?;
            emit(json, &value, |result| {
                let revision = result
                    .pointer("/snapshot/revision")
                    .and_then(Value::as_i64)
                    .unwrap_or(0);
                let clips = result
                    .pointer("/snapshot/document/clips")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let duration = clips
                    .iter()
                    .map(|clip| clip.get("duration").and_then(Value::as_f64).unwrap_or(0.0))
                    .sum::<f64>();
                format!(
                    "已确认并写入时间线 · revision {} · {} 个片段 · {:.1}s",
                    revision,
                    clips.len(),
                    duration
                )
            })
        }
    }
}

fn run_text(json: bool, auto_start: bool, data_dir: &Path, action: TextAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        TextAction::Add {
            project,
            sequence,
            text: content,
            preset,
            start,
            duration,
            font_size,
            color,
            x,
            y,
        } => {
            let finite = [Some(start), Some(duration), Some(x), font_size, y]
                .into_iter()
                .flatten()
                .all(f64::is_finite);
            if !finite {
                return Err("开始时间、时长、字号和位置必须是有限数字".into());
            }
            let mut payload = json!({
                "sequence_id": sequence,
                "text": content,
                "preset": preset,
                "start": start,
                "duration": duration,
                "x": x,
            });
            if let Some(font_size) = font_size {
                payload["font_size"] = json!(font_size);
            }
            if let Some(color) = color {
                payload["color"] = json!(color);
            }
            if let Some(y) = y {
                payload["y"] = json!(y);
            }
            let value = call(
                &info,
                "POST",
                &format!(
                    "/api/standalone/projects/{}/text",
                    path_segment(&project)
                ),
                Some(&payload),
            )?;
            emit(json, &value, |result| {
                let clip = result.get("clip").cloned().unwrap_or(Value::Null);
                let label = if clip.get("track").and_then(Value::as_str) == Some("title") {
                    "标题"
                } else {
                    "字幕"
                };
                let start = clip.get("start").and_then(Value::as_f64).unwrap_or(0.0);
                let duration = clip.get("duration").and_then(Value::as_f64).unwrap_or(0.0);
                format!(
                    "已添加{} · revision {} · {:.1}s–{:.1}s · 共 {} 个片段",
                    label,
                    result.get("revision").and_then(Value::as_i64).unwrap_or(0),
                    start,
                    start + duration,
                    result.get("clip_count").and_then(Value::as_u64).unwrap_or(0)
                )
            })
        }
    }
}

fn run_transcript(json: bool, auto_start: bool, data_dir: &Path, action: TranscriptAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        TranscriptAction::Get { project, sequence } => {
            let value = call(
                &info,
                "GET",
                &format!(
                    "/api/projects/{}/smart-edit/{}/transcript",
                    path_segment(&project),
                    path_segment(&sequence)
                ),
                None,
            )?;
            emit(json, &value, |result| {
                let status = text(result, "status");
                let count = result
                    .get("items")
                    .and_then(Value::as_array)
                    .map(|items| {
                        items
                            .iter()
                            .map(|item| {
                                item.get("segments")
                                    .and_then(Value::as_array)
                                    .map(|segments| segments.len())
                                    .unwrap_or(0)
                            })
                            .sum::<usize>()
                    })
                    .unwrap_or(0);
                format!("转写状态：{status} · {count} 条字幕片段")
            })
        }
        TranscriptAction::Start {
            project,
            sequence,
            force,
        } => {
            let value = call(
                &info,
                "POST",
                &format!(
                    "/api/projects/{}/smart-edit/{}/transcript",
                    path_segment(&project),
                    path_segment(&sequence)
                ),
                Some(&json!({ "force": force })),
            )?;
            emit(json, &value, |result| {
                format!(
                    "转写已开始 · 状态：{} · {}",
                    text(result, "status"),
                    text(result, "message")
                )
            })
        }
    }
}

fn run_export(json: bool, auto_start: bool, data_dir: &Path, action: ExportAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        ExportAction::Start {
            project,
            sequence,
            quality,
            output_dir,
            file,
            wait,
        } => {
            if quality != 720 && quality != 1080 {
                return Err("导出清晰度只能是 720 或 1080".into());
            }
            let document = match file {
                Some(path) => split_timeline(read_json(&path)?)?.0,
                None => {
                    let current = call(&info, "GET", &timeline_path(&project, &sequence), None)?;
                    current
                        .get("document")
                        .cloned()
                        .ok_or("当前工程还没有时间线，请先保存或使用 --file")?
                }
            };
            let started = call(
                &info,
                "POST",
                &format!("/api/projects/{}/smart-edit/exports/mp4", path_segment(&project)),
                Some(&json!({
                    "document": document,
                    "quality": quality,
                    "output_dir": output_dir,
                })),
            )?;
            let job = text(&started, "id");
            if !wait {
                return emit(json, &started, |result| {
                    format!(
                        "导出任务 {} 已创建 · {}",
                        text(result, "id"),
                        text(result, "output_path")
                    )
                });
            }
            let status = wait_export(&info, &project, &job)?;
            emit(json, &status, |result| {
                format!(
                    "导出完成 · {} · {}",
                    text(result, "id"),
                    text(result, "output_path")
                )
            })
        }
        ExportAction::Status {
            project,
            sequence: _,
            job,
        } => {
            let value = call(
                &info,
                "GET",
                &format!(
                    "/api/projects/{}/smart-edit/exports/{}",
                    path_segment(&project),
                    path_segment(&job)
                ),
                None,
            )?;
            emit(json, &value, |result| {
                let status = text(result, "status");
                let progress = result.get("progress").and_then(Value::as_u64).unwrap_or(0);
                let mut line = format!("导出任务 {job} · {status} · {progress}%");
                if let Some(path) = result.get("output_path").and_then(Value::as_str) {
                    line.push_str(&format!(" · {path}"));
                }
                if let Some(error) = result.get("error_message").and_then(Value::as_str) {
                    if !error.is_empty() {
                        line.push_str(&format!(" · {error}"));
                    }
                }
                line
            })
        }
        ExportAction::Download {
            project,
            sequence: _,
            job,
            out,
        } => {
            let target = resolve_download_target(&out, &format!("{job}.mp4"));
            let path = format!(
                "/api/projects/{}/smart-edit/exports/{}/file",
                path_segment(&project),
                path_segment(&job)
            );
            let bytes = daemon::download(info.port, &path, &target)?;
            let value = json!({ "saved": target.to_string_lossy(), "bytes": bytes });
            emit(json, &value, |result| {
                format!(
                    "已下载 {} 字节到 {}",
                    result.get("bytes").and_then(Value::as_u64).unwrap_or(0),
                    text(result, "saved")
                )
            })
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn run_bundle(
    json: bool,
    auto_start: bool,
    data_dir: &Path,
    project: String,
    sequence: String,
    format: String,
    include_media: bool,
    file: Option<PathBuf>,
    out: Option<PathBuf>,
) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    let document = match file {
        Some(path) => split_timeline(read_json(&path)?)?.0,
        None => {
            let current = call(&info, "GET", &timeline_path(&project, &sequence), None)?;
            current
                .get("document")
                .cloned()
                .ok_or("当前工程还没有时间线，请先保存或使用 --file")?
        }
    };
    let target = match out {
        Some(path) => resolve_download_target(&path, "smart-edit-project.zip"),
        None => PathBuf::from("smart-edit-project.zip"),
    };
    let api_path = format!(
        "/api/projects/{}/smart-edit/exports/bundle",
        path_segment(&project)
    );
    let payload = json!({
        "document": document,
        "format": format,
        "include_media": include_media,
    });
    let bytes = daemon::download_request(info.port, "POST", &api_path, Some(&payload), &target)?;
    let value = json!({ "saved": target.to_string_lossy(), "bytes": bytes });
    emit(json, &value, |result| {
        format!(
            "已导出 {} 字节到 {}",
            result.get("bytes").and_then(Value::as_u64).unwrap_or(0),
            text(result, "saved")
        )
    })
}

fn run_settings(json: bool, auto_start: bool, data_dir: &Path, action: SettingsAction) -> Result<()> {
    let info = engine(data_dir, auto_start)?;
    match action {
        SettingsAction::Get => {
            let value = call(&info, "GET", "/api/standalone/settings", None)?;
            emit(json, &value, |result| {
                format!(
                    "导出目录：{}\nFFmpeg：{}\n转写模型：{}",
                    text(result, "export_dir"),
                    if result.get("ffmpeg").and_then(Value::as_bool).unwrap_or(false) {
                        "可用"
                    } else {
                        "不可用"
                    },
                    text(result, "asr_model")
                )
            })
        }
        SettingsAction::Set {
            export_dir,
            asr_model,
        } => {
            if export_dir.is_none() && asr_model.is_none() {
                return Err("请至少提供 --export-dir 或 --asr-model".into());
            }
            let value = call(
                &info,
                "PUT",
                "/api/standalone/settings",
                Some(&json!({ "export_dir": export_dir, "asr_model": asr_model })),
            )?;
            emit(json, &value, |result| {
                format!(
                    "设置已保存 · 导出目录 {} · 转写模型 {}",
                    text(result, "export_dir"),
                    text(result, "asr_model")
                )
            })
        }
        SettingsAction::Llm { action } => match action {
            LlmAction::Get => {
                let value = call(&info, "GET", "/api/standalone/settings/llm", None)?;
                emit(json, &value, |result| {
                    format!(
                        "转写服务：{} · 模型 {} · API Key {} · 可用 {} · ASR 模型 {}",
                        if result.get("enabled").and_then(Value::as_bool).unwrap_or(false) {
                            "已启用"
                        } else {
                            "未启用"
                        },
                        text(result, "model"),
                        if result.get("has_api_key").and_then(Value::as_bool).unwrap_or(false) {
                            "已保存"
                        } else {
                            "未保存"
                        },
                        if result.get("asr_available").and_then(Value::as_bool).unwrap_or(false) {
                            "是"
                        } else {
                            "否"
                        },
                        text(result, "asr_model")
                    )
                })
            }
            LlmAction::Set(args) => {
                let current = call(&info, "GET", "/api/standalone/settings/llm", None)?;
                let mut payload = json!({
                    "enabled": current.get("enabled").and_then(Value::as_bool).unwrap_or(true),
                    "base_url": args.base_url.unwrap_or_else(|| text(&current, "base_url")),
                    "model": args.model.unwrap_or_else(|| text(&current, "model")),
                });
                if args.enable {
                    payload["enabled"] = json!(true);
                }
                if args.disable {
                    payload["enabled"] = json!(false);
                }
                if let Some(key) = args.api_key {
                    payload["api_key"] = json!(key);
                }
                if let Some(model) = args.asr_model {
                    payload["asr_model"] = json!(model);
                }
                let value = call(&info, "PUT", "/api/standalone/settings/llm", Some(&payload))?;
                emit(json, &value, |result| {
                    format!("转写服务设置已保存 · ASR 模型 {}", text(result, "asr_model"))
                })
            }
            LlmAction::Test(args) => {
                let mut payload = json!({});
                if let Some(base_url) = args.base_url {
                    payload["base_url"] = json!(base_url);
                }
                if let Some(api_key) = args.api_key {
                    payload["api_key"] = json!(api_key);
                }
                let value = call(&info, "POST", "/api/standalone/settings/llm/test", Some(&payload))?;
                emit(json, &value, |result| {
                    format!(
                        "连接成功 · {} 个模型 · {}",
                        result.get("count").and_then(Value::as_u64).unwrap_or(0),
                        result
                            .get("models")
                            .and_then(Value::as_array)
                            .map(|items| items
                                .iter()
                                .filter_map(Value::as_str)
                                .take(5)
                                .collect::<Vec<_>>()
                                .join(", "))
                            .unwrap_or_default()
                    )
                })
            }
        },
    }
}

fn engine(data_dir: &Path, auto_start: bool) -> Result<DaemonInfo> {
    if let Some(info) = daemon::development_from_env(data_dir)? {
        return Ok(info);
    }
    if let Some(info) = daemon::read_info(data_dir) {
        if let Some(supervisor) = info.development_supervisor_pid {
            if daemon::health_on(info.port).is_some() {
                return Ok(daemon::connect_development(data_dir, info.port, Some(supervisor))?);
            }
            daemon::clear_stale_development(data_dir, &info)?;
            if !auto_start {
                return Err("开发版引擎已停止；去掉 --no-start 可自动启动".into());
            }
        } else {
            if let Some(health) = daemon::health_on(info.port) {
                if health.get("version").and_then(Value::as_str) == Some(daemon::APP_VERSION) {
                    return Ok(info);
                }
                if !auto_start {
                    return Err("本机引擎版本不匹配，请先停止后重试".into());
                }
            } else if !auto_start {
                return Err("本机引擎未运行；去掉 --no-start 可自动启动".into());
            }
        }
    } else if !auto_start {
        return Err("本机引擎未运行；去掉 --no-start 可自动启动".into());
    }

    let exe = std::env::current_exe().map_err(|error| format!("无法定位命令行程序：{error}"))?;
    let exe_dir = exe
        .parent()
        .map(Path::to_path_buf)
        .ok_or("无法定位命令行程序目录")?;
    let mut roots = vec![exe_dir.clone()];
    if let Some(parent) = exe_dir.parent() {
        roots.push(parent.to_path_buf());
    }
    roots.push(PathBuf::from(env!("CARGO_MANIFEST_DIR")));
    let resources = daemon::resolve_resources(&roots)?;
    let outcome = daemon::ensure_daemon(data_dir, &resources, daemon::DEFAULT_IDLE_TIMEOUT_SECS)?;
    Ok(outcome.info)
}

fn call(info: &DaemonInfo, method: &str, path: &str, body: Option<&Value>) -> Result<Value> {
    let response = daemon::request(info.port, method, path, body)?;
    if !(200..300).contains(&response.status) {
        return Err(response.error_message().into());
    }
    if response.body.is_empty() {
        return Ok(Value::Null);
    }
    Ok(response.json()?)
}

fn wait_export(info: &DaemonInfo, project: &str, job: &str) -> Result<Value> {
    let path = format!(
        "/api/projects/{}/smart-edit/exports/{}",
        path_segment(project),
        path_segment(job)
    );
    for _ in 0..7200 {
        let status = call(info, "GET", &path, None)?;
        match status.get("status").and_then(Value::as_str) {
            Some("completed") => return Ok(status),
            Some("failed") => {
                let message = status
                    .get("error_message")
                    .and_then(Value::as_str)
                    .unwrap_or("导出失败");
                return Err(format!("导出失败：{message}").into());
            }
            _ => std::thread::sleep(Duration::from_secs(1)),
        }
    }
    Err("导出等待超过 2 小时；任务可能仍在后台运行，请用 export status 查询".into())
}

fn timeline_path(project: &str, sequence: &str) -> String {
    format!(
        "/api/projects/{}/smart-edit/{}",
        path_segment(project),
        path_segment(sequence)
    )
}

fn actions_path(project: &str, sequence: &str) -> String {
    format!("{}/actions", timeline_path(project, sequence))
}

fn action_path(project: &str, sequence: &str, action_id: &str) -> String {
    format!("{}/{}", actions_path(project, sequence), path_segment(action_id))
}

fn path_segment(value: &str) -> String {
    let mut output = String::new();
    for byte in value.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                output.push(byte as char)
            }
            _ => output.push_str(&format!("%{byte:02X}")),
        }
    }
    output
}

fn read_json(path: &Path) -> Result<Value> {
    let raw = if path == Path::new("-") {
        let mut buffer = String::new();
        std::io::stdin()
            .read_to_string(&mut buffer)
            .map_err(|error| format!("无法读取标准输入：{error}"))?;
        buffer
    } else {
        std::fs::read_to_string(path)
            .map_err(|error| format!("无法读取 {}：{error}", path.display()))?
    };
    serde_json::from_str(&raw).map_err(|error| format!("JSON 解析失败：{error}").into())
}

fn split_timeline(value: Value) -> Result<(Value, Option<i64>)> {
    if let Some(document) = value.get("document").cloned() {
        let revision = value.get("revision").and_then(Value::as_i64);
        return Ok((document, revision));
    }
    Ok((value, None))
}

fn resolve_download_target(path: &Path, fallback: &str) -> PathBuf {
    if path.is_dir() {
        path.join(fallback)
    } else {
        path.to_path_buf()
    }
}

fn emit<F>(json: bool, value: &Value, human: F) -> Result<()>
where
    F: FnOnce(&Value) -> String,
{
    if json {
        println!(
            "{}",
            serde_json::to_string_pretty(value).map_err(|error| format!("JSON 输出失败：{error}"))?
        );
    } else {
        println!("{}", human(value));
    }
    Ok(())
}

fn text(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}
