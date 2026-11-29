# macOS 迁移与验收指南

更新时间：2026-11-17

本文件说明把「ZLY 漫剧管理」从 Windows 迁移到 macOS 的完整步骤、制作与发布能力需要接通的外部环境，以及逐项验收命令。仓库内的平台适配已覆盖数据目录、可执行文件发现、Chrome 通道、桌面壳与打包脚本；AI 制作与发布仍依赖本机已安装的 Agent、技能和登录状态，这部分必须在新机器上实测。

## 一、依赖安装

```bash
xcode-select --install                 # Tauri 编译需要 clang
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
brew install node@20 pnpm ffmpeg
brew install --cask google-chrome
brew install --cask powershell         # 新建剧目使用工作区的 tools/新建剧集.ps1
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
```

Python 3.10+（建议 3.12）：`brew install python@3.12`，或使用 python.org 安装包。仓库不内置 Python，也不在 macOS 上复用 Windows 的 `.venv`。

AI 执行器任选其一，均需先在图形界面完成登录：

- Codex：安装 Codex CLI / 桌面版，确认终端里 `codex --version` 可用。
- Qoder CLI、CodeBuddy Code：按各自文档安装，启动参数为 `--acp`。

`shutil.which` 的查找依赖 `PATH`。从 Finder 启动的应用不会继承 shell 的 `PATH`，因此管理器在后端启动时会把 `/opt/homebrew/bin`、`/usr/local/bin`、`~/.local/bin`、`~/.codex/bin` 等常见目录补进 `PATH`（`backend/app/platform_paths.py`）；仍建议先用终端确认 `which codex ffmpeg pwsh` 都有输出。

## 二、代码与数据迁移

```bash
git clone <仓库地址> ~/zly-drama-manager
cd ~/zly-drama-manager
pnpm --dir frontend install
npm --prefix desktop-drama-manager ci
python3 -m pip install -r backend/requirements-dev.txt   # 仅开发/测试需要
```

应用数据从 Windows 拷到 macOS 的对应目录：

| 内容 | Windows | macOS |
| --- | --- | --- |
| 应用数据、SQLite、凭据密钥 | `%LOCALAPPDATA%\com.zly.dramamanager` | `~/Library/Application Support/com.zly.dramamanager` |
| 工作区、成片、技能 | 用户自选目录 | 迁移后的新路径 |

```bash
mkdir -p "$HOME/Library/Application Support"
cp -R "/Volumes/备份/com.zly.dramamanager" "$HOME/Library/Application Support/"
```

注意事项：

- `drama-library.json` 里记录的是工作区**绝对路径**（数据库、任务与工作流记录同理）。迁移后路径变化时，打开管理器重新“连接工作区”，并逐项核对 AI 设置里的 Agent 路径与 `SKILL.md` 路径。
- 复制前先退出 Windows 端管理器；`daemon.json`、`slot-*.lock` 是运行时状态，可删除，管理器会重建。
- 不要同时让新旧两台机器操作同一台共享盘上的同一数据目录。

## 三、启动

开发版（源码 + 热更新）：

```bash
chmod +x 启动漫剧管理开发版.command desktop-drama-manager/build-mac.sh
./启动漫剧管理开发版.command                 # 等价于 node desktop-drama-manager/dev.mjs
```

也可以直接在终端运行，便于查看日志：

```bash
node desktop-drama-manager/dev.mjs --python "$(command -v python3)" --data-dir "$HOME/drama-test"
```

正式版：

```bash
./desktop-drama-manager/build-mac.sh          # 产出 .app 与 .dmg
open "$HOME/zly-drama-manager/desktop-drama-manager/tmp/target-build/release/bundle/macos/ZLY 漫剧管理.app"
```

ad-hoc 签名（`signingIdentity: "-"`）的本地构建首次打开会被 Gatekeeper 拦截，右键“打开”一次即可；若提示“已损坏”，执行：

```bash
xattr -dr com.apple.quarantine "/Applications/ZLY 漫剧管理.app"
```

## 四、制作与发布能力接通清单

1. **技能**：把 Windows 上的 `local-drama-workflow`、`workrally-shotlist-video` 及它们依赖的脚本整体拷到 mac，放到 `~/.codex/skills/`（或设置 `CODEX_HOME`）。技能里若含 `powershell.exe`、Windows 盘符路径或 Windows 专用工具调用，需按 mac 环境改写后再用。
2. **工作区工具**：工作区 `tools/新建剧集.ps1` 依赖 PowerShell 7；mac 上安装了 `pwsh` 后可直接复用同一脚本（只用 `New-Item`/`Copy-Item`/`[IO.Path]`，跨平台可用）。缺失时管理器会提示安装 PowerShell。
3. **AI 设置**：进入“AI 设置”，确认当前执行器程序路径（如 `/opt/homebrew/bin/codex`）、启动参数、`local-drama-workflow` 的 `SKILL.md` 路径与完全访问开关。
4. **发布通道**：管理器发布使用独立的专用 Chrome 配置（`~/Library/Application Support/com.zly.dramamanager/publish-chrome`）。首次在“发布”页点击“打开管理器 Chrome”，在弹出的窗口里登录抖音创作者中心，登录态会保留。macOS 首次启动该配置时系统可能弹出“Chrome Safe Storage”钥匙串授权，点“始终允许”即可；不要手动打开该配置的窗口（手动启动的 Chrome 没有调试端口，管理器无法接管）。
5. **成片与 FFmpeg**：内置 FFmpeg 由 `build-mac.sh` 从本机 `ffmpeg`/`ffprobe` 复制进应用包；开发版则使用 `PATH` 上的 `ffmpeg`（`brew install ffmpeg`）。

