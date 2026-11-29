# ZLY 漫剧管理

基于本机剪辑引擎的独立桌面应用（Windows / macOS）。项目只保留漫剧管理器及其剪辑依赖；数据库、签名密钥和 WebView 配置使用本管理器的独立目录。

## 使用

安装 `tmp/target-build/release/bundle/nsis/ZLY 漫剧管理_1.0.2_x64-setup.exe`，或在本源码工作树双击根目录的 `启动漫剧管理.bat`。应用数据位于 `%LOCALAPPDATA%/com.zly.dramamanager`，默认导出位于用户视频目录的 `ZLY 漫剧管理`。

1. 连接含 `01_剧集项目` 的工作区，或含 `02_分集制作` 的单剧目录；无需搬迁或上传文件。
2. 打开剧目和集数，阅读剧本，查看分镜、提示词、图片、成片及工作流。文档默认显示数值版本最高的文件；JSON 默认显示语义化关键信息，可切换原文，记录状态不代表内容已获验收。
3. 分镜页按镜头查看各版本和 take，播放原片，查看生成记录和资产 ID；每个镜头选择一条，记录理由。
4. 点击“用选片进入剪辑”。在独立工程库内创建时间线；相同选片复用原工程，不覆盖手工修改。已有素材缺失或 SHA-256 改变时要求重新核对。
5. 点击“AI 制作”，指定后期版本，选择制作到待发布或制作并发布。不同剧目、不同集数可并行制作，同一集互斥；制作完成后按账号自动排队，共用日常 Chrome 的发布依次执行。任务页显示队列位置、等待原因、中断和需要处理的步骤，可取消排队或继续原 Codex 会话。
6. 单镜不满意时，在“分镜选片”选择源片，点击“返修这个镜头”，直接描述表演、对白、构图或运镜需要怎样调整。AI 只生成这一镜的新原片版本；任务中保存镜号、源版本/take 和原始要求。完成后点“返回分镜选片”定位新版本，比较后再采用；不会自动替换现有选片或剪辑，也不执行整集制作、发布和清理。
7. 单集定时发布可用详情顶部按钮或集数右键／更多菜单；多集点击“批量排期”后勾选，支持 Shift 连选和搜索结果全选，每批最多 100 集，底部固定显示数量和“定时发布”。选择各集已有成片的后期版本与北京时间；也可按首集时间和分钟间隔批量填入。缺封面也可以预约：预约后自动补齐缺失方向，已有合格图片直接复用，补齐后等待时间并继续原会话发布；首次准备失败自动恢复一轮，仍失败则保留原因并暂停。保持管理器运行、电脑唤醒和日常 Chrome 登录，准备或上传可能推迟实际发布。在“定时发布”页可改期、取消或重新预约；重启时已过期或运行中迟到超过 5 分钟的预约不补发，需重新排期，未来预约保留。

扫描不修改剧目。选片写入对应集数 `06_后期工程/选片/<集号>_选片.json`，使用 revision 乐观锁和素材 SHA-256；不会改写已有生成、工作流或发布记录。已清理媒体保留来源与清理状态，管理端不自动恢复、重生成或上传。

新剧目调用所选多剧工作区既有的 `tools/新建剧集.ps1`，拒绝同名覆盖。单剧模式不提供跨剧创建。

## AI 执行器

AI 设置可选择 Codex、Qoder CLI、CodeBuddy Code（腾讯 CLI）或自定义 ACP Agent。自动查找本机程序和 `$CODEX_HOME/skills/local-drama-workflow/SKILL.md`，也可分别设置各 Agent 的完整程序路径、参数和模型。Qoder / CodeBuddy 默认参数为 `--acp`，自定义 Agent 按其文档填写；Windows 支持 `.exe` / `.cmd`。先在对应工具完成登录并配置制作所需的 MCP。模型留空沿用当前 Agent 配置，不在本应用保存 API Key 或 Cookie。

Codex 继续使用 App Server；其他入口使用 ACP v1，会话恢复、模型切换均检查 Agent 能力。设置中的刷新模型按钮对 ACP 只做握手，不创建任务会话或调用模型；模型状态在实际会话建立后读取。ACP 沙箱由 Agent 管理，管理器不宣称提供 Codex 的目录／网络隔离。发布必须支持原会话恢复；ACP 会话保留，不执行 Codex 会话删除。WorkBuddy 桌面版的 MCP 连接器用于其调用外部工具，目前尚未核实本管理器可反向控制该桌面版的兼容入口；腾讯 CLI 入口特指 CodeBuddy Code。