## 五、验收清单

在 macOS 上按顺序执行，全部通过才算“制作 + 发布”可用：

| 项目 | 命令 / 操作 | 期望 |
| --- | --- | --- |
| 后端单元测试 | `python3 -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` | 与 Windows 基线同数量通过（少数 Windows 专属用例按平台跳过） |
| 前端构建 | `pnpm --dir frontend build` | 测试、TypeScript 与生产构建通过 |
| Rust 编译 | `cd desktop-drama-manager/src-tauri && cargo build --release` | 无平台相关编译错误 |
| 开发版启动 | `./启动漫剧管理开发版.command` | 出现桌面窗口，标题带“（开发版）”，资料库可打开 |
| 数据目录 | 窗口内打开任意剧目并选片 | 写入 `~/Library/Application Support/com.zly.dramamanager`，`daemon.json` 指向同一目录 |
| 播放与导出 | 打开成片、导出一次 MP4 | 播放正常，导出文件非空且可播放 |
| 新建剧目 | 资料库 → 新建剧目 | 按工作区模板生成 `01_剧集项目/<剧名>`，无 PowerShell 时给出安装提示 |
| AI 设置 | 选择 Codex，读取模型列表 | 能连到本机 Agent，技能路径校验通过 |
| 制作回合 | 对测试集发起一次单镜返修或下载任务 | 任务进入执行态并在结束时如实返回结果 |
| 发布准备 | 发布页打开管理器 Chrome | Chrome 以独立配置启动，能登录抖音并加载创作者中心 |
| 发布回执 | 对已审成片执行一次发布 | 以本集工作流与 `creator_ui` 回执为准，失败时给出明确阶段 |

涉及真实平台的一次发布请使用测试集或你自己的账号，仓库测试不访问抖音。

## 六、已知差异与限制

- **未签名分发**：默认 ad-hoc 签名只适合本机使用。分发给他人需要在 Apple Developer 账号下配置 Developer ID 证书与公证（`bundle.macOS.signingIdentity`、`notarytool`）。
- **Apple Silicon 可执行权限**：`build-mac.sh` 会对 sidecar 与 `zly-edit` 做 ad-hoc 签名。若应用启动后本机剪辑服务立即退出（日志出现 `signal: 9` 或没有输出），先执行 `codesign --force --deep --sign - "/Applications/ZLY 漫剧管理.app"` 再打开；仍失败时在“终端”里直接运行 `.app/Contents/MacOS/zly-drama-manager` 查看真实报错。
- **外部技能未随仓库迁移**：技能内容不在本仓库，Windows 专用的工具调用（PowerShell 脚本、Windows 路径、原生窗口控制）需要按 mac 环境改写；管理器不会自动改写或分叉用户技能。
- **Chrome 前台策略**：Windows 上为规避“后台页冻结抖音封面生成”加的启动参数在 mac 上同样启用，但 mac 的窗口激活语义不同，首次发布请完整走一遍准备与封面读回。
- **旧数据目录**：`%LOCALAPPDATA%` 不复存在，`zly-edit` CLI 与后端在 mac 上统一解析 `~/Library/Application Support/com.zly.dramamanager`（可用 `ZLY_DRAMA_DATA_DIR` 覆盖）。
- **Intel 与 Apple Silicon**：`build-mac.sh` 使用当前工具链的 host 三元组，Intel 机器产出 `x86_64-apple-darwin`，Apple Silicon 产出 `aarch64-apple-darwin`。通用二进制需自行加 `--target universal-apple-darwin` 并安装对应 target。

## 七、回滚

本次适配只新增平台分支并按平台选择路径，不改协议、数据库结构和任务记录：

- 找回滚点：`git revert` 本次提交，Windows 行为与之前一致。
- 已迁移的数据目录可原样留在 mac；回退到 Windows 时把目录内容拷回 `%LOCALAPPDATA%\com.zly.dramamanager` 即可，无需转换。
- 若只回退打包配置，删除 `src-tauri/tauri.mac.conf.json` 并继续使用 `build.ps1` 即可，不影响开发版。