单镜头返修直接调用 `workrally-shotlist-video`，优先查找配置的工作流技能同级目录，其次查找 `$CODEX_HOME/skills/`。返修和整集制作共用任务执行器，同剧同集互斥，其他集数可并行。源片已清理时需有生成记录中的资产 ID 才可开始；执行时先核对真实来源，无法恢复则明确等待处理。返修版本自动递增，原素材及生成记录保留；本次只授权所选镜头的原片交付。

制作并发布任务先制作到待发布，再由队列自动继续原 Codex 会话发布。 原版本若已由工作流和成片保留记录明确替代，核验新成片、双版封面、账号及哈希后自动衔接当前采用版，保留原任务和会话；旧版质检记录保留。有原发布现场或定时快照时不自动换版。验证码、提交结果不明或缺少真实核验时保留原现场，后续发布等待；已有冷却到期自动继续，不改变本剧已保存的冷却授权。取消排队保留制作结果，应用重启后需点击“继续原会话”，不会自动重传。

使用本机 `codex app-server` 的双向 stdio 协议，记录会话 ID、结构化结果与任务日志。1.0.2 默认开启「完全访问」：任务使用 `danger-full-access`，文件、命令和网络访问已获预授权，普通网站访问/上传/下载许可自动回复，不再反复点击。AI 设置中可关闭，恢复只把本剧目录与工程库加入可写范围的 `workspace-write/on-request` 和逐项确认。新任务或继续原会话时应用设置，正在运行的回合不会被隐式重启。

完全访问不改变所选剧目、集数、版本和任务终点。不自动回答创作问题、含字段表单、登录或验证码，不采集密码；只通过现有许可协议回复，不更改全局网站策略或绕过平台验证。未知请求仍显示任务内卡片，未回复不会被当作拒绝。管理器记录自动许可的事实，不冒充人工点击，不把许可视为作品已发布。

自动浏览器许可同时兼容 `Allow access …` 与 `Allow Browser use to access …`（上传、下载同样兼容）。2026-10-27 修复了后一句式仍弹出卡片的遗漏；开发版后端热重载后生效，正式安装版需要包含该修复的新构建。

2026-11-03 补充支持 `cua_repl` 的明确 Chrome 应用访问空表单 `Allow Codex to use Google Chrome?`；完全访问开启时由管理器自动记录并回复。含填写项、其他应用、登录或验证码及未知请求仍按原规则处理。

续跑使用 `thread/resume` 继续原 session，覆盖旧 `exec` 的只读运行策略，不新建制作/发布任务。1.0.0 的“用户拒绝授权”记录保留；这类非交互失败不证明用户点击过拒绝。已有实际网站拒绝仍需通过正常授权处理，客户端不绕过。授权连接中断时原请求失效，旧按钮返回冲突，不能重放。

同一持久会话同时只能有一个写入连接。原 Codex 会话暂被占用时，管理器自动重连 5 次，任务页显示“自动恢复中”，可随时停止。发布阶段持续占用且原回合已确认结束时，自动核对归属与本版交付，从该回合历史恢复一次发布连接，在管理器内继续同一任务；来源 ID、原会话与发布记录保留。暂停任务的“继续发布”位于状态卡旁，说明可留空；人工登记放在辅助菜单。若原会话已归档，仍核对身份后自动解除归档。原会话活跃、账号／文件冲突或响应不明时在本程序显示原因，不重复创建或提交执行回合；应用重启不自动重放。管理器自身连接收尾期间继续禁止抢跑。

剪辑调用明确指定本包内 `zly-edit.exe` 与本管理端 data-dir，避免写入旧剪辑工具工程库。原 skill 不做复制或分叉，也未修改 Codex / WorkBuddy 两端技能。协议说明参考 [Codex App Server](https://learn.chatgpt.com/docs/app-server)。

一键流程依赖 Codex 中真实可用的 WorkRally、图片生成与日常 Chrome 工具。缺少工具、权限、登录或验证码时停止在明确状态。AI 回合结束不等于发布成功；以本集实际工作流和 creator_ui 发布回执为准。首次交付完成模型响应及工具发现检查，没有对生产剧集实际生成或发布。

## 开发与构建

双击根目录 `启动漫剧管理开发版.bat`（等价于 `npm --prefix desktop-drama-manager run dev`）。脚本启动源码后端、Vite 和真实 Tauri 桌面窗口；不执行 Vite 生产构建、PyInstaller 或 NSIS。需要 Node 20+、Rust MSVC / C++ Build Tools、WebView2 和已安装后端依赖的 Python 3.10+。首次准备依赖：`pnpm --dir frontend install`、`npm --prefix desktop-drama-manager ci`、`python -m pip install -r backend/requirements-dev.txt`。仅运行或打包后端可安装 `backend/requirements.txt`。

macOS 双击 `启动漫剧管理开发版.command`（同一个 `dev.mjs`，参数一致），需要 Node 20+、Xcode Command Line Tools、Rust 以及 `PATH` 上的 Python 3.10+ 和 FFmpeg（`brew install python@3.12 ffmpeg`）。首次克隆后对脚本执行 `chmod +x 启动漫剧管理开发版.command desktop-drama-manager/build-mac.sh`；完整迁移、外部技能与验收步骤见 [macOS 迁移与验收指南](../docs/MACOS.md)。

开发启动会增量编译 `zly-edit`，并在核验版本和数据目录后连接同一源码后端，不依赖旧的打包后端。源码服务安全重载后下次 CLI 调用自动刷新进程信息；同步失败时打印原因与日志，不强行关闭其他引擎。正式安装版仍使用打包资源。

| 修改内容 | 开发版生效方式 |
| --- | --- |
| `frontend/src` 中的 React / TypeScript / CSS | 保存后由 Vite 热更新，必要时自动刷新 |
| `backend` 中的 Python | 安全监督器在任务空闲后自动重载（Windows 走 taskkill，macOS 走 SIGTERM/SIGKILL）；AI 执行、等待回复、排队、转写或导出期间延后，测试文件不触发重载；修改监督器本身后需重新打开开发版 |
| `src-tauri` 中的 Rust / Tauri 配置 | Tauri 自动增量编译并重启桌面壳 |
| 交付其他电脑、更新正式安装版 | 执行下方 `build.ps1`，重新生成安装包 |

首次启动开发版仍需编译一次 Rust 桌面壳，随后缓存保存在 `desktop-drama-manager/tmp/target-build`。前端默认 5178、后端默认 7868，只绑定 `127.0.0.1`；端口被占用时自动尝试后续空闲端口，并同步更新代理和桌面地址，不复用可能过期的测试服务。默认沿用 `%LOCALAPPDATA%/com.zly.dramamanager`（macOS 为 `~/Library/Application Support/com.zly.dramamanager`），请勿让开发版与正式版同时操作同一数据目录。关闭桌面窗口或启动控制台按 Ctrl+C 会清理本次启动的进程树，源码服务日志保存在忽略的 `desktop-drama-manager/tmp/dev-logs`。

可选参数：`启动漫剧管理开发版.bat --python "E:\anaconda3\python.exe" --data-dir "D:\测试数据" --api-port 17868 --ui-port 15178`；macOS 使用 `./启动漫剧管理开发版.command --python "$(command -v python3)" --data-dir "$HOME/drama-test"`。也可设置 `ZLY_DRAMA_PYTHON`、`ZLY_DRAMA_DATA_DIR`、`ZLY_NODE20_DIR`；显式指定的端口被占用时会报错。Python 未指定时依次检查桌面构建虚拟环境、根目录 `.venv`、PATH 上所有 `python`/`python3`（Windows 还有 `py` 启动器），逐个验证后端依赖与 3.10+ 版本；全部不可用时报错会列出每个解释器的失败原因。`--no-watch` 只关闭 Rust 监听，用于验证单次窗口启停；前后端热更新仍保留。

开发配置 `src-tauri/tauri.dev.conf.json` 禁用 sidecar / 安装资源校验；桌面壳在 debug + devUrl 模式直接打开 Vite，窗口标题标注「开发版」。正式版仍启动随机回环端口的打包后端。手动运行前后端时仍可使用：

- API：`python -X utf8 -B backend/drama_main.py --data-dir <独立测试目录> --port 7868`
- UI：`pnpm --dir frontend dev:drama`（5178，代理至 7868）。默认只验证桌面。
- 构建前端：`pnpm --dir frontend build`（包含测试；`build:drama` 跳过测试，仍进行类型检查和产物清理）。默认 `dev` / `build` / `preview` 都指向漫剧页。
- 新模块测试：在 `backend` 中运行 `python -X utf8 -B -m unittest discover -s tests -p test_drama_library.py -q`（需要 httpx）。
- 单镜返修回归：在 `backend` 中运行 `python -X utf8 -B -m unittest discover -s tests -p test_drama_shot_revision.py -q`，覆盖来源/目录校验、版本保留、API 冲突、技能挂载和真实 stdio 原会话续跑（本地夹具）。
- 并发与队列回归：根目录运行 `python -X utf8 -B -m unittest backend.tests.test_drama_concurrency -q`；真实 stdio 夹具验证并行制作、同集互斥、队列自动续跑、取消、冷却与发布现场保护，不访问模型或抖音。`serve_drama_publication_ui.py --port 7881` 配合 API 7881/UI 5188 的 Vite 页验证桌面双主题；使用 `tmp/publication-queue-ui/` 独立数据。
- 剪辑回归：根目录运行 `python -X utf8 -B -m unittest backend.tests.test_standalone_smart_edit -q`。
- 真实本地权限探针：`python -X utf8 -B backend/tests/probe_codex_permissions.py --with-mcp`，验证完全访问下的两处 JSON 写入与本机模拟上传许可往返，不访问浏览器、抖音或制作/发布接口；加 `--restricted` 可验证原工作区模式（不与 `--with-mcp` 同用）。
- 授权 UI 夹具：`python -X utf8 -B backend/tests/serve_drama_approval_ui.py`，7871 上使用本机协议进程展示等待/回复流程，不连接真实模型或网站。
- 返修 UI 夹具：`python -X utf8 -B backend/tests/serve_drama_revision_ui.py` + `pnpm --dir frontend dev:drama`，5178/7868 使用独立 `tmp/shot-revision-ui` 资料和协议夹具；明确回复测试请求后交付标记为模拟的新候选，可验证返回本镜与采用，绝不连接真实模型或平台。
- Windows 包：`powershell -NoProfile -ExecutionPolicy Bypass -File desktop-drama-manager/build.ps1 -NodeDir <Node20目录> -BuildPython <已有构建环境python> -FfmpegDir <FFmpeg与许可证目录> -TargetDir tmp/target-build`。
- macOS 包：`./desktop-drama-manager/build-mac.sh [--python /path/to/python3] [--ffmpeg-dir /path/to/bin] [--target-dir tmp/target-build] [--skip-frontend]`，产出 `tmp/target-build/release/bundle/macos/ZLY 漫剧管理.app` 与 `.dmg`（ad-hoc 签名）。

首次使用新的构建环境可省略 `-BuildPython`，用 `-PythonExe` 指定 Python 3.10。普通安装用户无需另装 Python / Node / FFmpeg；AI 工作流仍需要本机 Codex 与现有技能环境。安装包含本地引擎、CLI、FFmpeg/FFprobe；所有应用服务只监听随机回环端口。macOS 构建脚本会自动从 `PATH` 复制 `ffmpeg`/`ffprobe`（或用 `--ffmpeg-dir` 指定），并按当前 host 三元组生成 `binaries/zly-edit-<target>`。

验证覆盖目录/版本解析、缺失与清理状态、越界路径、选片冲突/哈希、真实视频导入与复用、Range 视频读取、跨站限制、Codex 任务保存/会话恢复，以及既有剪辑回归。真实抖音完整发布须按用户明确指定的集数执行验收。

## 2026-10-30 成片审看后发布

每集“成片”页看完指定版本后点击“标记已审”，确认“已审看”与审看时间，再点击“AI 发布”。已有该版制作任务继续原会话；AI 只准备必要封面与文案并排队发布该成片。标记不会启动 AI、解除暂停或直接发布；重新导出、换版或成片文件变化后需重新审看。2026-10-31 起，AI 质检阻断与待修订状态可由人工标记放行，原意见保留，随后一键发布无需再次确认。已提交／发布、已替代、文件异常和同集任务占用仍需核对原记录。开发版后端空闲并安全重载后生效，正式安装版需重新构建；协议、验证与回滚见主 README 和架构快照。

## 2026-11-17 macOS 启动与打包

Mac 与 Windows 共用同一个 `dev.mjs`：双击根目录 `启动漫剧管理开发版.command` 或运行 `node desktop-drama-manager/dev.mjs`，启动器会按平台探测 `python3`/`python`、`.venv-build/bin` 与 `ffmpeg`，数据目录默认 `~/Library/Application Support/com.zly.dramamanager`。打包用 `./desktop-drama-manager/build-mac.sh`（可选 `--python`、`--ffmpeg-dir`、`--target-dir`、`--skip-frontend`），它会构建 PyInstaller sidecar、把 `zly-edit` 复制成 `binaries/zly-edit-<host-triple>`，再用 `src-tauri/tauri.mac.conf.json` 产出 `.app` 与 ad-hoc 签名的 `.dmg`。Windows 的 `build.ps1` 与 `tauri.conf.json` 保持不变。macOS 首次打开未公证的构建需右键“打开”或执行 `xattr -dr com.apple.quarantine`；完整迁移、外部技能与验收见 [docs/MACOS.md](../docs/MACOS.md)。
