# ZLY 本地漫剧管理器架构快照

更新时间：2026-11-29

## 当前基线

本仓库是独立的本地漫剧管理器（Windows 与 macOS 桌面壳）。仅提供剧目资料库、文档与媒体预览、分镜选片、单镜返修、多 Agent 工作流任务及内置剪辑；生成与发布由本机已有技能和工具完成。

| 层级 | 入口与职责 |
| --- | --- |
| 桌面壳 | `desktop-drama-manager/src-tauri`：Tauri 窗口、原生路径选择、sidecar 生命周期与 `zly-edit` CLI；Windows 出 NSIS，macOS 出 `.app`/`.dmg` |
| 开发启动 | 根目录开发 bat / `.command` → `desktop-drama-manager/dev.mjs`：源码 Python、Vite、Tauri 统一启停与端口回退 |
| 前端管理器 | `frontend/drama.html` → `src/drama/main.tsx` / `App.tsx`：资料库、分镜、AI 任务与设置 |
| 前端剪辑 | `frontend/src/standalone`、`standalone/smart-edit`：工程列表、时间线、预览、属性、字幕与导出 |
| API 入口 | `backend/drama_main.py`：启动参数、数据目录、日志与 FastAPI |
| 漫剧业务 | `backend/app/drama`：目录解析、版本/take、选片 revision/哈希、单镜返修、Codex App Server 与 ACP Agent。路由按域拆在 `routes_{library,tasks,publish,settings}.py`（`api.py` 只保留壳与中间件），共享助手在 `library_shared.py`，删除/清理在 `deletion.py`，任务提示词在 `runner_prompts.py`，抖音管理器发布链路在 `browser_channel/` 包（connection/copywriting/upload_driver/cover/verification/flows） |
| 剪辑业务 | `backend/app/standalone`、`director_assistant` 中的 editing/repository/transcription、`media_studio` 中的 smart-edit：本地时间线、转写、导出 |
| 本地基础设施 | `config.py`、`db.py`、`storage.py`、`credentials.py`、`local_media.py`：SQLite、Fernet、签名媒体地址与路径权限 |

开发端口默认前端 `127.0.0.1:5178`、后端 `127.0.0.1:7868`，占用时启动器自动选择空闲端口并同步代理/Tauri 地址。正式包使用随机回环端口。前端构建输出 `frontend/drama-dist`，由 PyInstaller 放入 sidecar 的 `web/`；桌面壳的 `ui/` 只承载加载页。

应用数据在 Windows 位于 `%LOCALAPPDATA%/com.zly.dramamanager`，在 macOS 位于 `~/Library/Application Support/com.zly.dramamanager`（Linux 使用 `$XDG_DATA_HOME`），由 `backend/app/platform_paths.py` 统一解析，桌面壳 `daemon.rs` 与 `zly-edit` CLI 使用同一规则；SQLite 文件继续使用 `smart-edit.db`。剧目文件保留在用户所选原目录，扫描只读，选片写入集数内的 `06_后期工程/选片/`。默认导出位于用户视频目录的「ZLY 漫剧管理」。测试使用独立临时 data-dir。

## 本地协议与保护边界

- `/api/drama`：工作区连接、剧目/分集/文档/分镜、选片、剪辑导入、AI 设置与任务。目录越界、revision 冲突和媒体哈希校验保留。
- `/api/standalone`：本机剪辑工程、环境/转写设置、文字预检等；`/api/projects/{id}/smart-edit`：时间线、素材引用、转写、字幕动作和导出。保留原 CLI/技能兼容协议。
- `/api/local-media/{token}`：签名本机素材预览，支持 Range 读取；只读，不接受普通未签名文件路径。
- `/api/health` 中 `app` 的「ZLY 智能剪辑」值是既有工作流兼容标识，`product` 标识漫剧管理器；`pid` / `parent_pid` 确认源码子进程归属，`active_work` 汇总 AI 工作线程/连接、转写和导出活动，供监督器延后重载。
- Codex 任务默认 thread/resume，保留执行权限快照与审批请求；发布阶段原会话持续占用且原回合已完成时，可按下述“发布连接恢复”协议从历史恢复一次连接。AI 结束回合不等于生成或发布成功，仍核对实际工作流/平台回执。单镜返修不自动替换选片。
- 当前源码不提供旧工作台、导演台、账号后台、ComfyUI、GRS、七牛云、MySQL、TTS 旁路或服务器部署入口。保留的 `director_assistant` / `media_studio` 名称仅是本地剪辑模块路径，避免破坏既有调用。

## 2026-11-29：全量性能与并发优化、按域拆分巨型模块

- 原因：大库与长任务下的实测瓶颈——任务事件每次轮询整读 `events.jsonl`、全局 `JSON_LOCK` 串行所有 JSON IO、5 处独立 `setInterval` 叠加轮询且隐藏窗口照跑、1.79MB 单 chunk 打包（剪辑器静态并入主包）、codex 子进程卡死时可持 `runner.lock` 永久阻塞全部任务端点、AI 设置无并发保护，以及巨型模块（`browser_channel.py` 2522 行、`api.py` 612 行闭包、`library.py` 1147 行、`SmartEditPane.tsx` 1240 行）难以维护。
- 后端性能：`read_json`/`atomic_json` 改 per-path 锁（`library_shared.py:path_lock`；跨文件读改写临界区仍走共享 `JSON_LOCK`，锁序恒为 JSON_LOCK→path_lock，无死锁）；`runner.events` 按字节 offset 增量读事件日志（文件截断自动重置、超 8MB 预算丢弃最旧行并保持 `after` 游标对齐）；SQLite 连接启用 WAL。`digest()` 有意不加 (mtime, size) 缓存——审看流依赖「同样 stat 下的内容篡改也可检出」的防篡改语义（`test_drama_final_review` 锁定该行为），缓存会弱化素材哈希校验，故保留每次全量哈希；同理任务列表不做 mtime 缓存（Windows mtime 粒度存在同刻度竞态，task.json 都是小文件）。
- 后端健壮性：`codex_client.py` 的 `JsonRpcClient.send` 管道写改为带超时的独立写线程（默认 10 秒，超时标记断连并抛 RuntimeError），`wait()` 支持可选超时（默认不设，不打断长任务）；`runner` 三处管道写入（`reply_request`、`_on_request` 完全访问自动授权）移出 `runner.lock`，先持锁校验/登记、锁外写管道、再持锁落状态（任务已结束时跳过状态覆写）；`PUT /ai/settings` 与 `PUT /ai/cover-image` 新增可选 `expectedRevision`（`GET /ai/settings` 返回 `revision`，来源为配置文件 (mtime,size)），不匹配返回 409，旧客户端不带该字段行为不变；新增 `backend/app/api_errors.py` 统一 drama 与 standalone 的异常映射（`FileExistsError`→409、`ValueError/OSError`→400，新增 `KeyError/TypeError`→400 语义化，不再裸 500）；本机 Origin/Host 白名单移除测试残留 `testserver`（测试的 `TestClient` 统一 `base_url='http://127.0.0.1'`）。
- 模块拆分（零行为变化）：`api.py` 612 行 → 57 行壳 + `routes_{library,tasks,publish,settings}.py` 四域（71 条路由与请求模型逐字迁移，路由清单脚本比对前后一致）；`library.py` 拆出 `library_shared.py`（模块级助手与常量，`from .library import X` 的既有导入靠 re-export 保持可用）与 `deletion.py`（删除/清理 `LibraryDeletion` mixin）；`runner.py` 的任务提示词外置 `runner_prompts.py`（模板文本逐字一致，runner 保留同名薄包装供 scheduling 等 mixin 调用）；`browser_channel.py` 2522 行 → `browser_channel/` 包（`common/connection/copywriting/upload_driver/cover/verification/flows` 七个子模块按调用图分层无循环；`__init__` 用共享包命名空间重建函数克隆，保证测试 `patch.object(browser_channel, 'X')` 语义与拆分前一致，106 函数 + 4 类 + 24 常量经 AST 逐字节迁移）。前端同步拆分：App.tsx 抽出 `Topbar.tsx`（顶栏与面包屑）与 `ProjectGrid.tsx`（项目网格）；`SmartEditPane.tsx` 1240 行 → 832 行，素材/AI 字幕/导出/项目设置四面板独立成 `MediaPanel.tsx`/`AiSubtitlePanel.tsx`/`ExportPanel.tsx`/`SettingsPanel.tsx`；新增 `@testing-library/react 16.3.3`、`@testing-library/user-event 14.6.13`、`jsdom 31.0.1`（锁定版本）与 9 个 jsdom 交互用例（面包屑复制、方向键切集含边界与聚焦豁免、批量排期入口），现有静态渲染测试零改动。
- 前端性能：`EditorPage`/`ProjectListPage` 改 `React.lazy`（Suspense 兜底），`vite.drama.config.ts` 加 `manualChunks`（antd 系/vendor）——主 chunk 1787KB → 214KB（gzip 约 68KB），剪辑器 56KB 按需加载且其 CSS 不再进首屏；5 处 `setInterval` 换 `src/visibleInterval.ts`（页面隐藏暂停、恢复可见立即拉一次）；任务轮询在 `updatedAt` 未变化时不再触发全树重渲染；新增 `requestCache.ts`（30 秒 TTL、在途请求共享、出错不缓存）缓存 `/ai/settings` 与 `/projects/{id}/publish-options`，设置类 PUT 成功与成片增删后失效；`useAsyncAction.ts` 收敛布尔 busy 样板；`LazyVideo.tsx` 缩略图进入视口才挂载 `<video>`；Automation 事件列表保留最近 500 条；`EpisodeList` 勾选改 Set 判断；`--studio-accent` 主题变量补齐、媒体区硬编码色改 `--studio-*`。
- 同日界面增强：项目库面包屑末尾新增一键复制「剧名/集数」（复用 `CopyTextButton`）；剧目内按 ←/→ 方向键切换上/下一集（`EpisodeList.neighborEpisode` 纯函数 + App 全局监听，输入框/播放器/页签/弹层聚焦时不劫持），侧栏当前集自动滚入视野。
- 文件：`backend/app/{api_errors.py,db.py,drama/{api.py,routes_library.py,routes_tasks.py,routes_publish.py,routes_settings.py,library.py,library_shared.py,deletion.py,runner.py,runner_prompts.py,codex_client.py,browser_channel/}}`、`backend/tests/{test_codex_client_timeouts.py,test_library_cache.py,test_approvals_validation.py,test_library_pure_functions.py}`、`frontend/src/{visibleInterval.ts,index.css,drama/{App.tsx,Topbar.tsx,ProjectGrid.tsx,EpisodeList.tsx,Automation.tsx,Finals.tsx,Shots.tsx,ApprovalRequests.tsx,DownloadVideosModal.tsx,PhotoPost.tsx,api.ts,LazyVideo.tsx,requestCache.ts,useAsyncAction.ts,drama.css,vite.drama.config.ts}}`、`frontend/src/standalone/{EditorPage.tsx,ProjectListPage.tsx,SettingsModal.tsx,smart-edit/{SmartEditPane.tsx,MediaPanel.tsx,AiSubtitlePanel.tsx,ExportPanel.tsx,SettingsPanel.tsx,smart-edit.css}}`、交互测试 `frontend/src/drama/{Topbar.test.tsx,AppShell.test.tsx,EpisodeList.interactions.test.tsx}` 与 `frontend/package.json`（新测试依赖）。
- 兼容：所有路由路径、方法与响应不变；`expectedRevision`/`revision` 为可选新增字段；`api.py`、`library.py`、`browser_channel` 的既有导入路径经 re-export 或命名空间克隆保持可用；SQLite WAL 为库文件属性，首次连接自动启用，无数据迁移；不修改用户技能、全局 Codex 配置与素材。
- 验证：后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`（新增 4 个测试文件：管道超时、事件增量读、approvals 边界 43 例、library 纯函数 27 例）；前端 `pnpm --dir frontend build`（vitest + TypeScript + vite 构建，含 @testing-library 交互用例）；构建产物主 chunk 约 214KB 达成 <800KB 目标；路由清单、browser_channel 符号集与提示词文本均有逐字比对脚本核验。
- 回滚：各批次相互独立可单独还原（按上述文件清单逐模块回退后重建）；API 新增字段为可选，旧前端调用方式不受拆分影响；`browser_channel/` 包回滚时恢复原单文件即可；已产生的任务、发布记录、素材与回执不受影响，不借回滚清理用户数据。开发版安全重载生效，正式安装版需重新构建。

## 2026-10-27：已有原片下载入口

- 原因：原片缺失或已清理时只能查看来源，缺少将平台已有视频保存到本地的操作。每集顶部新增“下载片子到本地”，支持全部/指定原片版本；分镜检视器支持按当前 assetId 单条补下载，采用现有 Ant Design 弹窗和根级双主题。
- API：新增 `POST /api/drama/projects/{project_id}/episodes/{episode}/download`，请求 `version=all|vNNN`（默认 all）和可选 `fileId`。单条由服务端重新核对本集素材及真实资产 ID；批量可按本集方案与平台结果只读发现。视频目录、提示词、来源记录均校验本集边界，沿用同集互斥、跨集并行、本机 Origin、完全访问及原 session 续跑协议。
- 同日修复：前端 HMR 已更新、后台仍因发布排队延后安全重载时，旧后端对新下载路由返回 405。`/ai/settings` 新增只读 `downloadSupported=true`，前端缺少该标识时查询 `/api/health.active_work`，禁用提交并明确提示等待更新或重新打开开发版；每 5 秒复查，重载后自动启用。接口支持与 `shotReady` 程序/技能就绪分开判断，404/405 按 HTTP 状态归类，不再直接显示英文 Method Not Allowed。旧任务、排队与原 session 不因界面更新而停止。
- 任务：新增 `target=download`、`download.scope/items` 来源快照，version 保留原片版本或 all，不创建返修版本；直接挂载既有 `workrally-shotlist-video`，只查询/下载已有成功结果。禁止新生成、场次修改、剪辑、封面、发布和历史清理；按原版本落盘并新增补下载记录，保留选片、旧文件与清理回执。模型返回 completed 后重新扫描，检查登记原片/资产、非空文件与 SHA-256 交付证据，缺项/哈希异常转 blocked，不以回合结束冒充下载完成。视频流/尺寸/时长及原始字节数由技能既有下载脚本核验。
- 文件：`backend/app/drama/{api.py,runner.py}`、`frontend/src/drama/{App.tsx,Shots.tsx,DownloadVideosModal.tsx,Automation.tsx,api.ts,api.test.ts}`、`backend/tests/{test_drama_download.py,serve_drama_download_ui.py}`、任务展示测试及三份主文档。无数据库迁移，不改用户技能、全局 Codex 配置、原素材格式或已有 API。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`。下载回归覆盖版本/单条范围、跨集拒绝、同集互斥、交付哈希、原会话 stdio 续跑与 API；UI 使用 `serve_drama_download_ui.py --port 17872` 和 API 17872/UI 5189 的 Vite 开发页、独立 `tmp/download-ui-*` 数据检查双主题及返回选片，不连接真实平台。
- 更新回归：UI 夹具支持 `--defer-download`，起初模拟旧后端（无支持标识和下载路由，health 为忙碌），在本次夹具目录创建 `enable-download` 后模拟更新完成；验证保持弹窗时从等待变为可下载、失败时不提交任务。前端 API 测试覆盖旧/新/断线后端、程序未配置与 405 状态；不通过停止生产发布来测试更新。
- 回滚：先停止本次下载并等待连接收尾，按上述文件还原本功能及重新构建；保留下载任务、原 session、生成记录、素材与数据库。旧代码忽略新增下载字段，不删除资料。正式安装版需另行构建安装包才包含本变更。

## 2026-10-27：开发重载保护活动任务

- 原因：开发监督器保存 Python 后立即重启，导致原会话已继续却再次显示“应用曾中断”。
- 实现：`backend/dev_reloader.py` 排除测试文件；保留待重载事件，只有自身子进程 `/api/health` 明确返回 `active_work=false` 才重启。错误、超时或归属不明时继续等待；Windows Python 启动器的直接子进程通过 `parent_pid` 兼容。活动汇总沿用引擎与 runner，不从过期任务记录推断占用。
- 文件：监督器、`backend/app/standalone/api.py`、`backend/tests/test_dev_reloader.py`、`test_drama_full_access.py`、开发说明与三份主文档。健康字段为兼容新增，不变更任务和数据库格式；监督器代码升级需关闭并重新打开开发版一次。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`。真实临时 HTTP 子进程验证保存源码后忙碌期间 PID 不变，转为空闲后才重启；不调用真实生成或发布。
- 回滚：恢复监督器与健康字段实现并重新打开开发版，保留全部任务、会话及剧目文件。

## 2026-10-27：原会话写入占用与连接收尾

- 原因：Codex 桌面端可能在回合中断后仍持有同一持久会话的写入连接，管理器再次 `thread/resume` 返回 `already has an active writer`；本地上一回合已完成但连接尚未关闭时也可能发生抢跑。
- 行为：`codex_client.py` 将该 RPC 错误分类为 `CodexSessionBusyError`，runner 显示 `blocked` / “等待释放原会话”并保存 `sessionConflict`，不提交 `turn/start`、不 fork 或新建发布任务。旧版同类 failed 记录在加载时转为可恢复的 blocked。继续成功后清除占用标记，保留 sessionId；上次 result.json 仅在新回合被接收后才清空。
- 生命周期：已结束回合先通过 `thread/unsubscribe` 解除本连接订阅再关闭自己的进程；不会对其他占用者解除订阅。连接字典清理使用 finally 保证执行，本地连接尚在运行或收尾时，新任务/续跑返回 409，避免旧连接覆盖新连接。
- 恢复边界：不删除 Codex 写入锁，不停止整个 Codex 桌面端。已停止的会话可通过 Codex 客户端正常归档后恢复释放缓存连接；仍在执行的会话须先停止原执行。该行为保留所有会话/制作记录，不直接宣告发布成功。
- 文件：`backend/app/drama/{codex_client.py,runner.py}`、完整访问/单镜返修测试与 JSON-RPC 夹具、三份主文档、管理端说明。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`；回归覆盖占用时不提交新回合、结果保留、释放后原会话续跑、连接收尾禁止抢跑和旧记录恢复；在真实 Vite 桌面页面检查 warning 状态与恢复后的任务状态。
- 兼容与回滚：不改 API 路径、原 sessionId、数据库或业务素材格式，沿用已有 blocked 展示。可还原本节所列代码，保留所有任务与制作数据；不要通过删除锁文件回滚。

## 2026-10-27：仅保留本地漫剧管理器

- 原因：当前项目专用于本地漫剧管理，旧视频工作台、导演台、媒体生成供应商与服务器部署代码没有入口使用，并把不必要的云服务依赖带入本地剪辑引擎。
- 目录与文件：删除原 `desktop/`、`tools/`、`workflows/`、`sql/`、`mysql-init/`、Docker/服务器脚本、旧启动脚本及无关前后端模块/测试/文档。保留 `desktop-drama-manager/`、`frontend/src/drama/`、本地剪辑、主题与相应测试。剪辑前端由 `frontend/src/director2/smart-edit/` 迁入 `frontend/src/standalone/smart-edit/`。
- 后端解耦：`config.py`、`db.py`、`storage.py` 只管理本地配置、SQLite 与转写设置；`credentials.py` 保留原 Fernet 加密格式。`llm_client.py` / `llm_provider.py` 保留模型目录、转写和所需鉴权。剪辑服务不再导入 ProjectDetailService、ProjectService 或 QiniuService，不连接远程数据库，也不读取旧工作台的 env/云存储文档。
- 入口与构建：`drama_main.py` 内置原启动参数和日志配置，删除独立旧剪辑入口。开发监督器默认启动 `drama_main.py`、监听 `127.0.0.1:7868` 并监控 backend；前端默认 dev/build/preview 全部指向漫剧页，保留 `dev:drama` / `build:drama` 兼容别名。构建清理 `frontend/drama-dist` 后再写入产物；脚本直接调用 Node 入口，避免 Windows 中文目录的 CLI shim 编码问题。
- 兼容性：保留 `com.zly.dramamanager`、用户数据目录、原 SQLite 表名/字段、Fernet 密钥、选片格式、任务协议与已有会话。新数据库只建本地业务需要的表；打开已有数据库不删除历史表或已有记录。保留 `/api/drama`、`/api/standalone`、剪辑 API 和 `zly-edit` 协议；移除原本禁用的画面理解路由与不可用的七牛上传路由。未改动外部技能或用户原片目录。
- 验证命令：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`；`npm --prefix desktop-drama-manager run dev -- --help`。桌面页面在 Vite 开发服务器验证双主题、剧目/分集、选片与剪辑，不触发真实生成或发布。新增回归覆盖已有设置/密钥/工程保留、旧表保留、新库表范围和转写请求协议。
- 回滚方式：先关闭本次源码开发进程，按文件从清理前版本或系统临时目录 `zly-drama-cleanup-20261027-173432` 恢复所需源码与配置；该备份包含清理前未提交改动，`unused-files/` 保存移出的残留资源。不要整体重置用户工作区或删除应用数据。重新安装依赖并构建前端/桌面包即可恢复；现有数据库无需迁移。已有正式安装包仍运行其打包快照。

## 漫剧管理相关版本记录

以下记录说明清理前已实现的管理器功能；目录迁移以本页当前基线为准。

## 2026-10-27：漫剧管理源码桌面开发入口

- 原因：原 `启动漫剧管理.bat` 只运行 release 程序，前后端是打包快照，源码更新需要重复完整打包。
- 当前基线：新增根目录 `启动漫剧管理开发版.bat` 和 `desktop-drama-manager/dev.mjs`，统一启动源码 Python、Vite 与 `tauri dev`。`dev_reloader.py` 增加可选 `--entrypoint` / `--watch-dir`，默认工作台命令不变；管理端监听整个 backend 的 Python 变更并通过既有 Windows 安全监督器重启。前端 HMR，Rust 自动增量编译，不执行前端生产构建、PyInstaller 或 NSIS。
- 端口与资源：优先使用回环 5178 / 7868；占用时自动选后续空闲端口，显式指定端口时冲突报错。`ZLY_DRAMA_UI_PORT` / `ZLY_DRAMA_API_PORT` 仅控制 Vite 开发端口和代理；Tauri 合并 `tauri.dev.conf.json` 的 devUrl 与禁用打包资源配置。debug + devUrl 模式不启动或导航到打包 daemon，正式构建保持原路径。默认沿用管理端数据，也可用 `--data-dir` / `ZLY_DRAMA_DATA_DIR` 隔离；开发与正式版不要同时操作同一数据目录。关闭窗口 / Ctrl+C 只清理本启动器创建的进程树。
- 受影响文件：根目录开发 bat、`desktop-drama-manager/{dev.mjs,package.json,README.md}`、`src-tauri/{Cargo.toml,tauri.dev.conf.json,src/lib.rs}`、`backend/dev_reloader.py`、其既有测试、`frontend/vite.drama.config.ts` 与三份主文档。
- 兼容：不改数据库、任务格式或生产端口，不依赖重新安装；首次开发需编译桌面壳。Python 保存后仅在任务空闲时重载，等待回复和发布排队同样延后，`backend/tests` 不触发重载。监督器自身升级需重新打开开发版。依赖不自动安装。日志和编译缓存使用已忽略的 `desktop-drama-manager/tmp/`。
- 验证命令：`python -X utf8 -B -m unittest backend.tests.test_dev_reloader backend.tests.test_standalone_smart_edit -q`；在 backend 运行 `python -X utf8 -B -m unittest discover -s tests -p 'test_drama*.py' -q`；`pnpm --dir frontend build:drama`；通过开发 bat 打开真实桌面窗口，检查源码加载、端口占用回退、前后端更新及关闭清理。
- 回滚：关闭开发窗口，还原上述启动与开发配置改动，继续使用原正式版入口；保留用户数据和编译缓存，无需迁移数据库。

## 2026-10-27：漫剧管理 1.0.2 完全访问

- 原因：用户明确要求自动发布期间不再反复确认文件、命令、网络和普通上传许可。权限只配置在本管理器启动的 Codex 任务内，不修改全局 Codex、网站策略或技能文件。
- 同日修复：S01E07 v006 暴露浏览器访问许可实际使用 `Allow Browser use to access https://creator.douyin.com?`，原匹配漏掉 `Browser use to` 前缀。现在访问、上传、下载等许可兼容此前缀及大小写差异，仍要求空对象表单与网址，不代填任何输入。协议夹具覆盖连续 7 条操作许可及同会话续跑，真实 Codex 探针依次验证 Browser Use 访问与上传两条模拟许可。影响 `approvals.py`、完整访问测试与两套协议夹具、探针；无 API/配置迁移，验证和回滚沿用本节命令与完全访问开关。
- 执行：`GET/PUT /api/drama/ai/settings` 增加 `fullAccess`，未配置时默认 true；旧客户端未提交该字段时保留已保存设置。开启时 `thread/start|resume.sandbox=danger-full-access`、`turn/start.sandboxPolicy={type:dangerFullAccess}`，文件和网络不再受工作区沙箱限制。granular 审批关闭沙箱/规则询问并保留 MCP、权限和技能请求路由，避免 `never` 把 MCP 许可直接拒绝；管理器按预授权回复命令、文件和请求的权限子集，并自动允许带网址的空表单浏览器访问/上传/下载许可。关闭时恢复既有 workspace-write/on-request。
- 状态与交互：任务 `execution` 保存 fullAccess、实际 sandbox、approvalPolicy、networkAccess、writableRoots；全访问时 writableRoots 为空，表示无工作区限制。新任务保存权限快照，继续旧任务时采用当前 fullAccess 设置并保留 sessionId。普通问题、含字段表单、URL 登录和未知请求仍等待；敏感输入不采集，自动许可日志不冒充人工点击且不保存回复正文。正在运行的旧回合不会被设置变更隐式重启。
- 界面：AI 设置新增默认开启的「完全访问」开关，任务页按实际执行快照回显权限。完整访问不改变 review/publish/shot_revision 的任务终点；生成/发布与清理仍以真实记录核验，续跑先检查既有结果，禁止重复提交。
- 文件：`backend/app/drama/{api.py,runner.py,approvals.py}`、`frontend/src/drama/{Automation.tsx,api.ts}`、`backend/tests/test_drama_full_access.py`、协议/本机探针夹具、桌面 1.0.2 版本清单及三份主文档、管理端说明。
- 验证命令：在 backend 运行 `python -X utf8 -B -m unittest discover -s tests -p 'test_drama*.py' -q`；根目录运行 `python -X utf8 -B -m unittest backend.tests.test_standalone_smart_edit -q`、`pnpm --dir frontend build:drama`、`python -X utf8 -B backend/tests/probe_codex_permissions.py --with-mcp`。探针只写临时 JSON 并通过本机 MCP 模拟截图中的上传许可，不访问抖音或上传文件；桌面浅/暗主题检查设置与任务回显，构建 NSIS。
- 兼容与回滚：无需数据库、任务、素材或技能迁移；老任务和 sessionId 保留，缺少 fullAccess 的旧执行快照按逐项确认展示。在 AI 设置关闭完全访问并从原会话继续，可恢复原执行策略；回退 1.0.1 安装包也无需删除数据。

## 2026-10-27：本地漫剧管理单镜头自然语言返修

- 原因：分镜选片只能预览和采用已有 take，无法将针对某镜的自然语言意见绑定到真实返修任务。
- API：新增 `POST /api/drama/projects/{project_id}/episodes/{episode}/shots/{file_id}/revise`，请求只需 `instruction`（去空白后 1–12000 字）。后端重新扫描本集，核对原片、镜号和目录归属；本地缺失时须有真实资产 ID。无效输入返回 400/422，已有 AI 任务进行中返回 409，沿用本机 Origin 限制。
- 状态与执行：仍用独立 `ai-tasks/<id>/task.json` 与原 App Server 协议，新增 `target=shot_revision` 和 `shot` 来源快照（ID、镜号、源版本/take、路径、资产 ID、SHA-256、提示词、生成记录和可用状态）。输出版本按本集文档、媒体、工作流及历史任务的最高数值版本递增，失败/中断任务也占用版本。返修和整集任务按剧目与集数互斥，其他集数可并行，续跑保留镜头与原 session；权限采用上文 1.0.2 的管理器访问设置。
- 技能与交付：`/ai/settings` 增加只读 `shotSkillPath` / `shotReady`，优先在所配置工作流技能的同级目录发现 `workrally-shotlist-video`，其次从 CODEX_HOME 查找。返修回合直接挂载场次技能，绑定唯一目标镜及源片上下文，完整提示词和真实交付记录按镜号及新版本落盘，`outputs` 只含该镜。缺少来源、工具或权限时如实等待处理；不执行整集后期、发布或历史清理，不自动改选片。模型执行范围由明确任务合同约束，平台实际结果仍以真实生成/下载记录为准。
- 界面：分镜选片检视器新增「自然语言返修」入口和 Ant Design 弹窗，显示镜号、源版本/take 与返修输入；任务列表/详情显示镜号、源→新版本、原始要求。返回分镜选片时刷新资料并定位本镜的新版本（如已交付），沿用全局双主题；本地管理端为 5178/7868 开发入口，不修改导演台。
- 文件：`backend/app/drama/{api.py,runner.py}`、`frontend/src/drama/{Shots.tsx,ShotRevisionModal.tsx,Automation.tsx,App.tsx,api.ts,drama.css}`、`backend/tests/test_drama_shot_revision.py` 与三份主文档、管理端说明。
- 兼容：不迁移数据库，不改旧任务/选片/原素材结构；旧任务缺少 shot 字段时沿用整集任务展示，原会话和授权协议继续兼容。管理端设置表单无需新增用户输入项。
- 验证命令：在 `backend` 运行 `python -X utf8 -B -m unittest discover -s tests -p 'test_drama*.py' -q`；根目录运行 `python -X utf8 -B -m unittest backend.tests.test_standalone_smart_edit -q`、`pnpm --dir frontend build:drama`；使用本机协议夹具完成浅色/暗色桌面返修、任务等待/续跑与返回镜头检查，不提交生产生成或发布。
- 回滚：还原上述代码与文档即可，旧客户端忽略新增任务字段。关闭正在运行的返修任务后回滚；保留原会话、日志及已交付素材，不删除剧目文件。

## 2026-10-27：本地漫剧管理独立桌面分支

- 原因：将磁盘上的多剧制作目录组织为可视资料库，保留原有生产文件和技能协议，复用剪辑能力。
- 当前边界：`desktop-drama-manager` 为 Tauri 壳与 PyInstaller sidecar；`backend/drama_main.py` 在既有独立剪辑引擎上注册 `app/drama`，不注册平台登录、导演台或远程项目数据库。应用数据、凭据签名、WebView 槽位和 daemon 使用 `com.zly.dramamanager` / `ZLY_DRAMA_*`；导出目录独立。核心 `/api/health.app` 保留 `ZLY 智能剪辑` 协议值供既有技能校验，`product` 为新产品名。
- UI：`frontend/src/drama`，`drama.html` 与 `vite.drama.config.ts`，复用统一 Ant Design / StudioThemeProvider。开发 5178 / 7868；打包后为随机回环端口，不依赖开发服务。
- 数据：扫描标准目录，以路径稳定 ID 关联剧目、集数、文件与记录；不按 mtime 推断采用版。显式清理回执和普通缺失分开显示。选片保存在每集 `06_后期工程/选片`，按 revision 与 SHA-256 校验；相同输入复用独立剪辑工程，不覆盖已有时间线。
- AI（1.0.2）：`codex app-server` 双向 stdio；默认采用上文完全访问设置，关闭后使用本剧/工程库可写的 workspace-write、on-request。任务和事件位于独立应用数据目录 `ai-tasks`，制作按集互斥、跨集并行，发布使用下述持久队列，中断不自动重启。`waiting_for_input` 与排队工作线程保护未完成任务不被空闲关闭；交互原文仅在活连接内保留，通过 `/ai/tasks/<id>/requests` 展示，reply 端点只回应当前请求，失效/重复返回冲突。实际网站或受管理策略拒绝仍如实显示，不修改全局网站策略。调用技能时显式传本包 CLI 和独立 data-dir；不修改两端 skill。AI 任务完成、工作流质检和抖音发布成功分别记录，不根据模型文字伪造发布回执。
- 1.0.1 变更原因与验证：真实 S01E15 v005 暴露 `exec` 默认 read-only / never，且未接收网站授权交互。新增 `codex_client.py`、`approvals.py`、授权 GET/reply API 与 `ApprovalRequests.tsx`，旧 session 可继续，不自动重跑发布。测试覆盖真实 stdio 往返、未答等待、无效/过期回复、原权限子集与敏感输入限制；另以真实 Codex 验证本项目两个允许目录中的 JSON 写入。生产抖音站点未据此自动重试。
- 受影响文件：`backend/app/drama/*`、`backend/drama_main.py`、`backend/app/standalone/{api.py,bootstrap.py,__init__.py}`、`frontend/src/drama/*`、独立桌面构建与前端入口；从已有本机剪辑工作树带入相关引擎与时间线源码基线。
- 验证：`desktop-drama-manager/README.md` 中的管理端测试、既有剪辑回归、`build:drama` 与桌面打包；本机 Codex 只读响应和真实工具发现。生产剧集完整发布不属于本次验收，不做生成或上传副作用测试。
- 兼容与回滚：保留原 CLI/时间线 API。切回原分支并关闭/卸载新管理端即可回滚；不移除剧目文件、选片记录或应用数据。原工作树与原应用无需迁移。

## 2026-10-27：并行制作与发布队列

- 原因：全局单任务检查把不同剧目、不同集数全部拒绝，提示“按顺序执行”却未真正排队。改为按真实剧目目录与集号互斥，保护新建、续跑、单镜返修、排队、待核对发布与连接收尾；其他集数的独立 App Server 会话可并行。
- 执行：`target=publish` 分为 `phase=production/publication`。制作回合必须使用 `--stop-before-publish`，禁止操作抖音页面；只有结构化 `ready_to_publish` 才申请入队。管理器读取本集本版本原工作流，核对归属、质检阻断、成片/封面与真实账号，再结束制作连接并按队列 `thread/resume` 原 session。用户当前要求暂停发布时，制作回合可返回 completed 而不入队；旧 schema 在本轮请求中兼容新交接状态。
- 状态/API：任务新增 `queued_for_publish` 与可选 `phase`、`readyForPublication`、`publishQueue`，后者记录 account、order、queuedAt、state、attempted、notBefore、waitingFor；列表派生 position。state 为 queued/running/held/done/cancelled/paused。队列按制作完成后的入队顺序执行；同账号串行，并为共用日常 Chrome 的不同账号保留同一浏览器互斥。排队不占用 Codex 进程；工作线程纳入空闲关闭保护。原创建、停止、续跑与授权 API 路径保持。
- 恢复与保护：取消排队保留制作结果和原会话；续跑只重新入队，不重新制作。进入发布回合前再次核对版本、账号和冷却。已有 nextAllowedAt 自动等待，本剧已有用户授权停用冷却时继续尊重该设置，不改外部配置。验证码、结果不明、中断或“模型完成但无 creator_ui 核验”保留 held 发布现场，后续发布等待；已核验 published/reviewing/rejected 才释放。不因原会话被其他连接占用而启动替代会话。启动应用将运行/排队标为 interrupted，发布现场保留 held，原排队取消；用户继续原会话后才恢复，绝不在重启时自动上传。旧任务已有未核对发布记录时也恢复现场保护。
- 文件：`backend/app/drama/{runner.py,publication.py}`、`frontend/src/drama/{Automation.tsx,api.ts,Automation.test.tsx}`、`backend/tests/{test_drama_concurrency.py,test_drama_full_access.py,serve_drama_publication_ui.py,fixtures/codex_app_server.py}` 与三份主文档、桌面说明。数据库、素材/选片格式、原授权与完全访问设置不变，用户技能和全局 Codex 配置未修改。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`。隔离的真实 stdio 夹具覆盖双阶段、原会话与权限、同账号 FIFO、跨剧/集并行、同集竞争、取消/重入队、验证码等待、结果不明、冷却与重启恢复。Vite 桌面页面验证浅/暗主题、排队说明、取消及前一集完成后下一集自动继续；不调用真实模型、抖音或生产资料。
- 回滚：先取消本次排队并停止对应任务，等待连接收尾，再按文件还原以上变更并重新构建。保留全部任务/原 session、发布回执、制作文件与数据库；不删除外部锁或修改技能。旧安装包仍是其原打包快照。

## 2026-10-27：管理器自动补齐封面并衔接发布

- 原因：普通封面结果丢失被原会话的笼统防重复指令阻断，制作回合返回 needs_user 后没有控制器接管，用户不得不输入重试口令。
- 执行：publish 制作回合明确区分原片/发布防重复与封面恢复，新增结构化 retryable / cover_recovery。控制器兼容旧 needs_user/blocked + 精确 cover_recovery 阶段，先检查当前集有效横竖图片、成片记录、质检与发布保护，再持久化 `automation.coverRecovery` 的 attempts/state/orientations/lastError，结束旧连接并继续同一 session。每个任务最多自动恢复一轮，只允许缺失方向各一次；已有有效图片仅登记、不重做。恢复完返回 ready_to_publish 后沿用原队列、账号和真实核验，未恢复则保留原因，停止循环生成。
- 范围：review、单镜返修、登录/验证码和其他问题不自动回复；发布中、已发布/替代、质检阻断、路径越界或多张候选均不授予封面重试。用户明确暂停发布仍以本轮指令为准。空白续跑采用上述默认合同，不依赖手写补充说明。
- 文件：`backend/app/drama/{runner.py,publication.py}`、`backend/tests/test_drama_auto_recovery.py`、stdio 夹具、`frontend/src/drama/{Automation.tsx,Automation.test.tsx}` 与三份主文档。任务 JSON 只增加可选恢复记录，旧 schema 在请求时兼容新枚举；API 路径、数据库、技能和全局 Codex 配置不变。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`；真实本机 stdio 覆盖丢失竖版自动补齐→同会话发布、旧 needs_user 兼容、迟到图片不改写、次数持久化与越界/质检/已有提交保护，桌面检查空白续跑入口。测试不连接真实平台。
- 回滚：等待任务及连接收尾后还原上述代码，保留任务、恢复次数、素材和发布记录；旧代码忽略新增字段，不删除数据或外部会话锁。

## 2026-10-27：执行器模型目录与任务模型快照

- 原因：AI 发布只能在设置中手填模型名，无法选择当前 Codex 目录，也无法区分后续不同 agent 的模型命名空间。
- API：`GET /api/drama/ai/settings` 新增 `agentId`、`agents`、`modelSelectionSupported`；`POST /api/drama/ai/models` 接受可选 `agentId`、`codexExe`，只读获取 `{agentId, models:[{id,name,description,isDefault}]}`。可预览未保存的程序路径，不保存凭据或更改执行器配置。`model_catalog.py` 按 agent 分发独立目录加载器，目前仅注册 Codex；后续执行器同时需要接入目录和任务 transport。
- Codex：短期 stdio 连接依次 `initialize`、`initialized`、分页 `model/list`，使用 `model` 推理 ID，过滤隐藏条目、去重，检查重复游标，整体读取限时 25 秒，成功/失败均关闭连接。不创建会话、不启动推理回合、不读取认证文件。
- 任务：创建请求新增可选 `agentId/model`，省略沿用管理器设置，显式空模型沿用执行器配置；任务保存独立执行器/模型快照。`thread/start` / `thread/resume` 与 `turn/start` 传递所选模型，执行器返回实际默认模型后固定到任务，自动封面恢复和排队发布不受后续默认设置修改影响。续跑请求支持可选 `model`，省略或留空保留任务模型，切换模型仍使用原 sessionId。
- 界面：沿用 Ant Design Select / AutoComplete / Form，设置、制作发布抽屉与任务续跑共享执行器模型字段；支持搜索、刷新、手填自定义 ID，目录失败仍可手填。旧后端无支持标识时禁用新制作提交，提示等待安全更新，避免静默忽略模型参数。浅暗主题继承根级 Provider。
- 文件：`backend/app/drama/{model_catalog.py,api.py,runner.py}`、`frontend/src/drama/{AiModelFields.tsx,Automation.tsx,api.ts,Automation.test.tsx}`、`backend/tests/{test_drama_models.py,fixtures/codex_app_server.py}` 及三份主文档。
- 兼容：无数据库迁移；旧设置默认 `agentId=codex`，旧请求/任务继续有效，保留完全访问、授权、原会话续跑、同集互斥、跨集并行、发布核验、单镜返修和下载边界。不修改用户技能、全局 Codex 配置、素材或生产数据。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`；临时独立 data-dir 和 Vite 桌面双主题验证目录、模型覆盖、续跑、失败手填。协议夹具无模型调用和真实发布；本机目录仅作只读发现。
- 回滚：先停止本次执行并等待连接收尾，仅撤回上述文件中的本次模型变更及重建前端；保留新增字段、任务、原 session、全部剧目文件与应用数据库。旧代码忽略额外任务字段；不要整体回滚工作区的其他未提交改动。

## 2026-10-28：本机集数预约与抖音发布调度

- 原因与入口：支持勾选集数、按版本和北京时间预约。缺封面曾导致按钮不可用，现允许已完成成片且有明确账号的版本预约，缺图自动准备；PublicationSchedules 显示缺失方向、准备状态、时间和改期/取消。复用 Ant Design、StudioThemeProvider 和 dayjs 1.11.23，不改变入口、端口或数据目录。
- 调度：PublishScheduleMixin 通过原 FastAPI lifespan 启停单一调度线程。缺图预约在到点前启动 cover_preparation，复用原 _prepare_cover_recovery / _run_turn 和技能，只处理缺图及登记；完成后关闭连接、保留 session，回到 scheduled_for_publish，不提前入发布队列。时间到后继续原 session、按原 order 和 Chrome 互斥发布；其他集数可并行准备，未来已就绪预约不占模型或浏览器。活动准备计入原 workers/clients，保护安全重载。
- 许可范围：成片固定，允许查询已有生图任务、复用迟到图片、生成缺失横竖版封面和补齐空文案；禁止原片生成、重剪、转写、新版本与提前发布。首轮失败仅对精确 retryable / cover_recovery 自动恢复一轮，每轮缺失方向各一次；使用持久 automation.coverRecovery 次数，已有合格图不重做。仍失败保留原因；用户明确暂停返回 completed 时不恢复预约。
- 快照：schedule_snapshot(allow_missing_covers=True) 校验已验收成片和账号，允许 edited/ready_for_review/ready_to_publish/deferred 的缺图版本；cover_candidates 复用有效存档，包括未登记图片。成片路径限定本集制作目录或 `03_交付成片/<集号>/`。已有文件哈希、账号、制作内容指纹与非空发布文案固定，准备只接受封面登记、空文案补齐、版本暂存标记与就绪状态变化。每轮固定新成功图片，完成后保存完整工作流/交付哈希；拒绝已发布/待核对/质检阻断/越界/跨集/哈希冲突，首次取得发布资格前再验证。
- 数据与恢复：沿用 `<data-dir>/ai-tasks/<id>/task.json`；schedule 增加 autoCovers / needsCoverPreparation / preparedAt，snapshot 增加 missingCovers / needsCoverPreparation / preparationFingerprint / publishingText。phase 增加 cover_preparation，状态仍为 starting/running/waiting_for_input、scheduled_for_publish、schedule_missed、schedule_cancelled 等。准备取消使整个预约失效；完成后可携原 session 改期，resume 不允许提前执行等待预约。准备中断恢复 interrupted，需原会话续跑；已开始发布仍 held。未来就绪预约重启保留，过期或休眠迟到超过 5 分钟不集中补发；连续执行的准备晚于预约时间时允许准备完成后入队。
- API：`GET /api/drama/projects/{project_id}/publish-options` 返回版本 ready/account/reason 以及 needsCoverPreparation/missingCovers；POST publish-schedules 和 PUT tasks/{id}/schedule 保持原请求格式，改期保留原 session 并更新快照。settings 新增 publishCoverPreparationSupported，旧后端未安全更新前不创建新预约。stop 可取消准备。原发布队列、冷却、完全访问/授权、creator_ui 回执核验、剪辑 API 和数据库兼容。
- 文件：`backend/app/drama/{scheduling,publication,runner,api}.py`、`frontend/src/drama/{PublicationSchedules,App,Automation,api,drama.css}`、预约前端/后端测试、`backend/tests/{serve_drama_scheduling_ui.py,fixtures/codex_app_server.py}`、package/lock 及三份主文档、桌面说明。不修改用户技能、Codex 全局配置、原任务、选片或生产剧目；旧 autoCovers 缺省预约保留原规则，主动改期后采用新规则。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`；测试缺双版/单版、未登记复用、真实本机 stdio 原会话、限次恢复、取消/改期、恢复、晚到图片、哈希/账号、标准成片目录及不提前发布。独立 `tmp/publish-scheduling-ui-*`、API 17873/UI 15179 的 Vite 桌面页检查缺封面可预约、自动准备后等待时间、取消/改期和浅暗主题；不调用真实模型、生图或抖音。
- 回滚：先取消预约、停止准备/发布并等待连接收尾，仅撤回本次变更并重建；保留任务、session、封面、成片、回执与数据库，勿整体回滚其他工作。正式安装版需另行构建。


## 2026-10-28：发布成功后的会话与缓存清理

- 原因：每次 AI 自动发布创建持久 Codex 会话，完成后长期累积在 Codex 列表与磁盘中。
- 生命周期：`WorkflowRunner._run` 在 `_run_turn` 关闭原连接、`_finish_publication` 核验后调用 `SessionCleanupMixin`。仅 `target=publish`、`status=completed`、有原 session 且本集本版本 `publication.status=published`、`verification.platform=douyin/source=creator_ui` 并含 URL/时间的任务进入清理。`reviewing/rejected` 只释放发布队列，仍保留会话；失败、中断、验证码和无核验不清理。
- 协议：单独建立短期 App Server stdio 连接，只 initialize、thread/read、thread/archive、thread/delete；不提交 AI 回合。核对 ID、创建时保存的 sessionOriginator（旧任务兼容 zly_drama_manager / Codex Desktop）、cwd、本地其他任务引用和非子会话、空闲状态。先归档，收到成功后永久删除；使用 Codex 自身接口处理会话日志、索引及关联数据，不手动扫删 `$CODEX_HOME` 或数据库。不支持协议或占用时记录失败，不降级为文件删除。
- 数据：`ai-tasks/<id>/task.json` 增加可选 `sessionCleanup`，含 state（running/failed/completed）、sessionId、startedAt、archivedAt、deleteRequestedAt、deletedAt、completedAt、lastError。按阶段持久化；删除确认后仅删除本任务的 stderr.log/result-schema.json/result.json/events.jsonl，再写一条清理摘要。保存 task.json、原 session ID、发布摘要以及剧目文件与回执。缓存路径经过目录边界校验，不递归清理。已删除后缓存失败只重试本地缓存；删除响应丢失时，仅有本地删除请求记录且 thread/read 明确报告本 ID 不存在/未加载、再次 thread/delete 确认成功或本 ID 无 rollout 后才视为删除完成。重启把 running 清理改为 failed，允许人工重试。
- API/UI：新增 `POST /api/drama/ai/tasks/{task_id}/cleanup-session` 支持已发布旧任务和重试，连接/工作线程互斥纳入 has_active_work；不启动发布。已进入清理的任务禁止 resume，界面隐藏续跑模型和发布按钮，展示成功、执行中或失败与重试；清理状态变化后重置事件游标。旧任务、队列、预约、授权、模型与剪辑协议兼容，无数据库迁移。
- 文件：`backend/app/drama/{session_cleanup,runner,api}.py`、`frontend/src/drama/{Automation.tsx,Automation.test.tsx,api.ts}`、`backend/tests/{test_drama_session_cleanup.py,fixtures/codex_app_server.py}` 和三份主文档。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`；隔离数据的 Vite 桌面浅暗主题检查。覆盖真实本机 stdio 的制作→同会话发布→连接关闭→归档删除、范围与活跃保护、失败重试、缓存失败、重启及 API；不连接真实模型或抖音。
- 回滚：等待执行和清理结束，仅撤回本次文件变更并重建，保留 task.json、工作流、发布回执与应用数据库。永久删除的 Codex 会话无法通过回滚恢复；正式安装版另行构建。

## 2026-10-30：按真实终态释放旧发布占用

- 原因：原会话在管理器外完成发布后，旧任务的 `publishQueue.state=held` 没有再核对工作流，阻塞共用 Chrome 的后续预约；同集同版本的多条旧记录都会形成占用。
- 实现：`WorkflowRunner._reconcile_publication_holders` 在启动恢复后、每次发布队列等待检查时读取原集原版本工作流。只有 `publication.verified` 接受的 published/reviewing/rejected 且具备 douyin/creator_ui、URL 和 observedAt 时，将空闲 held 记录更新为 completed/done，清除旧等待原因并通知队列。任务自身或共享 session 的 workers/clients 仍在运行或收尾时不释放；缺失、越界、版本不符和无有效核验时继续保留现场。
- 范围：仅更新管理器任务摘要及追加状态事件，不改外部工作流、回执、素材或原会话，不触发旧任务发布、会话清理或重传；后续任务仍检查预约快照、账号与冷却。沿用现有 API、任务字段与数据库。
- 提示契约：普通发布回合在 `qualityHold.active=true` 时限制为原提交核对；`active=false` 是已解除的历史记录，保留并继续原预约，与 `publication.validate_ready` 一致。人工已审成片的例外见 2026-10-31 章节；不得由 AI 自动将有效阻断改为 false。
- 文件与验证：`backend/app/drama/runner.py`、`backend/tests/test_drama_concurrency.py` 及三份主文档。`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`；隔离资料覆盖外部核验、重复旧占用、重启、不重复发布、活跃连接保护和无效核验。
- 回滚：先停止队列并等待连接收尾，仅撤回本次 reconciliation 调用、方法及测试，保留任务、会话、业务资料与数据库。开发版安全重载后生效，正式安装版需重新构建。

## 2026-10-28：剧集列表滚动位置恢复

- 原因与实现：切换页面或剪辑路由会卸载剧集列表，返回时滚动归零。`frontend/src/drama/App.tsx` 在模块内按工作区、剧目和搜索条件记忆滚动位置，用 `useLayoutEffect` 等对应剧目数据加载完成后恢复，并随列表挂载/卸载管理滚动监听。缓存覆盖剪辑路由的组件卸载，仅保留在当前窗口页面生命周期内，不写磁盘。
- 兼容：只调整列表浏览状态，不改 API、数据库、任务、选片或素材；现有搜索清空规则保持。README 与功能说明同步记录。开发版热更新，正式安装版需要重新构建。
- 验证与回滚：后端全量 unittest 160 项通过，`pnpm --dir frontend build` 含 37 项测试及类型检查通过；独立临时资料、延迟加载的 Vite 桌面双主题完成 10 项位置检查，覆盖四个页面返回、跨剧独立记忆、搜索清除、资料刷新与独立剪辑路由返回。仅撤回本次 `App.tsx` 的缓存、监听、恢复及 ref 变更即可回滚，无数据迁移。

## 2026-10-30：Codex 原会话连接自动恢复

- 原因与实现：`WorkflowRunner._connect_task_session` 在初始化后的 `thread/resume` 写入占用错误上关闭本次失败客户端，按 1/2/4/8/15 秒退避建立新连接，最多 5 次重连；恢复后继续当前执行回合，复用 session ID、模型、权限与本次要求。适配现有 Agent 客户端接口，仅 Codex app-server 使用此恢复策略。
- 状态与互斥：任务仍为 starting，stage 为“正在自动恢复原会话”，可选 `sessionRecovery` 保存 waiting/recovered/exhausted/cancelled/interrupted、尝试次数与时间。失败客户端关闭并解除本地登记后才等待；worker 在整个等待期间保留，同集互斥、发布资源和 has_active_work 不释放。Condition 等待可由停止立即唤醒；重启将 waiting 恢复标为 interrupted，不自动提交。
- 归档状态：`codex_client.py` 将包含明确会话 ID 的 archived 错误分类为 `CodexSessionArchivedError`。仅在原会话 resume 失败时，runner 核对错误 ID 与 task.sessionId，并读取会话元数据确认 originator、cwd、非子会话、非临时会话与 idle/notLoaded 状态，再调用 thread/unarchive。只接受同一 ID 的成功回执，随后 resume；每次续跑仅解除归档一次，不调用模型或执行报错中的命令。`sessionRecovery.unarchive` 持久化恢复阶段、ID、时间与失败原因；中断、超时和身份不符停止且保留 result.json。
- 提交边界：只有恢复成功才进入 turn/start；新建失败、其他错误和 turn/start 提交错误/超时都不自动重试。result.json 保留到新回合接收确认。重试耗尽回到 blocked/等待释放原会话，原会话和结果保留。不归档或删除其他客户端的会话，不改锁文件、不终止其他进程。
- 文件与兼容：`backend/app/drama/{runner,codex_client}.py`、`backend/tests/fixtures/codex_app_server.py`、`backend/tests/test_drama_{full_access,session_recovery}.py`、`frontend/src/drama/{Automation.tsx,Automation.test.tsx,api.ts}` 及三份主文档与桌面说明。沿用任务状态、API、预约、发布队列与授权协议，新增字段可缺省，无数据库迁移。
- 验证：后端全量 unittest、`pnpm --dir frontend build`、独立资料和本机 stdio 夹具的桌面双主题检查；包含占用自动释放、停止、超限、同集与重载保护、原要求和受限权限、错误不重放和重启；补充归档错误的真实 stdio 往返、身份与活跃保护、仅一次解除归档、回执丢失及停止。测试不连接真实模型或抖音。
- 回滚：停止恢复并等待线程收尾，仅撤回本次连接重试、元数据和 UI 变更，保留任务、原会话和业务资料。开发版空闲后安全重载；正式版需重新构建。


## 2026-10-30 通用 Agent 适配层

- 原因：任务和程序路径绑定 Codex，现有执行器选择无法接入其他工具。本次采用统一生命周期和 ACP v1 适配，使制作、单镜返修、下载与发布队列共用原业务边界。
- 注册：`agents.py` 集中声明 `codex`（App Server）、`qoder` / `codebuddy` / `acp`（ACP），负责发现程序、验证参数和连接快照。Qoder / CodeBuddy 默认 `--acp`；自定义 ACP 输入启动参数数组。Windows npm `.cmd` 经显式 cmd 启动，拒绝启动路径／参数中的 shell 控制字符；任务提示不进入命令行。
- 协议：`codex_client.py` 提取 `JsonRpcClient`，Codex 子类保留现有协议；`acp_client.py` 负责 ACP `initialize`、`session/new`、`session/load` 或已协商的 `session/resume`、`session/prompt`、`session/cancel`，映射进度和单次许可到现有任务界面。历史重放和成员消息不作为当前最终结果。最终 JSON 校验状态、必填字段和字符串类型；无效结果需人工处理。断线保留会话，不自动重试执行回合。
- 客户端能力：`acp_host.py` 提供 UTF-8 文本读写和有界终端输出。完全访问关闭时文件写入限于本剧及独立工程库，额外只读入口为显式技能文件，不提供客户端终端；Agent 自有工具的沙箱／网络隔离由 Agent 管理，任务标记 `sandbox=agent-managed`。许可按 Agent 返回的选项 ID 回复，不猜测创作选择或登录信息。终端、shim 子进程随连接清理。
- 会话：Agent 与 sessionId 共同标识占用；任务保留执行器、路径、参数和模型快照。Codex 原会话冲突自动恢复逻辑保留；ACP 不套用 Codex writer 恢复。没有恢复能力时禁止自动制作并发布。发布账号队列、乐观锁、素材哈希、单镜范围保持。`session_cleanup.py` 只处理 Codex，不向其他 Agent 发送会话删除命令。
- 设置/API：旧 `codexExe` 保留；GET/PUT `/api/drama/ai/settings` 新增 `multiAgentSupported`、`agentExe`、`agentArgs`、`agentConfigs: {id:{executable,args,model}}` 和各执行器 ready 状态。POST `/api/drama/ai/models` 新增 `agentExe`、`agentArgs` 用于未保存连接预览。Codex 继续只读 model/list；ACP 仅握手，返回 `connectionVerified`、能力和说明，不为目录查询建立会话或推理。模型从新建／恢复会话的 configOptions 或 models 读取，有明确模型要求但无切换接口时停止，不静默忽略。
- 文件：上述后端文件、`runner.py`、`scheduling.py`、`api.py`、`model_catalog.py`，`frontend/src/drama/{AiModelFields,Automation,PublicationSchedules,api}`、任务界面测试，`backend/tests/{test_drama_agents.py,fixtures/acp_agent.py,serve_drama_agents_ui.py}` 及主文档和桌面说明。无新增依赖、数据库迁移、端口或剪辑协议变更。WorkBuddy 桌面版未声明支持；CodeBuddy Code CLI 为独立入口。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`；独立 Vite / data-dir 桌面浅暗主题，ACP 离线握手、授权、文件／终端、模型切换、旧会话恢复与断线检查。未调用真实模型、WorkRally 或抖音；真实 Qoder / CodeBuddy 登录与工具链仍需现场联调。
- 回滚：先停止本次新 Agent 任务并等待连接关闭，默认切回 Codex，再撤回上述变更并重建。保留应用数据库、ai-tasks、原会话、选片和素材；旧版本无法继续 ACP 任务，但原 Agent 会话仍保留。
- 协议参考：[ACP v1](https://agentclientprotocol.com/protocol/initialization)、[Qoder ACP](https://docs.qoder.com/cli/acp)、[CodeBuddy ACP](https://www.codebuddy.cn/docs/cli/acp)、[WorkBuddy 连接器方向](https://open.workbuddy.cn/docs/connector)。

## 2026-10-30：原任务衔接已采用的修订版

- publication.publication_successor 是只读解析器：仅从当前工作流的明确 finalRetention 替代链定位目标，验证同剧同集、版本递增、keptPath 与新 finalVideo 一致、账号一致、成片与双版封面真实文件及哈希、最终版本可发布，并核对 00_项目管理/成片保留记录.json 的当前采用项。读取前后验证工作流和账本没有变化；不按文件名最大版本或模型 summary 切换。
- WorkflowRunner._adopt_publication_successor 在原任务续跑、发布入队和队列准入前调用，保留原 task/session/队列顺序，原子更新 task.version 并追加 versionTransitions（fromVersion、toVersion、at、reason、最终成片路径与哈希）。空说明且替代版已就绪时跳过重复制作，有额外要求则按新基线继续制作。发布提示以当前版本为准并说明历史版本只用于核对。
- 旧版 qualityHold 与业务工作流保持；原版已有发布/待核对状态时先核对原结果，有发布现场或账号不符时停止。schedule 快照固定版本，禁止自动换版；审看/单镜/下载任务不进入此路径。合集选择、登录、冷却、单次提交与 creator_ui 核验仍由既有发布协议处理。
- 文件：backend/app/drama/{publication,runner}.py、backend/tests/test_drama_publication_handoff.py、frontend/src/drama/{Automation.tsx,Automation.test.tsx,api.ts} 及三份主文档、桌面说明。设置增加 publicationVersionHandoffSupported，任务增加可选 versionTransitions，沿用 API 路径和数据库，无迁移，不修改用户技能与全局配置。
- 验证：后端全量 unittest、pnpm --dir frontend build、独立资料 Vite 桌面检查；涵盖明确替代/账本/哈希/路径/账号/旧阻断、原提交保护、定时快照、原会话直达发布与队列顺序。回滚前停止队列并等待连接收尾，仅撤回本次逻辑，保留已衔接任务的版本、会话及回执，不重置可能已提交的版本。开发版安全重载后生效，正式版需重建。

## 2026-10-30：模型目录刷新与完整候选显示

- 原因：AutoComplete 将已保存模型当作搜索词；目录不包含该值时，后端读取成功也看不到其他模型，刷新按钮也未展开候选。
- 实现：`frontend/src/drama/AiModelFields.tsx` 将搜索词与表单模型值分开，聚焦或选中后恢复完整目录，仅主动输入时筛选；刷新清空搜索、聚焦输入框并展开目录。读取中和成功后的模型数量通过表单说明与 `role=status` 展示。设置、制作、预约及原会话续跑共用此字段。
- 兼容：保留模型 ID、自定义输入、原有 Agent 连接参数和请求防抖；API、数据库与任务协议无变更，不调整用户全局配置或正在运行的任务。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`；独立 data-dir 的 Vite 桌面浅暗主题检查预填值不在目录、选择后再展开、输入搜索、手填 ID、刷新与失败重试。
- 回滚：仅撤回 `AiModelFields.tsx` 本次搜索和展开状态变更及对应说明；开发版热更新，正式版重新构建，保留应用数据与任务。

## 2026-10-30：开发版剪辑引擎自动同步

- 原因：开发启动器运行源码后端，而 release CLI 原先单独启动旧的打包 sidecar；两者版本可不一致，并可能同时访问同一数据目录。
- 启动：`desktop-drama-manager/dev.mjs` 在源码服务就绪后增量构建 release CLI，传入开发端口与 data-dir 执行健康检查；失败明确报告，不强行停止其他服务。现有工作流继续使用指定 CLI 和原工程库。
- 发现：`src-tauri/src/daemon.rs` 验证开发服务产品、版本、数据目录、实际 PID 与监督进程，在既有服务锁内登记 `daemon.json`；后端安全重载后按健康结果刷新 PID。不同目录不接入开发服务，其他活跃引擎不得覆盖；开发服务不可用且监督进程仍在时不回退打包引擎。开发进程已退出时清除其失效发现信息；CLI 不停止存活的开发服务。
- 兼容：不改变技能、剪辑 API、项目数据库和任务协议；正式版仍使用打包 sidecar。`backend/tests/test_dev_cli_connection.py` 以隔离目录和本机夹具测试 CLI；需先构建并设置 `ZLY_TEST_EDIT_CLI`。运行中的开发版可通过当前 CLI 健康检查登记，后续启动由启动器自动完成。
- 验证：`cargo build --release --manifest-path desktop-drama-manager/src-tauri/Cargo.toml --bin zly-edit`；设置 `ZLY_TEST_EDIT_CLI` 后运行 `python -X utf8 -B -m unittest backend.tests.test_dev_cli_connection -v`；另核对实际开发版和 CLI 返回同一 PID、版本与 data-dir。项目全量后端测试及前端构建使用既有命令。
- 回滚：等待任务结束并关闭开发版，撤回上述启动器与 CLI 修改并重建；保留应用数据、剧目和发布记录，正式安装版另行重新打包。

## 2026-10-30：成片人工审看与已审版本发布

- 原因与入口：成片页原先只有播放器，无法在管理器记录人工审看。新增 `Finals.tsx`，按真实工作流登记的成片展示“标记已审”及“AI 发布”；集数列表和工作流页同步显示“已审看”。浅暗主题沿用根 Provider 和 Ant Design。
- API：`POST /api/drama/projects/{project_id}/episodes/{episode}/finals/{file_id}/review` 接收 `workflowSha256` / `sha256`，核对本集本版、登记路径、真实文件 SHA-256、工作流乐观快照及空闲状态后原子保存 `humanReview`（source=manager_user、reviewedAt、version、path、sha256、size、mtimeNs）。保留工作流 status、stopBeforePublish、质检及历史字段；扫描仍只读。只有明确点击才保存人工审看，不冒充平台审核。
- 发布：同路径 `/publish` 接收 `sha256`，须有仍有效的人工审看且未发布、未替代；质检阻断的人工放行规则见 2026-10-31 章节。已有该版制作任务优先继续原 task/session，否则创建发布任务。任务保存 `reviewedFinal`，原终点与要求保存在 `publicationAuthorization`。制作回合仅核对已有成片及补齐封面／文案，再进入既有发布队列；禁止重新剪辑、转写、生视频、新建或自动衔接其他版本。模型调用前与队列准入前重新核对已审快照；已有提交继续原结果核验。点击标记不会解除暂停或启动发布。
- 展示与兼容：分集 workflow 新增可选 workflowSha256、finalFileId、humanReview、reviewState、reviewReason；分集成片也索引真实工作流登记的后期目录成片，FileRef.sha256 为实际摘要。状态 reviewed 是管理器显示值；旧工作流和任务继续兼容，设置增加 finalReviewSupported；不迁移数据库，不修改外部技能或全局配置，剪辑与预约 API 保持。
- 文件：`backend/app/drama/{final_review,library,runner,api}.py`、`backend/tests/test_drama_final_review.py`、`frontend/src/drama/{Finals.tsx,Finals.test.tsx,App.tsx,api.ts,drama.css}` 和三份主文档／桌面说明。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`。独立 data-dir、Vite 桌面浅暗主题验证标记→侧栏同步→发布按钮启用→任务页，覆盖哈希／路径／工作流冲突、质检／发布／替代保护、旧会话续跑和发布前失效；不调用真实模型或发布平台。
- 回滚：先停止本次已审发布并等待连接收尾，仅撤回上述变更并重建。保留 humanReview、reviewedFinal、原会话、成片与回执，不把可能已提交的作品重置为未发布；开发版后端空闲后安全重载，正式版需重建。

## 2026-10-31：人工审看优先于 AI 质检阻断

- 原因：`assert_reviewable`、发布队列和 AI 提示均阻断 `qualityHold.active=true`，人工无法决定采用已有成片。现将质量意见与文件／发布现场检查分离，成片页保留提示并允许“标记已审”→一键“AI 发布”，不增加二次确认。
- 审看：`final_review.REVIEWABLE_STATUSES` 增加 `needs_revision`；质检阻断不再是审看或已审发布的拒绝条件。人工审看原子保存的 `humanReview` 可选增加 `qualityOverride={status, reason}`，保留 `qualityHold`、工作流状态、停止发布标记及报告。原路径、SHA-256、工作流乐观锁和同集互斥保持。
- 队列：`final_review.validate(task, state=...)` 返回已审快照是否有效；`publication.validate_ready(state, task=...)` 和 `cover_candidates` 仅为携带匹配 `reviewedFinal` 且真实成片哈希仍相同的任务放行质检与待修订状态。入队和准入均重检；普通制作与预约不因工作流中存在 `humanReview` 自动获得放行。已提交任务仍核对原结果，不重复上传。
- AI 与界面：原会话提示明确人工对成片质量的最终决定，保留质检原记录；技能质量预检仍拒绝时使用已配置浏览器工具继续本版发布和真实核验，不修改外部技能。成片页以 Ant Design warning Alert 展示质量意见，人工通过后显示“人工已放行，质检意见已保留”；侧栏与工作流同步显示已审看。缺失文件、越界、成片变化、已发布／替代及同集占用不属于质量放行；账号、合集、登录验证、冷却与单次提交继续检查。
- 文件与兼容：`backend/app/drama/{final_review,publication,library,runner}.py`、`frontend/src/drama/{Finals.tsx,App.tsx}`、对应审看测试和 `backend/tests/serve_drama_final_review_ui.py`，同步三份主文档和桌面说明。API 路径不变，`qualityOverride` 为可选数据，无数据库迁移，不修改全局配置。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`；隔离 data-dir 的 Vite 桌面浅暗主题检查质检提示、人工标记、侧栏已审、发布任务和原提交保护，不连接真实模型或发布平台。
- 回滚：停止相关任务并等待连接收尾，撤回本节代码并重建；保留人工审看／放行记录、已审快照、原会话、成片与回执。开发版后端空闲后安全重载，正式安装版重新构建。

## 2026-11-01：未提交的发布前暂停让出队列

- 原因：`publishQueue.attempted` 表示发布 AI 回合已提交，不足以证明平台发布按钮已点击；截图工具等发布前暂停被误判为未知提交，旧 `held` 永久阻塞后续自动发布。
- 实现：`publication.paused_before_submission` 只认可正常暂停、无待回复请求，且本集／本版本／账号／本轮时间匹配的 `existing_chrome_extension` 回执，要求工作流和回执仍为 `publishing`、回执处于 `awaiting_browser_action`，明确 `publishClicked=false` 和整数 `publishClickCount=0`，无验证／提交证据。`runner` 在回合收尾、启动、刷新和排队重查时转为既有 `paused`，保存可选 `releaseReason=not_submitted`、`releasedAt` 并唤醒等待者；空闲重查保护任务及同会话的活动连接。
- 保留：原任务状态、暂停原因、会话、草稿及工作流／回执不修改；旧任务不自动续跑，后续发布继续原会话。续跑重新排队清除让位元数据。已点击、验证中、未知提交、异常中断、旧轮／缺失／越界／身份冲突证据仍占位。
- 文件：`backend/app/drama/{publication,runner}.py`、`backend/tests/test_drama_concurrency.py`、`frontend/src/drama/{Automation.tsx,Automation.test.tsx,api.ts}`。API、状态枚举、数据库和技能兼容，无迁移；任务页区分“发布前暂停，已让出队列”与“发布现场已保留”。
- 验证：后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`，`pnpm --dir frontend build`，隔离资料的 Vite 桌面浅暗主题检查。
- 回滚：停止相关排队并等连接结束，仅撤回本次判断、界面与测试后重建；保留任务、原会话、成片和发布证据。开发版安全重载后生效，正式版需重新构建。

## 2026-11-02：人工确认外部已完成的发布

- 原因：用户已在浏览器完成发布，AI 因缺少截图等核验材料保持 `held`，后续发布永久等待。增加显式人工确认，不依赖模型、浏览器、截图或成片仍在本地。
- API：新增 `POST /api/drama/ai/tasks/{task_id}/mark-published`，请求含 `version`、`expectedUpdatedAt`，可选 `url`、`note`。仅允许进入发布阶段的空闲发布任务；检查版本、任务时间、工作流归属、原工作区、账号、同集及同会话活动连接、已替代版本和路径边界。活动或收尾返回 409，需先停止；冲突不覆盖原状态。
- 状态：`manual_publication.ManualPublicationMixin` 在本集 `07_质检/抖音发布/` 写唯一的人工确认 JSON 回执，在工作流 `publication.manualConfirmation` 与任务 `manualPublication` 保存 `source=manager_user`、剧目/集号/版本、原任务 ID、账号、确认时间、可选链接/备注及旧状态；工作流与发布状态设为 `published`，任务 `completed`、队列 `done`，通知等待者并释放同版本的空闲旧占位。原 `publication.receipt`、`verification`、冷却、质检与素材记录保留。
- 恢复：`publication.confirmed` 接受原 `verified` 或有效人工记录；`verified` 仍只代表原 creator_ui 核验。保存工作流后、保存任务前中断，可在重试、启动或队列重查时恢复；重复确认不另写回执。人工完成任务禁止续跑发布，保留原会话和缓存，不进入自动会话删除。
- 界面：任务页用 Ant Design Alert/Button/Modal/Form/Input 展示“手动标记已发布”，链接及备注可空；确认后显示“已发布（人工确认）”和时间、账号，刷新集数与工作流。继承根级主题。执行中及制作阶段不显示人工完成入口。
- 文件：`backend/app/drama/{manual_publication,publication,runner,session_cleanup,api}.py`、`frontend/src/drama/{Automation.tsx,api.ts,App.tsx}` 及相应测试和发布 UI 夹具。新增字段可选，既有任务、剪辑/定时协议兼容，无数据库迁移，不修改外部技能与全局配置。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`；`serve_drama_publication_ui.py --manual-publication --port 7881` 配合独立 data-dir 的 Vite 桌面浅暗主题检查，覆盖确认→已发布→后续队列继续、幂等/重启、活动连接与原记录保护，不调用真实模型或发布平台。
- 回滚：先停止相关排队并等待连接收尾，仅撤回本次实现后重建；保留已写人工确认与实际发布记录，不能把已发布作品重置为未发布或自动重传。开发版任务空闲后安全重载，正式版重新构建。

## 2026-11-02：未提交表单恢复与浏览器截图归档

- 原因：已上传但未点击发布的表单，在截图保存依赖画图授权超时后暂停，临时标签随回合结束丢失；旧提示把恢复上传误作重复提交，反复返回 `awaiting_original_form`。
- 实现：新增 `backend/app/drama/publication_recovery.py`。只在本版工作流/回执均为日常 Chrome `publishing`、明确 `publishClicked=false` 和整数 `publishClickCount=0`、无提交/验证/核验/不确定证据、剧目/集号/版本/账号匹配时生成恢复依据；核验本集回执路径、原回执哈希、原/现成片路径及真实 SHA-256。质检阻断仍须绑定本任务有效版本与哈希的 `reviewedFinal`，保留原意见。
- 浏览器合同：先定位原表单，检查首页“继续编辑”及草稿；空白草稿不算恢复。AI 重新核对账号和作品管理，只有原表单/草稿确实不能恢复且平台没有本集时，才按既有授权恢复本版上传与表单。原意图/回执保留并追加实际恢复观察，不再 `publish --execute`、初始化、改版或生成素材。已点击、验证中、提交不明或核验终态不自动上传。
- 截图与现场：提示优先使用当前浏览器标签 `screenshot` 原始字节，在同一工具会话直接落盘并目视检查；不要求打开画图，不构造 data: 页面，不绕过实际权限拒绝。返回暂停前对表单/验证标签 `markHandoff()` 并保存真实 URL/标签 ID，下一回合重新发现定位。
- 执行器：`runner._run` 在已取得的同一发布资格内，对 `awaiting_original_form`、`awaiting_pre_publish_evidence`、`publishing_before_submit`、`publication_evidence_tool` 的正常暂停最多自动继续原会话一次；保留浏览器占位，不重新排队。`automation.publicationRecovery` 可选保存次数、状态、恢复依据与上次原因；重启不自动重放，手动补充说明、登录、待回复交互、权限拒绝和异常中断不触发自动恢复。原发布前让位规则不变。
- 文件与兼容：`backend/app/drama/{publication_recovery,runner}.py`、`backend/tests/test_drama_publication_recovery.py` 及三份主文档；API、既有状态枚举、剪辑/预约协议不变，无数据库迁移，不修改用户技能或全局配置。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`；隔离测试覆盖同会话恢复、单次恢复额度、已点击/验证码/不确定/身份与哈希冲突保护，当前日常 Chrome 实测截图字节可直接落盘。真实作品仅按用户已指定的 S01E19 v016 授权续跑。
- 回滚：停止本次发布连接并等待收尾，撤回本节代码后安全重载或重建；保留原意图、恢复观察、成片与真实发布记录，不把已提交作品重置或重传。

## 2026-11-02：发布封面来源选择

- 原因与入口：第 18、19 集实际发布已使用抖音推荐图，旧管理器仍以本地双图作为入队和预约前提。工作流 Drawer、成片页、定时预约及发布前续跑增加原生 Ant Design Select，支持“本地封面（缺失时 AI 生成）”与“抖音 AI 智能推荐首图（横、竖封面）”，沿用根级双主题；任务显示实际保存的选择。
- API 与数据：`POST /ai/tasks`、`POST /ai/publish-schedules`、成片 `POST .../finals/{file_id}/publish` 增加 `coverSource=local|douyin_recommended`（缺省 local）；`POST /ai/tasks/{id}/resume` 可选同字段，仅未尝试发布的非预约制作/发布任务可切换。`GET /projects/{id}/publish-options` 支持同名 query。`/ai/settings` 返回 `coverSourceSelectionSupported=true`，前端缺标识时禁用推荐选项并拦截提交。任务 JSON 持久化来源，推荐预约快照额外固定来源，原请求、任务和本地封面快照无需迁移。
- 执行：`publication.validate_ready` 在明确推荐模式下允许已完成成片无本地双图入队，保留质检或有效人工审看、成片路径/哈希验证。预约快照仅固定该版成片和工作流/账号，`autoCovers=false`、`needsCoverPreparation=false`；缺本地图不触发提前模型调用或付费补图，到点后使用原发布队列。改期/重启保留来源，快照变化停止；来源选择不解除待发布终点，也不改变 Chrome 互斥、原 session、冷却、提交核验或已审成片边界。
- 平台合同：推荐首图是明确的本次用户选择，优先于项目/历史本地封面默认值。制作阶段只准备成片、文案和账号；发布阶段从“AI智能推荐”选第一张同图，分别应用并保存 3:4 竖版、4:3 横版，目视检查人物、文字、裁切并读回实际结果。`publishing.coverSelection` 与回执 `formObservation.coverSelection` 如实记录方法、序号 1 和双方向结果；只有真实完成选图才登记 `selected_creator_ui`。旧技能仍要求本地双图时保留真实预检结果，使用已有浏览器工具执行，不伪造本地文件/哈希、不修改技能。推荐不可用或单方向无法完成时暂停，不自动换图或生成图片；有提交迹象只核对原结果。
- 受影响文件：`backend/app/drama/{api,runner,publication,final_review,scheduling}.py`、`frontend/src/drama/{api.ts,Automation.tsx,Finals.tsx,PublicationSchedules.tsx}`、成片/预约/前端测试及 `serve_drama_final_review_ui.py`；同步主 README 和功能指南。数据目录、端口、数据库及本地剪辑协议保持。
- 验证命令：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`；`pnpm --dir frontend build`。隔离回归覆盖无本地双图入队、预约不提前补图、到点发布、原会话切换与已尝试后拒绝、来源持久化/API 枚举、质检/成片哈希/账号快照保护；UI 使用 `serve_drama_final_review_ui.py --recommended-covers --port 17887` 与 Vite 开发页面检查桌面浅暗主题，不调用真实模型或发布平台。
- 回滚：停止相关执行并等连接收尾，仅撤回本节所列实现后安全重载或重建。旧代码不识别推荐模式，未完成的推荐任务须保留并人工核对；不得重置已发布状态、删除回执/会话/素材或重复上传。正式安装版需重新构建才包含本功能。

## 2026-11-03：JSON 文档语义展示与集数发布入口

- 原因：资料页直接展示 JSON 难以阅读；集数过多时原侧栏按钮被 flex 压缩，单集预约也必须先勾选。`Documents.tsx` 接入 `JsonDocument.tsx`，默认以 Ant Design Descriptions／Table 展示业务字段、状态、模型及嵌套进度，长表分页，技术字段折叠，保留未知字段、原文切换与解析失败回退，不推断未记录的发布结果。
- 前端状态：`EpisodeList.tsx` 管理按需批量模式与 Shift 范围锚点，App 保留批量选择，并以独立 `scheduleEpisodes` 固定本次 Drawer 的作用范围。单集顶部、行更多菜单和右键菜单均进入已有预约 Drawer；单集操作与取消 Drawer 不改写已有批量选择，确认预约仍调用原 `/ai/publish-schedules`。筛选保留选择并显示筛选外数量，每批上限 100 集，超限明确提示；清空／退出可撤回选择。
- 布局：只有 `.dm-episode-list` 参与收缩并独立滚动，搜索、工具栏和底部操作区不收缩；窄桌面集数栏保持足够宽度。原有按工作区／剧目／搜索记忆滚动位置继续使用，菜单与文档沿用根 Provider 的浅暗主题。浏览和查看文件不启动 AI 或发布。
- 受影响文件：`frontend/src/drama/{App,Documents,JsonDocument,EpisodeList,PublicationSchedules}.tsx`、`drama.css`、新增 `JsonDocument.test.tsx`／`EpisodeList.test.tsx` 及现有主文档、桌面使用说明。无依赖新增、API／数据库／任务／资料格式迁移，不改用户技能或应用配置。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`。后端 259 项完成（跳过 6 项），前端 62 项通过；独立 data-dir、API 17883／Vite 15183 的 125 集夹具验证桌面双主题、原文／异常 JSON、Shift 连选、100 集上限、筛选外选择、菜单单集作用域、取消保留选择、滚动恢复和本地模拟预约提交，不访问真实模型或抖音。
- 回滚：只撤回本节前端组件、样式、接入与对应测试，恢复原文展示和旧选择入口后重建；保留既有未提交修改以及全部剧目、选片、任务、会话与数据库。开发版热更新，正式安装版需另行构建安装包。

## 2026-11-03：发布连接恢复

- 原因：旧逻辑对 writer 占用只重连五次，持续占用后要求用户到另一客户端释放／归档，导致程序内发布无法继续。本节更新此前“持续占用不建立恢复会话”的处理；普通制作、下载、单镜返修及正常原会话续跑保持原协议。
- 连接协议：发布阶段 `thread/resume` 的占用重试耗尽后，由 `publication_session.py` 核对原 ID、创建来源、cwd、非子／临时会话、无其他任务引用和 idle/notLoaded 元数据，再以 `thread/turns/list` 确认最新持久回合为 completed。核对工作流账号与发布队列、现有交付哈希后，`thread/fork` 使用明确 lastTurnId、excludeTurns、deferGoalContinuation，从已结束历史恢复一次连接，不自动继续旧 goal。恢复响应必须为同剧目录的新 idle 会话，forkedFromId 必须匹配来源；再次检查源回合与交付快照，随后才提交本任务本集本版的发布回合。
- 持久化：task.json 新增可选 `publicationSessionRecovery`，记录 state、sourceSessionId、sourceTurnId、requestedAt、sessionId、snapshot、时间与错误。发送恢复请求前保存 requestedAt；超时或错误不重放。确认恢复 ID 后立即保存为当前 task.sessionId，原 ID 和原会话保留；后续继续此恢复会话，且开始回合前检查来源没有新活动。停止／重启保留记录，不自动提交或重复 fork；原回合未结束、身份冲突、文件变化、协议不支持时在本程序显示原因。
- 发布行为：队列、账号、版本、人工审看、预约快照和已有提交的只读核验继续生效；恢复协议只建立连接，不新建管理器任务或执行平台提交。随后的执行回合按原工作流和真实浏览器记录继续单次发布及核验。缺失标题／描述可按本集既有剧本及项目规范在原技能中补齐，预约已有文案直接复用。
- 界面：状态卡旁显示主操作“继续发布”，沿用现有 resume API，空说明即可继续；“手动标记已发布”放入 Ant Design 辅助菜单，不再作为主流程提示。旧 blocked writer 任务重载后更新提示。完全访问和审批协议保留，不修改用户技能、全局配置、锁文件或外部客户端。
- Chrome 许可：真实续跑另发现 `cua_repl` 的 `Allow Codex to use Google Chrome?` 空表单没有 URL，旧网站许可匹配无法处理。`approvals.py` 在完全访问既有入口下仅识别此 serverName、完整消息和空表单，自动回复并记录“按完全访问设置允许”；其他应用、额外语句、URL 授权、含字段／必填项及登录验证继续等待，限制模式不启用。协议夹具验证新建及续跑均无需人工处理此许可。
- 推荐封面兼容：`publication.recommended_cover_prompt` 区分仅文案保存与 covers 的本地图验收。复用本版真实文案草稿，只更新本版 publishing 文本，可调用已存在的无图保存函数，covers 保留真实空值；不伪造图片、哈希、页面选择或发布结果，不改用户技能。原意图、预检与平台核验规则保持。
- 尚未完成：真实试跑确认外部 App Server 的 Browser access host 不可用，日常 Chrome 在 Codex 桌面会话中可见，但未提供给管理器的外部执行器；原生窗口尝试又因 Windows 当前 URL 无法可靠识别被 Computer Use 停止。已撤回该原生窗口降级提示，不重复尝试、不转用其他技术规避 URL 核验、不复制桌面会话的浏览器执行身份。浏览器执行通道仍需正式接入；真实任务保留 blocked，未上传或发布，不以会话恢复或本地模拟作为发布验收。（2026-11-04 已定位真因为后端进程血统未继承浏览器访问宿主，并加入队列预判，见同日期章节。）
- 文件与兼容：`backend/app/drama/{publication_session,runner,approvals,publication,publication_recovery}.py`、`backend/tests/{test_drama_session_recovery,test_drama_full_access,serve_drama_publication_ui}.py`、stdio 夹具、`frontend/src/drama/{Automation.tsx,api.ts}` 与相关测试及说明。settings 增加只读 `publicationSessionRecoverySupported`，API 请求格式、数据库、剧目资料格式兼容，无依赖新增。
- 验证：后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 266 项完成（跳过 6 项）；连接恢复、权限、发布恢复及预约专项 66 项通过；`pnpm --dir frontend build` 的 62 项前端测试、TypeScript 与生产构建通过。`serve_drama_publication_ui.py --writer-conflict --port 17884` 配合独立 data-dir／Vite 15184 桌面浅／暗主题，验证状态卡主操作、辅助菜单、空说明续跑、停止保留及模拟核验后放行下一集；夹具不访问模型或抖音。另通过真实 Codex App Server 核验已有任务可从写入占用恢复到执行中，平台发布结果仍以真实回执为准。
- 回滚：等待相关连接收尾后仅撤回本节恢复模块、接入、界面及测试；保留全部任务、来源／恢复会话 ID、发布回执和素材。已保存的恢复会话仍可按原 resume 协议继续。开发版后端空闲后安全重载，正式安装版需重新构建。

## 2026-11-03：浏览器宿主故障接管

- 原因：发布执行器明确缺少 Browser access host 时，反复运行相同外部连接无法取得桌面浏览器宿主；原生窗口控制也不能代替可靠的网址核验。本次修正故障后的主操作，独立自动浏览器通道仍未接通。
- 交互：仅 Codex、publication 阶段、held 队列且明确返回宿主不可用的暂停任务显示“在 Codex 桌面继续”。准备操作读取同版工作流，核对人工审看、成片哈希、队列账号、其他浏览器占用和原会话 UUID，返回原聊天深链及完整续跑指令。用户复制并打开后须在原聊天发送；程序不自动发送消息、创建／分叉聊天或替换浏览器身份。登录、验证码和权限拒绝仍沿用原处理。
- API：新增只读 `GET /api/drama/ai/tasks/{id}/publication-handoff`，返回 `taskId/threadId/expectedUpdatedAt/url/prompt`；`POST` 同路径只接受 `expectedUpdatedAt/sessionId`，重新校验后通过系统注册的 `codex://threads/<uuid>` 打开原聊天。调用方不能提供任意 URL；陈旧版本或会话返回 409。打开失败不更改任务、工作流、发布回执和队列，不启动执行回合。既有 resume、确认与回执刷新协议兼容，无数据库或资料迁移。
- 队列与结果：接管保留原 held 队列，只有既有真实 creator_ui 回执核验后才由 `refresh_tasks` 结束原任务并放行下一集。打开聊天、复制指令及 Codex 回合结束均不视为发布成功；已有提交迹象仍只读核验，不重传。
- 文件：`backend/app/drama/{publication_handoff,runner,api}.py`、`frontend/src/drama/{Automation.tsx,api.ts}`、对应后端／前端测试和三份主文档。不修改用户技能、全局配置或浏览器安全设置。
- 验证命令：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`、`pnpm --dir frontend build`。后端 263 项完成（跳过 6 项），前端 64 项测试、TypeScript 和生产构建通过。接管专项使用临时 data-dir 与模拟系统打开函数，核对指令保留、陈旧输入、文件变化、账号冲突、并发占用及真实回执后原任务收尾；不调用模型、抖音或真的打开 Codex。首次回合 Computer Use 因无法可靠确认 Windows 浏览器 URL 而停止，新增入口的完整桌面交互检查仍待完成；同日后续回合使用当前 Codex 桌面的正常 Chrome 扩展通道完成本集单次发布，未使用原生窗口或复制执行身份。
- 回滚：仅撤回本节模块、API、界面与对应测试并重建，保留所有用户既有改动、任务、原聊天 ID、队列、成片和回执；原后台续跑协议继续可用。开发版后端空闲后安全重载，正式安装版需另行构建。
- 开发服务核对：真实 `S01E21 v016` 的 GET 接管预览返回原任务、原会话深链及本版指令，当时任务仍为 `blocked/browser_connection`、队列 `held`，未调用 POST 打开。后续在当前桌面聊天单次提交后，作品管理显示“已发布”、目标合集显示第21集“通过”，经原技能记录真实 creator_ui 结果；再次 GET tasks 后原任务为 `completed/发布核验完成`、队列 `done`、原 sessionId 保留，未重复执行发布。该实测不代表外部 App Server 的独立浏览器宿主已接通。

## 2026-11-04：浏览器通道缺失时不再重复烧发布回合

- 原因：接管入口只处理已经阻断的任务，队列里排在其后的每一集仍会各自启动一个发布回合、拿到同样的宿主缺失再阻断，既耗时又消耗额度。真因是后端进程的血统：开发版经 `启动漫剧管理开发版.bat` → `desktop-drama-manager/dev.mjs` → Tauri `--entrypoint backend/drama_main.py`，正式版由桌面壳分离启动，都不在 Codex 桌面的进程树内，因此没有继承浏览器访问宿主三件套。
- 只读探测证据（临时脚本放在已忽略的 `tmp/`，验证后删除；仅列标签页，不上传不点击）：`BROWSER_USE_ACCESS_EXECUTOR_ID`／`_PIPE_PATH`／`_VERIFYING_IDENTITY` 中 EXECUTOR_ID 的形态决定是否放行。任何 `ChatGPT.exe` 子进程（实测 powershell、python、`codex.exe app-server`）继承的都是两段式 `["<appInstanceId>","native-browser-plugin"]`，向 browser-service 请求即返回 `Local browser use is disabled in Work settings`；只有桌面自身的 `node_repl.exe` 执行器持有三段式 `["<appInstanceId>","<orgId>","user-..."]`，同一条命名管道实测可只读列出 5 个真实标签页。结论：在已登录 Codex 桌面的会话终端里重启后端只会得到 `native_plugin` 身份、仍被拒；取得 `user` 身份只能搬运其他执行器的环境变量，属项目红线，本次不实现也不提供任何旁路。
- 判定：新增 `backend/app/drama/browser_host.py`，只做只读判断且不改环境、不写日志、不复制身份——`browser_host_available()` 核对三件套齐全，`executor_scope()` 把 EXECUTOR_ID 归类为 `absent`／`native_plugin`／`user`／`other`，`browser_channel_blocked()` 识别中英文两种来源的拒绝措辞——英文 `The browser access host is unavailable`、`Local browser use is disabled in Work settings`，以及 Codex 按会话语言回写的中文「浏览器访问宿主仍不可用／缺失／未继承」（登录失败、验证码、「宿主已接通」不算）。
- 队列：`runner.py` 用进程内 `browser_outage_at` 记录由真实回合证明过的阻断，仅当任务 `stage == browser_connection` 且消息命中上述措辞时写入。该标记只在当前后端进程有效，重启后第一个发布任务仍实际尝试一次，避免把外部临时故障永久化；已记录且 `executor_scope() != 'user'` 时，publication 阶段的 Codex 发布任务在拿到槽位前直接置 `blocked/browser_connection` 并把队列改为 `held`，不启动回合、不上传、不提交，提示走「在 Codex 桌面继续」。继承到 `user` 授权后预判自动失效，恢复既有后台发布；`held` 仍由既有 `_reconcile_publication_holders` 与真实回执收尾，不放行下一集。
- API 与界面：`GET /api/drama/ai/settings` 响应新增只读 `browserHost.{available,scope,missingKeys,outageAt}`。AI 设置弹框在 Codex Agent 下按 scope 显示提示条，分别说明「本后端进程没有可用的浏览器访问授权（absent／other）」「桌面尚未对管理器放行本地浏览器使用（native_plugin）」「已继承桌面用户级授权（user）」及其处置；文案不再承诺重启后端即可接通通道。接管指令改为优先在本聊天用正常 Chrome 扩展通道单次提交本版并按技能登记真实回执，再用 scope 说明管理器后台通道（absent／native_plugin／user）的判定与恢复条件；仍不新建或分叉聊天、不与其他执行器共用／复制浏览器访问身份、不用原生窗口绕过网址核验、不修改用户技能与全局 Codex 配置。
- 文件与兼容：`backend/app/drama/{browser_host,runner,publication_handoff}.py`、`backend/tests/test_drama_browser_host.py`、`frontend/src/drama/{Automation.tsx,api.ts}` 与三份主文档。settings 与接管响应只新增只读字段，任务／队列／工作流资料格式、数据库、API 请求体和依赖均无变化。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 274 项完成（跳过 6 项），`pnpm --dir frontend build` 的 65 项前端测试、TypeScript 与生产构建通过。新增专项 11 项覆盖三件套判定与逐键缺失、四种 scope 归类（含干净环境为 `absent`）、中英文拒绝措辞命中而登录失败／「宿主已接通」不命中、中文措辞下接管资格仍成立、三种 scope 下首个回合都真实执行、阻断消息只由 `browser_connection` 记录、预判命中时不调用 `_launch` 即置 `held` 且工作流文件未变、任务消息保留宿主原文与接管入口、桌面策略拒绝同样持有、`user` 授权永不预判、review／production／非 Codex 不预判、settings 汇报 scope／missingKeys／outageAt；夹具使用仓库 `tmp/` 下的临时 data-dir 与 `_launch` 模拟，不调用模型、抖音或 Codex，也不产生真实发布。
- 回滚：撤回 `browser_host.py`、`runner.py` 的 outage 记录与槽位预判、settings 的 `browserHost`、接管文案、界面提示条与对应测试后重建即可；任务、队列、人工审看、成片与回执全部保留，既有 resume／handoff 协议不变。开发版后端空闲后安全重载，正式安装版需重新构建。
- 真实回合实测（`S01E22 v016`，任务 `c02e791d…`，原会话 `01a1a456…`，账号 tiana16919，独立于单测）：重启后端加载新代码后 `browserHost` 返回 `available:false / scope:absent / missingKeys=三件套全缺 / outageAt 空`，确认是进程血统没继承宿主而不是通道降级。第一次「继续发布」按设计仍真实启动 Codex 回合，约 44 秒后回到 `blocked/browser_connection`＋队列 `held`，`outageAt` 记为 `2026-11-04T13:14:00+08:00`；第二次「继续发布」在同一进程内秒级直接落到预判阻断文案，任务事件流没有新的模型回合、`publishQueue.attempted` 保留第一次的痕迹、工作流与素材未变，回合消耗归零得到实证。全程未上传、未提交、未改账号或合集。
- 实测暴露并同日修复的缺陷：Codex 实际回写的是中文「当前执行器的浏览器访问宿主仍不可用」，而 11-03 的接管判定和前端 `needsDesktopPublication` 都只匹配英文原句，导致 `GET /publication-handoff` 返回 400、「在 Codex 桌面继续」对真实阻断任务根本不出现，`_note_browser_outage` 也不触发。改为中英文措辞共用一份判定（后端 `HOST_UNAVAILABLE_HINTS`、前端 `browserChannelBlocked()`），并补后端措辞与接管资格用例、前端中文措辞用例；修复后同一任务 `GET /publication-handoff` 返回 200 并带原会话深链。
- 遗留：管理器侧自动浏览器通道仍受 Codex 桌面对外部执行器的放行策略限制，本轮未能确认桌面侧存在可授予外部执行器的设置入口；两次实测都只验证阻断与预判，本版仍未发布，需桌面会话写入真实 creator_ui 回执后由 `refresh_tasks` 收尾。在此之前阻断任务的既定路径仍是「在 Codex 桌面继续」，只有真实回执才算发布完成。界面提示条的完整桌面（浅／暗主题）交互回归本轮未做，仅有单测与生产构建。

## 2026-11-04：管理器自有 Chrome 发布通道

- 原因与边界：此前管理器发布依赖 Codex 外部执行器的浏览器宿主，后端进程血统拿不到桌面授权。本版新增管理器自己的有头 Chrome 通道：沿用用户已扫码登录的独立配置目录（`%LOCALAPPDATA%/com.zly.dramamanager/publish-chrome`，CDP 端口写 `publish-chrome.cdp-port`，默认 9333），通过原始 CDP 驱动创作者中心，只做发布、不承担制作；不复制桌面执行器身份，不修改用户技能与全局 Codex 配置。
- 流程：成片页“管理器发布”先核对本版人工审看、工作流、账号、冷却与发布队列；`backend/app/drama/browser_channel.py` 的 `prepare` 上传成片，填写标题、简介、话题、合集与“内容由AI生成”声明，打开封面编辑器选择“AI智能推荐”第一张，同图分别应用 3:4 竖封面与 4:3 横封面，读回并保存截图，停在发布按钮前，任务为 `needs_user/等待你确认发布`。用户点击“确认发布”后 `publish` 重新核对表单，只点击一次并先写 `clickAttemptedAt/publishClickCount=1`；随后保存点击后截图、等待提交、打开作品管理核对标题与状态，写管理器回执并更新工作流 `publication`。已有点击记录、出现安全验证或核验失败时绝不再次点击，转人工核对。
- 数据：准备记录 `02_分集制作/{episode}/07_质检/抖音发布/{episode}_管理器发布准备_{prepId}_{version}.json`，回执 `{episode}_管理器发布记录_{version}.json`，人工确认回执 `{episode}_人工确认发布_{version}_{uuid}.json`。任务使用 `publishChannel:'manager'`、`browserPreparation` 与既有 `publishQueue` 状态；人工确认限发布阶段、版本与更新时间匹配、无活动 worker，保留自动核验证据，写 `source:'manager_user'` 真实回执并释放队列。账号、冷却、单次提交与真实回执规则沿用。
- API 与界面：`POST /projects/{id}/episodes/{episode}/finals/{file_id}/publish-manager`、`GET /ai/browser-channel`、`POST /ai/browser-channel/launch`、`POST /ai/tasks/{id}/browser-prepare|browser-confirm|browser-abandon`、`POST /ai/tasks/{id}/mark-published`。成片页显示通道登录/运行状态和“管理器发布”；任务卡显示准备进度、确认、放弃、重新准备及队列状态，沿用 Ant Design 与根级双主题。旧 Codex 发布、人工登记、预约与本地剪辑协议不变，无数据库迁移。
- 真实实测（`S01E69 v001`）：专用 Chrome 登录身份为 我是李铁柱 / 抖音号 tiana16919；发布页标题、简介、4 个话题、合集、AI 声明和双封面均读回通过，15:56:12 在用户明确确认后只点击发布一次。自动核验因作品管理把标题与简介渲染在同一叶子节点、旧匹配要求节点文本等于标题而在 15:58:16 误判超时；现场截图已显示新作品“审核中”，改为按标题前缀匹配叶子并在同一行读取状态。人工刷新作品管理后确认作品数 103、发布时间 2026-11-04 15:56、状态“已发布”、封面为 AI 推荐第一张，16:00:37 经 `mark-published` 写入 `manager_user` 回执并释放队列；全程未再次点击发布。同日修正任务卡：已有 `manualPublication` 时显示“已发布（人工确认）”，不再保留“发布结果待人工核对”和“打开发布 Chrome”。
- 文件：`backend/app/drama/{browser_channel,manager_publication,manual_publication,publication,runner,api}.py`、`backend/tests/test_drama_{manager_publication,manual_publication}.py`、`frontend/src/drama/{Finals,Automation,api}.tsx|ts` 与对应测试。验证：后端全量 unittest 281 项完成（跳过 6 项），前端 build 的 66 项测试、TypeScript 与生产构建通过；真实 Chrome 流程按上述实测，不以模拟结果冒充 `creator_ui`。
- 回滚：停止发布线程并等待 Chrome 空闲，撤回本节通道、任务接入与界面后重建；保留准备记录、截图、人工确认回执、工作流与实际发布结果，不重置已发布状态、不重复上传。开发版安全重载，正式版需重新构建。

## 2026-11-05：发布队列只保留真实占用

- 原因：旧规则把「任意其他发布任务的 `publishQueue.state ∈ {held, running}`」和「队列 order 更小」都当作阻塞条件，于是一笔准备失败且从未点击发布的旧集（实例：《摸鱼Online》S01E04，`blocked/管理器发布准备失败`、`attempted=false`、准备记录 `state=failed`）会无限期占住共用 Chrome，把用户刚点击发布的 S01E24 挡在队列里。用户明确要求：点击发布即代表要马上发布当前集，不被前序历史任务阻断。
- 实现：新增 `WorkflowRunner._holds_publication_channel(other)`、`_turn_proved_no_submission(other)` 与 `_publication_blocker(tasks, task)`，把阻塞条件收敛为「当前进程的真实占用」——`state=running`、该任务仍在 `workers`/`clients` 中连着执行器、`attempted=true` 且磁盘工作流拿不出「从未提交」的证据（`publication.status` 为空且无点击记录即视为未提交，由 `_turn_proved_no_submission` 判定）、或管理器通道存在活跃准备记录（`LIVE_PREPARATION_STATES = {preparing, awaiting_publish_confirm, publishing, unverified}`）。`runner._wait_for_publication` 与 `manager_publication._manager_wait_slot` 改用 `_publication_blocker`，`publish_final_with_manager` 的「立即准备还是排队」判定也换成真实占用。**按 `order` 比较的 `earlier` 公平排队仍保留**：无人占用浏览器时，已在排队的集数仍按发起顺序前进。
- 中途发现的设计错误：第一步连同 `earlier` 一起删除，并发保护用例当场报 6 个失败（`test_stopping_active_publication_keeps_unknown_submission_reserved` 的 `publish_calls` 由 1 变 2，即两集同时向平台提交），据此加回 `attempted` 维度；第 29 项 `test_same_account_queues_and_automatically_resumes_original_sessions` 仍时快时坏（run1 失败 / run2 通过），定位为取消 FIFO 后 S01E02 与 S01E03 在浏览器释放时抢跑、实际发布顺序不再确定，因此恢复公平排队并在 `test_only_a_live_reservation_blocks_the_episode_being_published` 里加断言锁住它。用户的诉求本来也不依赖取消 FIFO：挡住他的是陈旧 `held` 占用，不是同批等待集数。第三处同类错误：把 `_assert_episode_available` 改写为“仅 ACTIVE/SCHEDULE_WAITING 或真实占用”时误删了 `other.id in self.clients / self.workers` 两个条件，`test_drama_full_access.test_finished_connection_must_close_before_another_run` 立即报错（连接尚未关闭时已允许同集抢跑）；已恢复连接独占判定，只把裸 `publishQueue.state == 'held'` 换成 `_holds_publication_channel`，使零提交残留不再锁死同一集。
- 前端同步（同日补修）：`App.tsx` 的 `episodeBusy` 也照着裸 `publishQueue.state === 'held'` 判断，于是后端放行之后成片页三个按钮仍然禁用（实例：S01E24 v016 的「标记已审」点不动）。现改为由后端下发同一结论：新增 `WorkflowRunner.tasks_for_ui()`（`api.py` 的 `GET /ai/tasks` 已切换过去），在每笔任务的 `publishQueue` 上附带 `holdsChannel = _holds_publication_channel(task)`；`frontend/src/drama/{api.ts,App.tsx}` 消费该字段，不再自行推断占用。判定只存在于响应里，不写回 `task.json`，`refresh_tasks()` 的既有语义与测试不变。
- 兼容性：同集同版本互斥（`_assert_episode_available`）保留，仍拦 ACTIVE/预约中任务、未关闭的执行器连接与真实占用，但不再把零提交残留算作占用，因此失败旧任务不会锁死同一集的新发布入口；跨账号仍共享一台 Chrome，因此活跃占用期间依旧串行；「已提交未核验」和「待确认发布页仍开着」两种情况继续阻塞，这是物理与防重复提交约束，不是排队偏好。文案由「前序发布结束后自动准备本集」改为「管理器空闲后自动准备本集」，准备失败提示补充「不会阻塞其他集数的发布」。无数据迁移，历史 `held` 记录无需改写即自动不再参与判定；`browser-abandon` 与 `mark-published` 仍是显式释放入口。本例中 CodeBuddy（ACP 执行器）发布回合因无浏览器工具而返回 `blocked/stage=browser_connection`，工作流 `publication=null` 且零上传零提交，属于可放行的未提交现场。
- 验证：`backend/tests/test_drama_concurrency.py` 新增 `test_only_a_live_reservation_blocks_the_episode_being_published` 与 `test_submitted_turn_without_receipt_still_outranks_a_clean_workflow`，覆盖未提交失败现场不阻塞、同样等待集数保持顺序、`running` 与 `attempted=true` 阻塞、工作流有 `publication.status` 时阻塞而 `publication=null` 时不阻塞、`awaiting_publish_confirm` 阻塞、改为 `abandoned` 后释放、Codex 通道未提交残留不阻塞，以及零提交残留不锁同一集、有发布意图时同集仍报 `请先处理该集原任务`。回改后并发与完全访问专项 38 项通过、全量 unittest 连续 2 遍 289 项通过（跳过 6 项）。前端补修后：并发/发布/审看相关 55 项与全量 289 项再次通过（跳过 6 项），`pnpm --dir frontend build` 通过，只读浏览器快照确认 S01E24 成片页「标记已审」`disabled=false`、两个发布按钮仍因未审看保持禁用，`GET /api/drama/ai/tasks` 返回该任务 `queueState=held / attempted=true / holdsChannel=false`，全库 `holdsChannel=true` 为空。文件：`backend/app/drama/{runner,api,manager_publication}.py`、`backend/tests/test_drama_concurrency.py`、`frontend/src/drama/{api.ts,App.tsx}`。回滚：把 `blocker` 还原为「任意 `held`/`running` 或 order 更小」的原始集合判定并删除两个新 helper，即恢复陈旧占用行为；不涉及数据与前端协议变更。

## 2026-11-05：管理器 Chrome 通道打通 AI 推荐封面并单次发布成功

- 结果：`S01E24 v016` 经管理器通道完成真实发布，回执 `status=reviewing`、`publishClickCount=1`、`verification.source=creator_ui`（作品管理显示「审核中」），`coverSelection.method=douyin_ai_recommendation` 且竖 3:4／横 4:3 均 `selected+readBack` 通过，队列 `state=done`。该通道此前从未走通封面环节，本节补齐 11-04 章节未覆盖的封面自动化。
- 根因一（站点改版）：抖音创作者中心的封面设置已改为**单弹窗两步向导**——`steps-*` 内含两个 `step-*`「设置竖封面」「设置横封面」，活动项带 `step-active-*`；AI 推荐列表为 `aiGenCoverList-* > aiGenCoverListInner-* > aiGenCoverListInnerTitle-* + aiGenCoverListInnerList-*`，生成中占位是 `container-*`（108×142）内的 `icon-*` + `text-*`「生成中」；编辑器 tabs 为「AI封面/模板/贴纸/标题/文字/滤镜」，按钮为「AI生成封面/完成/设置横封面」。旧实现假设竖横各开一次独立弹窗、并死等 `.aiCover-xxxx` 内部出现已解码 `<img>`，两条都不成立。完成后卡片**仍是 `.aiCover-*`，但图被渲染为 CSS `background-image`**（卡片内无 `<img>` 而「完成」已解禁），因此就绪判定必须同时接受 `<img>` 与 `getComputedStyle().backgroundImage` 的 `url(...)`。
- 根因二（后台节流）：发布窗口被遮挡时 Chrome 将其标记为 occluded，`document.hidden=true`，抖音的封面生成协程被冻结。实测 `Browser.getWindowBounds` 已是 `windowState:'normal'` 而 `document.hidden` 仍为 `true`，`Page.bringToFront` 亦无效——Windows 前台锁不允许后台进程抢焦点。结论：CDP 侧无法可靠解除，必须由启动参数预防。`CHROME_FLAGS` 新增 `--disable-backgrounding-occluded-windows`、`--disable-background-timer-throttling`、`--disable-renderer-backgrounding`；**这些参数只在 Chrome 启动时读取，修复后必须让专用发布 Chrome 重新拉起**（仅重启后端进程无效，这也是本次一度误判"仍在生成中"的原因）。另保留 `_keep_page_awake` 作兜底：最多每 12 秒检查一次，仅在 `document.hidden` 为真时恢复窗口状态并 `Page.bringToFront`，不依赖它解除冻结。
- 实现（`browser_channel.py` 封面区）：新增 `COVER_STEPS=('设置竖封面','设置横封面')`、`COVER_CONTROL_SELECTOR='[class*=coverControl]'`、`AI_COVER_TIMEOUT=240`、`_window_id`、`_active_cover_step`、`_wait_cover_step`，选择器一律去哈希做结构化匹配。`_open_cover(index)` 在活动步骤已等于目标标签时不重复点击，点击后等步骤条确认；`_ai_cover_list_expression(pick)` 用 `face()`/`painted()` 判定就绪并排除「生成中/生成失败/排队/登录/开通」文案；`_select_first_ai_cover` 轮询至多 240 秒，失败消息带 `total/ready/generating/modal/hidden` 计数（用于区分"真在生成"与"被冻结"；`hidden=true` 时额外指明该关闭这个 Chrome 让通道按最新参数重开——这是 CDP 唯一救不回来的失败形态），成功后等弹窗内「完成」按钮解禁作为抖音自身门禁；`_finish_cover_editor(advance_to)` 处理 promo「暂不设置」与二次确认「确定」弹窗，两步向导已推进到下一步时"弹窗仍在"视为正常不再报错。最终强门仍是 `coverControl` 读回 `count>=2` 且两图均有内容，否则不进入确认门；空步骤条按旧单步编辑器兼容。
- 排查方法约束：DOM 普查**必须限定在当前 shown modal 内**。document-wide 查询会把发布表单页的推荐封面条带和弹窗内的推荐列表混在同一结果里，本次前几轮就是这么误判类名已消失的。
- 队列判定补修：`manager_publication.browser_prepare` 的 `occupied` 仍复制了裸 `publishQueue.state in {'held','running'}`（上一节 `_assert_episode_available` 同类错误的最后一处），使别的集的历史残留让本集"重新准备"先闪一次 `queued_for_publish`；改为复用 `_holds_publication_channel`，占用判定收敛回唯一一处。
- 数据与兼容：准备记录、管理器回执、证据截图路径与字段结构不变；`LIVE_PREPARATION_STATES`、单次点击、确认门、账号冷却、同集互斥、revision 乐观锁、素材哈希、越界路径校验、Codex 发布/预约/人工登记/剪辑协议全部未变，无数据库迁移。
- 文件与验证：`backend/app/drama/{browser_channel,manager_publication}.py`、`backend/tests/test_drama_manager_publication.py`（新增 `stale_holder` 夹具与 `test_reprepare_uses_the_queue_verdict_instead_of_the_raw_held_flag`、`test_reprepare_still_queues_behind_a_live_browser_reservation`）、三份主文档。后端全量 unittest 291 项通过（跳过 6 项），管理器发布专项 15 项通过，`pnpm --dir frontend build` 通过；新 helper 在当时真实打开的编辑器上逐项现场验证（`editorVisible=true`、`activeStep="设置竖封面"`、取得 `windowId`、恢复可见后 `total:2, ready:2, generating:false`、`readBack.count=2`）。诊断脚本与日志仅在已忽略的 `tmp/`，收尾清理。
- 过程中被当场证伪的两处自身判断：①先前得出"可见性不是根因"，被新参数拉起的全新 Chrome 推翻；②第一版就绪判定要求 `<img>` 已解码，被 CDP 时间线观察者在真实完成时刻抓出（卡片仍是 `.aiCover-*`、图是 CSS 背景、「完成」已解禁），据此补 `background-image` 分支。
- 回滚：撤回封面区改写与三个 `CHROME_FLAGS` 参数、`occupied` 判定及两个新测试后重建，并重启发布专用 Chrome；已发布的 `S01E24` 回执、截图与队列 `done` 不回改，不重复上传、不重复点击。

## 2026-11-06：定时发布支持管理器 Chrome 通道与受阻发布的救援切换

- 背景与根因：一次抖音定时发布到点被派给 `codebuddy`（`transport=acp`）执行器；该执行器没有浏览器/Computer Use/creator_ui 通道，回合直接返回 `blocked/stage=browser_connection` 且 `publication=null`（零上传、零点击、零提交）。调度器只在 `dispatch_schedules` 里校验执行器可执行文件是否存在，不校验其是否具备浏览器能力，因此预约能创建、到点必然受阻；任务详情又只提供“继续发布”，续跑同一 ACP 会话只会重复失败。
- 能力扩展一（预约通道）：`scheduling.create_publish_schedules` 新增 `publish_channel ∈ {agent, manager}` 与 `auto_publish`。`agent` 通道在预约时即校验 `settings.agentId == 'codex'`，否则拒绝并提示改用管理器通道或选择 Codex；`manager` 通道要求 `browser_channel.status().chromeReady`，强制 `cover_source='douyin_recommended'`，不启动 AI 会话。schedule 记录 `publishChannel/autoPublish`，`reschedule` 保留二者。`dispatch_schedules` 到点按通道分流：`manager` 走 `_start_manager_publish(auto_publish=…)`，`agent` 维持原 `_enqueue_publication + _launch`。
- 能力扩展二（救援入口）：`manager_publication.use_manager_publication(task_id, expected_updated_at)` 把一笔已受阻的 agent 发布任务就地切到管理器 Chrome 通道（`publishChannel='manager'`、`autoPublish=False`，准备后停在确认门等待人工或按授权代点）。新端点 `POST /api/drama/ai/tasks/{task_id}/manager-publish`（复用 `BrowserTaskActionPayload.expectedUpdatedAt` 乐观锁）。`runner.settings()` 增加 `scheduledManagerPublishSupported=True` 作为能力开关。
- 共享入口重构：抽出 `_start_manager_publish(task, auto_publish, account)`，供 `publish_final_with_manager`、`use_manager_publication`、`dispatch_schedules` 复用；`_manager_prepare_work` 在 `autoPublish` 且准备到 `awaiting_publish_confirm` 时于同一 worker 内直接调 `_manager_publish_work` 完成“到点自动点击一次并核验”，`_manager_publish_work` 增加前置守卫（非授权且未到“已确认，正在发布”则退回等待人工确认，不自动点击）。
- 修复一（守卫 NameError）：`use_manager_publication` 原引用 `runner.ACTIVE`，但该 mixin 方法编译在 `manager_publication.py` 模块命名空间内，`ACTIVE` 从未定义——只有新救援路径会触发，旧测试未覆盖。改为模块内本地 `RUNNING_STATUSES = {'starting','running','waiting_for_input','stopping','queued_for_publish'}`，避免 `runner ↔ manager_publication` 循环导入。
- 修复二（attempted 语义）：`attempted` 在 agent 发布回合“开始执行”时即置真（`runner.py` 回合起始处），并不表示平台已提交。原救援守卫 `if attempted: raise` 会误拒本次正是要救的 `browser_connection` 场景（真实 E73 即 `attempted=True` 但 `publication=null`）。改为 `if attempted and not _turn_proved_no_submission(task): raise`——`_turn_proved_no_submission` 以磁盘工作流 `publication.status` 为空且无管理器点击记录作为“确未提交”的证据，既放行浏览器受阻救援，又拦住真正已提交待核对的任务，杜绝重复发布。
- 前端：`PublicationSchedules.tsx` 预约抽屉新增“发布通道”`Radio.Group`（AI 执行器会话 / 管理器专用 Chrome，后者在 `scheduledManagerPublishSupported && browserChannel.chromeReady` 才可选）、管理器通道下新增“到点自动点击发布”`Switch`（`autoPublish`）、封面来源锁定为抖音推荐且禁用、仅 `agent` 通道渲染 `AiModelFields`；`create()` 依通道传 `publishChannel/autoPublish`。`Automation.tsx` 任务详情新增 `managerRescuable`（非管理器、`target=publish`、非活动/完成/预约态、`stage==='browser_connection'`）与 `managerRescue()`；`managerOnlyRescue`（非 Codex 执行器的浏览器受阻）时用“改用管理器发布”取代无效的“继续发布”，Codex 浏览器受阻仍保留续跑/桌面接管；任务行显示“定时 · 管理器发布 / 管理器发布”。`api.ts` 补 `PublishSchedule.publishChannel/autoPublish`、`AiTask.publishChannel/autoPublish`、`AiSettings.scheduledManagerPublishSupported`。
- 数据与兼容：仅新增可选字段，历史任务与预约无需改写；单次点击、确认门、账号冷却、同集互斥、revision 乐观锁、素材哈希、越界路径校验、Codex 发布/预约/人工登记/剪辑协议全部未变，无数据库迁移。
- 文件与验证：后端 `manager_publication.py`、`scheduling.py`、`api.py`、`runner.py`；前端 `api.ts`、`PublicationSchedules.tsx`、`Automation.tsx`；测试 `test_drama_manager_publication.py`（新增 `agent_stall_task` 夹具与两条救援守卫用例：`attempted=True` 且未提交→放行、已记录提交→拒绝）、`Automation.test.tsx`、`PublicationSchedules.test.tsx`。后端全量 unittest 293 项通过（跳过 6 项），前端 69 项测试 + TypeScript + Vite 构建通过。
- 实测：`S01E73 v001` 经救援切管理器通道，首次准备在 240s 内未取得 AI 推荐封面而安全停在点击前（未提交、现场保留），一次“重新准备”后 `awaiting_publish_confirm`（竖 3:4/横 4:3 均 `selected+readBack`），按授权代点确认发布，`creator_ui` 核验“审核中”、`publishClickCount=1`、回执与 4 张证据截图落盘、队列 `done` 释放。
- 能力扩展三（一键全自动，同日追加）：应“点管理器发布即自动补齐缺失文案并直接发布、不要再阻断”的诉求，`publish_final_with_manager` 去掉建任务前的 `validate_publishing_copy` 硬抛错，新增 `auto_publish: bool = True`（`ManagerPublishPayload.autoPublish` 透传），成片页“管理器发布”默认全自动。`_start_manager_publish` 在置好队列/字段后判 `copy_missing(state)`：缺文案时经新 helper `_begin_manager_copy_fill` 先起一轮本机 Agent 补文案（`stage='AI 补齐发布文案'`、`copyFill.state='running'`、写 `result-schema.json`、`_manager_launch('copy_fill')`，此步不开 Chrome、不占用真实浏览器现场），补齐成功后 `_manager_copy_fill_work` 自动转 `_manager_prepare_work`，`autoPublish` 下再自动点击发布一次并核验；本机 Agent 未就绪则 `blocked/stage='等待补齐发布文案'`、`copyFillAvailable=True` 并给出配置指引，绝不空文案打开 Chrome。`use_manager_publication` 同步去掉 pre-emptive 文案抛错，救援也走同一自动补齐链（仍 `autoPublish=False`，补后停在确认门）。`_start_manager_publish` 的 stage/message 区分“定时”与“手动全自动”（`scheduled=bool(task['schedule'])`），手动全自动文案为“管理器自动发布”。安全边界不变：单次点击、已有提交/点击记录不重复、账号冷却、同集互斥、越界路径校验全部保留。前端 `Finals.tsx` 成功提示与通道说明改为“缺文案自动补齐、准备完成后自动点击发布一次并核验”。测试 `test_drama_manager_publication.py`：`create_task` 增 `auto_publish` 形参（默认 `False` 保留确认门用例），原 `test_publish_manager_rejects_missing_copy_without_creating_a_task` 改为 `test_publish_manager_auto_fills_missing_copy_before_publishing`（缺文案→建任务、`autoPublish=True`、首 worker 为 `copy_fill`、不起 agent 发布），新增 `test_publish_manager_blocks_when_copy_missing_and_no_agent_ready`（无就绪 Agent→`blocked`+`copyFillAvailable`）。后端全量 unittest 由 293 增至 294 项通过（跳过 6 项），前端 69 项 + TypeScript + Vite 构建通过。
- 缺陷修复（一键全自动浏览器锁死锁，同日追加）：实测 `S01E28` 一键全自动时，补文案→准备均成功、进入“已确认，正在发布”后 `browser_channel.publish` 却 20 分钟不推进（磁盘准备记录停在 `awaiting_publish_confirm`、`publishClickCount=0`、无日志、Chrome 空闲）。根因是 `runner.browser_lock` 原为不可重入的 `threading.Lock()`，而 `autoPublish` 链由 `_manager_prepare_work` 持锁（`with self.browser_lock`）后在 `_manager_prepare_work` 内**同线程内联**调用 `_manager_publish_work`，后者再次 `with self.browser_lock` 自锁死；手动“确认发布”走 `_manager_launch('publish')` 新线程单次取锁故从不触发，单元测试又 mock 掉 `_manager_launch`/worker 而漏检。修复：`runner.py` 将 `browser_lock` 改为 `threading.RLock()`，允许 prepare→publish 同线程连续持有浏览器槽位（跨线程仍严格串行一次 Chrome 操作），语义与占用判定不变。新增回归用例 `test_auto_publish_chains_prepare_into_publish_without_deadlock`（真实起线程跑 `_manager_prepare_work`→内联 publish，join 超时即判死锁，修复前必挂、修复后 `completed`）。后端全量 unittest 由 294 增至 295 项通过（跳过 6 项）。重启后端后 `S01E28 v016` 经一次准备封面 240 秒未就绪而安全停在点击前（`state='failed'`、未提交、可重试），放弃旧草稿后重新一键全自动：准备就绪→自动点击一次→核验“审核中”，`publishClickCount=1`、队列 `done` 释放，验证死锁修复与全自动链贯通。单次点击、确认门、账号冷却、同集互斥、越界校验等边界全部保留；`Lock`→`RLock` 属放宽，不破坏既有正确用法。
- 回滚：还原上述后端/前端/测试文件即可（`browser_lock` 改回 `threading.Lock()` 即恢复旧行为，但一键全自动会重新死锁），无数据迁移；已发布的 `S01E73`、`S01E28` 回执、证据与队列 `done` 不回改，不重复上传、不重复点击。详见《功能说明与扩展指南》《README》同日期章节。

## 2026-11-06：抖音推荐封面超时自动回退 OpenAI 生图并上传

- 背景与根因：`S01E27` 用户体感“还是阻断了后续”，实为管理器 Chrome 通道在 `_set_recommended_covers` 处等满 `AI_COVER_TIMEOUT=240` 秒仍未取到抖音 AI 推荐封面而抛 `ChannelError`，使整条 `prepare` 硬失败、每次白等 240 秒。队列层并非锁死（`/api/drama/ai/tasks` 显示该集 `blocked/q=held/att=False/holdsChannel=False`），问题只在封面环节把一次可恢复的超时放大成整集准备失败。
- 能力设计：把“推荐封面超时”从失败改为可回退。`browser_channel.prepare` 新增可选形参 `cover_fallback`（签名 `(episode_dir) -> {portrait:{path,sha256}, landscape:{path,sha256}} | None`）。封面块捕获 `ChannelError` 后：`cover_fallback is None` 时如实 `raise`（旧行为完全保留，未开启回退的用户零影响）；否则先 `_dismiss_cover_editor(cdp)` 关掉卡住的弹窗，调用 `cover_fallback(episode_dir)` 生成横竖两张，成功后 `_set_uploaded_covers(...)` 上传进封面编辑器并继续走到 `awaiting_publish_confirm`，`record.coverSelection.fallbackFrom` 记录原始超时消息（截断 200 字），回退生图自身异常则合并抛出 `回退生图也失败：{gen}`。回退成功时 `record.coverSource='openai_generated'`、`coverSelection.method='openai_generated_upload'`。
- 生图来源：后端直连 OpenAI Images API（复用 `llm_client.OpenAICompatibleClient`，新增 `generate_image(prompt, model, size, timeout)` POST `{base_url}/images/generations`，`gpt-image-1` 走 `b64_json` 之外的 url 分支自行下载，其余模型带 `response_format=b64_json`）。新模块 `backend/app/drama/cover_image.py` 负责：`normalize/availability/public_config/update` 管理加密设置，`generate_pair` 渲染最近的高/宽画布（竖 `1024x1536`、横 `1536x1024`）后用 Pillow 居中裁剪到抖音封面比例（竖 3:4、横 4:3），写入 `{episode}_管理器回退封面_{竖版_3x4|横版_4x3}_{version}.png`。视角提示词 `COVER_PROMPT` 按用户诉求固定为“坐着的男主第一视角仰视俯身靠近工位的女同事，灰色职业裙装＋黑色透肉丝袜长腿与高跟鞋脚部位于前景、浅景深、写实办公喜剧感”，`GENERATION_TIMEOUT=150`。已提示用户该尺度存在抖音审核风险，用户仍选择按原描述生成。
- 凭证与配置：API Key 用 `CredentialManager`（Fernet）加密，主密钥与 LLM provider 同源（`data-dir/credential.key`，经 `local_credential_key.ensure_local_credential_key`）。配置块存于 `library.config['ai']['coverImage']`（`enabled/baseUrl/model/apiKeyEncrypted`，默认关闭、`baseUrl=https://api.openai.com/v1`、`model=gpt-image-1`）。`public_config` 只回显掩码 key（`hasApiKey/apiKeyMasked`）与 `defaultPrompt`，绝不回传明文；`update` 去 `Bearer ` 前缀后加密，支持 `clearApiKey`。`manager_publication._manager_cover_fallback(task)` 在未启用/Key 缺失/主密钥不可用时返回 `None`（即不注册回退、维持旧硬失败），可用时返回调 `generate_pair` 的闭包并作为 `cover_fallback` 传入 `browser_channel.prepare`。
- API 与前端：`runner.settings()` 增加 `coverImageFallbackSupported=True` 与 `coverImage`（`public_config`），新增 `save_cover_image_settings`。`api.py` 增 `CoverImageSettings` 模型与 `GET/PUT /ai/cover-image`。前端 `api.ts` 补 `CoverImageSettings` 类型与 `AiSettings.coverImage/coverImageFallbackSupported`；`Automation.tsx` 的 AI 设置弹层在 `coverImageFallbackSupported` 为真时新增封面回退区块（`Switch enabled`、`Input baseUrl`、`Input model`、`Input.Password apiKey`＋掩码提示与保存），沿用现有 `Alert title/description` 约定。
- 边界与兼容：未开启回退时行为与改前逐字节一致（超时仍 `raise`）；开启后仍停在“确认发布”门前，不自动点击、不改动单次点击、账号冷却、同集互斥、`browser_lock` 可重入语义、`coverControl` 双图读回强门、素材哈希与越界路径校验。`/api/standalone`、smart-edit、`zly-edit` 协议与数据库无迁移，历史任务无需改写；生图只写本集 `07_质检/抖音发布/`，不触碰抖音之外用户文件。
- 生图不持浏览器锁（同日追加，修复回退反而跨集阻断）：`prepare` 整段跑在 `_manager_prepare_work` 的 `with self.browser_lock` 内，而 `cover_fallback` 的 OpenAI 生成是纯 HTTP 且每张最多 150 秒共两张——若持锁生成，一次封面超时会独占浏览器槽位最长约 240s+300s≈9 分钟，把“不阻塞其他集数”的承诺反噬成跨集阻断。修复：`manager_publication._manager_cover_fallback` 返回的闭包在调 `cover_image.generate_pair` 前 `self.browser_lock.release()`、`finally` 里 `self.browser_lock.acquire()`。`browser_lock` 是 `RLock` 且 prepare 只获取一次，故 release 归零即向其他集数开放槽位，生成完再重新获取后才继续 `_set_uploaded_covers` 上传；抖音发布 tab 与 targetId 在持锁间隙保持打开（与 `publish` 跨锁续接同一 tab 的既有模式一致），重新获取时串行恢复上传，占用判定与所有安全边界不变。回归用例 `test_fallback_releases_browser_lock_during_generation` 真起线程，在生成回调内断言另一线程能以 `acquire(timeout=2)` 抢到锁。
- 已知边界：回退上传依赖抖音封面编辑器“上传封面”标签与图片 `file input`（经 `DOM.setFileInputFiles`＋结构化 `data-zly-cover-input` 标记＋裁剪确认），离线无法验证选择器，需在真实打开的封面编辑器现场核对一次；改动 Python 后需重启后端才生效。
- 文件与验证：新增 `backend/app/drama/cover_image.py`、`backend/tests/test_drama_cover_fallback.py`；改 `backend/app/llm_client.py`、`backend/app/drama/{browser_channel,manager_publication,runner,api}.py`、`frontend/src/drama/{Automation.tsx,api.ts}`。`test_drama_manager_publication.py` 三处 `fake_prepare` 同步加 `cover_fallback=None` 形参。后端全量 unittest 由 295 增至 305 项通过（跳过 6 项，新增 10 项封面回退用例：设置默认关闭/加密/缺 Key 不可用、`generate_pair` 产出比例正确的两张/不可用抛 `LlmError`、`prepare` 超时无回退仍失败/有回退则上传并 `awaiting_publish_confirm`+`coverSource=openai_generated`、runner 门控禁用返回 `None`/可用返回 callable、回退生图期间释放 browser_lock 使其他线程可抢锁），前端 69 项测试 + TypeScript + Vite 生产构建通过。
- 回滚：删除 `cover_image.py` 与其测试、还原 `llm_client.generate_image`、把 `browser_channel.prepare` 的 `cover_fallback` 参数与封面 `try/except` 分支、`manager_publication._manager_cover_fallback`、`runner`/`api`/前端的 `cover-image` 端点与设置区块一并撤回即可；因未开启时零行为差异，也可仅保留代码而不启用。已发布任务回执、证据与队列 `done` 不回改。

## 2026-11-07 管理器发布从已保存文案继续

- CodeBuddy ACP 正常结束回合时可能在 JSON 前附带说明。补文案 worker 在回合完成或缺少结构化结果时校验本集本版工作流的标题和简介，满足条件便进入发布准备。Agent 明确请求处理、主动停止或文案仍缺失时结束本次补齐并记录原因。
- `browser-prepare` 对历史受阻任务复用已保存文案，缺失时走既有补齐 worker。准备和提交分别核对本版工作流、成片和既有发布状态。已有点击记录须先核对结果。排队期间等待逻辑槽位，轮到后再持有 `browser_lock`，使当前槽位的任务可以确认和释放。
- 修改 `backend/app/drama/manager_publication.py`、`runner.py`、`publication.py`、`frontend/src/drama/Automation.tsx` 及管理器发布和 ACP 夹具测试。保留 `browser-prepare` 与 `fill-copy` 请求格式，原任务读取后即可重试。回滚时撤回本节代码与测试，重新启动对应构建，保留磁盘工作流及发布回执。

## 2026-11-11 管理器发布通道不再接管占用端口的其他浏览器

- 现场与原因：S01E72 v001 连续三次在准备阶段报“管理器 Chrome 尚未登录抖音创作者中心”，每次约 2 秒即失败，但管理器配置目录里的抖音登录态其实仍然有效。实测根因是别的工具留在本机的无头 Chrome（`--headless=new --user-data-dir=…\Temp\zly-admin-shot`）占用了管理器记录的 CDP 端口 9333：旧 `status()` 只要该端口 `/json/version` 有响应就判定通道在运行，`launch()` 因此直接跳过，`prepare` 便在这个临时配置目录里开标签页，看到的自然是登录页。
- 修复：新增 `publish-chrome.cdp-id` 记录本次启动的浏览器端点 id，`status()` 仅在端点 id 一致且 UA 不含 `HeadlessChrome` 时才算“管理器 Chrome 在运行”；端口被他人占用时改报 `portBusy`，`launch()` 另选空闲端口自己启动。旧安装首次读取时自动收养一次并落盘 id，不需要手工清理。
- 验证：新增 `backend/tests/test_drama_browser_channel.py`（无头占用、端点不一致、端点一致、旧安装收养、端口被占用后换端口启动、陈旧 id 被覆盖，共 6 项），后端全量 unittest 313 项通过（跳过 6 项）。现场实测：修复前 `running=false / portBusy=true`，`launch()` 在 50296 打开自有 Chrome，上传页读到文件输入框（已登录）。
- 边界与回滚：不改 API、数据库、发布回执、单次点击门与队列语义，历史任务无需改写。回滚即撤掉 `_own_instance`/`publish-chrome.cdp-id` 校验，恢复“端口有响应就算运行”。已知边界：若占用端口的是**有头**外部 Chrome 且尚无 id 记录，旧安装的“自动收养”会把它当成自有浏览器；已落盘 id 或新装机器不受影响。

## 2026-11-12 开发版启动器遍历全部 Python 候选并输出逐项失败原因

- 现场：双击 `启动漫剧管理开发版.bat` 报「找不到具有后端依赖的 Python 3.10+」，但本机 `E:\anaconda3\python.exe` 已装齐 `backend/requirements.txt`。原因是 `desktop-drama-manager/dev.mjs` 的 `pythonCommand` 只测 PATH 上的第一个 `python`：本机三套解释器（`E:\anaconda3` 齐全、`E:\python` 缺 cryptography、Python312 缺 fastapi）同时存在，PATH 顺序只要把后两者排在前面就整体判失败，且报错不说明是哪个解释器缺什么。
- 修复：候选顺序改为 `--python` / `ZLY_DRAMA_PYTHON` → `.venv-build` → 根 `.venv` → PATH 上全部 `python.exe`/`python3.exe`（按 PATH 顺序、大小写不敏感去重，零字节 WindowsApps 别名排到最后避免误弹应用商店）→ `py`。门禁从 4 个包扩到后端全部顶层依赖（`fastapi,uvicorn,cryptography,pydantic,multipart,requests,watchfiles`＋Pillow）并保留 3.10 断言，单次检查超时放宽到 30 秒以容纳冷启动；全部失败时错误信息逐行列出每个候选及其原因（文件不存在／缺少包名／版本过低）。
- 边界与回滚：不改端口、API、数据目录与启动顺序，显式 `--python` 仍只验证指定解释器；回滚还原 `pythonCommand` 旧实现即可。
- 验证：`node --check desktop-drama-manager/dev.mjs` 通过；临时脚本（`tmp/`，已清理）实测三种 PATH——当前环境、用户 PATH 前置（Python312→`E:\python`→anaconda）、无可用解释器，分别解析到 `E:\anaconda3\python.exe`、回退后同样解析到 anaconda、并输出三候选的逐项失败原因；显式传入 anaconda 正常、显式传入缺依赖的 Python312 报「缺少 Python 包 fastapi」。

## 2026-11-13 管理器发布失败后可直接手动登记已发布

- 现场：S01E76 v001 管理器通道在抖音 AI 推荐封面阶段超时，`browserPreparation.state='failed'`、零点击、队列 held，任务页只有“重新准备/放弃本次准备”；用户自行发布后没有登记入口，队列无法按已发布释放。
- 调整：`Automation.tsx` 的 `canMarkPublished` 不再要求管理器通道先有点击记录，仍要求目标为 publish、已进入发布阶段、非活动状态、未人工确认、未进入会话清理，且发布队列未 `done`。管理器提示卡新增“手动标记已发布”按钮，复用 `POST /api/drama/ai/tasks/{id}/mark-published` 与现有确认弹窗；没有点击记录时弹窗额外提示必须已在创作者中心确认真实发布，登记后任务结束、队列释放，不会再自动点击。
- 边界：后端 `manual_publication` 协议、活动连接保护、版本/时间乐观锁、回执与工作流写入、点击门、单次点击和队列协调均不变；`starting`/`queued_for_publish` 等准备或排队状态仍不显示入口。非管理器任务继续使用“其他处理”菜单。
- 文件与验证：改 `frontend/src/drama/Automation.tsx` 与 `Automation.test.tsx`；`pnpm --dir frontend build` 通过（71 项测试、TypeScript、Vite 生产构建）。回滚：恢复 `(!managerTask || managerClicked)` 并移除提示卡按钮。

## 2026-11-15 外部导入成片可登记工作流后发布

- 现场：S01E0 的成片是从外部直接导入的（放在 `03_交付成片/<集号>/`），没有 `06_后期工程/工作流/` 工作流记录，成片页显示“未关联本版工作流，请先通过 AI 制作登记成片”，标记已审、AI 发布、管理器发布全部不可用。
- 调整：`final_review.review_final` 在 `workflowSha256` 为空时走导入登记分支：校验该文件确为工作流未登记的本集成片（`final_path` 的目录/格式/存在校验）、同集无活动任务后，`register_imported_final` 在 `02_分集制作/<集号>/06_后期工程/工作流/` 原子创建最小工作流记录（`project/episode/version/status=ready_for_review/source={type:external_import,registeredBy:manager_user}/finalVideo={path,sha256,size,mtimeNs}/publishing/covers/options`），随后按既有流程保存 `humanReview`。版本取文件名 `vNNN`；文件名无版本时按既有工作流文件取下一个空闲版本（`imported_version`）。该版本已有工作流但不登记此文件时报“本集该版本已有工作流记录，但未登记本成片”；已登记成片仍必须走原乐观锁流程。发布、封面、文案、队列、核验全部复用原链路，无需改动。
- API：`ReviewFinalPayload` 的 `workflowSha256`/`sha256` 允许为空（`^$|^[a-f0-9]{64}$`）；带工作流哈希的请求行为不变，空 `sha256` 在非导入分支因 `digest(path) != ''` 拒绝。
- 前端：`Finals.tsx` 对未登记成片启用“标记已审”（审看请求发送空 `workflowSha256`），卡片提示“外部导入的成片：点击‘标记已审’后，管理器会登记本版工作流记录……审看后即可发布”；发布按钮仍需审看通过后可用。新增提示：另一工作流已占用该版本但未登记本成片时禁止登记。
- 边界：登记只写新工作流文件，不覆盖既有记录；扫描、乐观锁、同集互斥、质检放行、`03_交付成片` 路径边界均保持。AI 侧（local-drama-workflow 技能）按既有发布回合读写该记录补齐 `publishing` 与封面。
- 文件与验证：改 `backend/app/drama/{final_review.py,api.py}`、`frontend/src/drama/Finals.tsx` 及两处测试。`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 317 项通过（跳过 6 项，新增 `ImportedFinalCase` 4 项：登记+审看+发布、无版本自动分配、版本冲突/重复登记拒绝、活动任务阻断）。
- 回滚：还原 `final_review.py` 的导入分支与 `api.py` 的 payload 约束、恢复 `Finals.tsx` 旧禁用逻辑即可；已登记的最小工作流记录是真实本集文件，回滚代码不删除用户数据。

## 2026-11-15（同日补充）定时发布可为缺账号的版本登记发布账号

- 现场：外部导入的 S01E01 v002 成片已审看，但定时发布下拉显示「v002 · 不可预约」。原因是 `schedule_snapshot` 在入队校验前要求 `publishing.account`（发布队列按账号预留冷却与一致性），而新登记的导入工作流 `publishing` 为空；本项目此前的版本也没有账号，只能先跑一次发布任务才能预约，形成死结。
- 调整：`publication.publishing_account` 改抛 `AccountRequired(ValueError)`；`publish_options` 对仅缺账号的版本返回 `needsAccount: true`（其余阻断仍为不可预约），并新增 `knownAccounts`（来自管理器任务记录的 publishQueue/schedule snapshot 账号与本项目就绪版本账号）。`create_publish_schedules` 的 entry 支持可选 `account`（≤80 字）：工作流无账号时经 `publication.register_publishing_account` 原子写入 `publishing.account` 并记 `accountRecordedBy=manager_user`；已确定账号时按 `account_key` 归一化比对，相同则沿用、不同则报「工作流已确定发布账号」。响应结构改为 `{episodes, knownAccounts}`。
- 前端：`PublicationSchedules.tsx` 对 needsAccount 版本可选中并在行内显示「发布账号」AutoComplete（建议 knownAccounts，必填）；预约请求携带账号；`unavailable` 与默认版本选择按 ready ∪ needsAccount 判定。
- 边界：登记账号是用户显式选择，发布回合仍核对工作流账号与 Chrome 登录一致，不一致安全停止；已确定账号不可被预约请求改写；`reschedule`、队列、冷却、快照哈希校验不变。
- 文件与验证：改 `backend/app/drama/{publication.py,scheduling.py,api.py}`、`frontend/src/drama/{PublicationSchedules.tsx,api.ts,drama.css}` 及测试。后端 318 项通过（新增缺账号登记用例），`pnpm --dir frontend build` 73 项通过。
- 回滚：还原 publish_options 返回旧列表、去掉 entry.account 与 AutoComplete 即可；已写入的 publishing.account 是真实用户决定，保留不回删。

## 2026-11-15（同日补充）排队状态的管理器提示卡不再宣称"正在准备"

- 现场：定时任务（JS名场面 S01E01 v002，07:20 入队）排在前一集未核对发布结果的 held 占用之后，`queued_for_publish` 下提示卡标题却显示"正在准备管理器发布页"、描述显示"管理器会在专用 Chrome 中上传成片…"，与同页"等待发布队列/排队待发布"矛盾。
- 根因：`Automation.tsx` 的 `managerPreparing` 为了保留排队任务"取消管理器发布排队"按钮的可见性，把 `queued_for_publish` 与 `starting` 一并纳入；提示卡标题/描述直接复用该标记，没有区分"排队中"与"准备中"。后端队列判定（`_holds_publication_channel`、`_publication_blocker`）本身正确——前置任务点击过发布且结果未核对时继续占道是防重复发布的设计。
- 调整：仅改前端文案分支——标题在 queued 状态显示"已排队等待发布"，`!preparation?.state` 描述在 queued 状态显示"本集还在发布队列中等待，尚未开始准备。轮到后管理器会在专用 Chrome 中上传成片…"；`managerPreparing` 本身与按钮可见性不变。
- 文件与验证：`frontend/src/drama/{Automation.tsx,Automation.test.tsx}`（新增 `does not claim active preparation while a manager publication is still queued`）；`pnpm --dir frontend build` 74 项测试 + TypeScript + 生产构建通过，后端无改动。
- 回滚：还原标题三元分支与描述条件即可，不涉及数据与协议。

## 2026-11-15（同日补充）成片页直发支持补填发布账号

- 现场：项目“AI 创作”S01E01 的 `S01E01_解说版_v002.mp4` 已审看（17:15 由审看流程登记最小工作流），点“管理器发布”同步抛 `AccountRequired`（`manager_publication.publish_final_with_manager` 读取 `publishing.account`）。该路径没有原会话可续，原文案“请补充账号后继续原会话”指向死路。
- 调整：两条成片直发入口（`final_review.publish_reviewed_final`、`manager_publication.publish_final_with_manager`）新增可选 `account`（≤80 字）：工作流无账号时经 `publication.register_publishing_account` 原子写入并记 `accountRecordedBy=manager_user`，随后重读工作流继续原校验；仍缺账号时抛新常量 `publication.ACCOUNT_REQUIRED_FINALS`（“请在发布账号中填写本剧账号后发布”）。`register_publishing_account` 的既有冲突语义（已确定账号不可改写）保持。API 载荷 `PublishFinalPayload/ManagerPublishPayload` 增加 `account` 字段。
- 前端：`library.py` 工作流条目新增 `publishingAccount`；`Finals.tsx` 对已审且工作流缺账号的成片显示行内“发布账号”AutoComplete（建议来自 `publish-options` 的 `knownAccounts`），随两个发布请求提交；已有账号的成片不显示输入框。
- 边界：登记账号是用户显式选择；发布回合仍核对工作流账号与 Chrome 登录一致，不一致安全停止；同集互斥、乐观锁、点击门、队列协调不变。成片页拉取 `publish-options` 仅用于账号建议。
- 文件与验证：`backend/app/drama/{publication.py,final_review.py,manager_publication.py,api.py,library.py}`、`frontend/src/drama/{Finals.tsx,api.ts}` 及测试。后端 320 项通过（新增 `test_direct_publish_can_register_a_missing_publishing_account`、`test_manager_publish_can_register_a_missing_account`，更新导入成片用例），`pnpm --dir frontend build` 75 项通过。
- 回滚：还原两个直发函数的 account 分支、载荷字段与 Finals 输入框即可；已写入的 publishing.account 是真实用户决定，保留不回删。

## 2026-11-15（同日补充）超长发布标题的自愈重试

- 现场：项目“AI 创作”S01E01 v002 管理器发布准备失败——AI 补文案拟定的标题 36 字超过抖音 30 字上限（`browser_channel._fill_title` 校验），任务 blocked，唯一出路是人工手改工作流 JSON。
- 根因：`_fill_copy_prompt` 与发布回合提示词只写“遵守平台与项目规范”，未写明字数硬限；`browser_prepare` 的补文案路由只看 `copy_missing`，已登记但超限的标题直接进 Chrome 准备并失败。
- 调整：`publication` 新增 `COPY_TITLE_LIMIT = 30` 与 `title_over_limit(state)`；两条补文案提示词写明标题 30 字、简介含话题 1000 字硬限并要求登记前读回核对字数、超限先压缩副题或去掉目录名前缀；`browser_prepare` 把“缺失或超限”一并路由到 `_begin_manager_copy_fill`（无 Agent 时分别明确提示）；`_manager_copy_fill_work` 完成校验在 copy_missing 之外增加超限分支，失败闭合并提示按字数要求重试。
- 边界：Chrome 侧 `_fill_title/_fill_description` 的最终校验保持为最后防线；不改写发布回执、账号、封面与队列协调；标题措辞仍由 AI 按项目文案规范拟定，超限时保留有效信息压缩，不截断成病句。
- 文件与验证：`backend/app/drama/{publication.py,runner.py,manager_publication.py}`、`backend/tests/test_drama_manager_publication.py`（新增 3 项用例）。后端 323 项测试通过，前端无改动。
- 回滚：还原 title_over_limit 路由与提示词字数句即可；已改短的标题是真实内容决定，保留不回删。
- 界面细节：`managerCopyFilling` 运行时提示卡降级为 info 并隐藏 `preparation.lastError` 旧记录（`frontend/src/drama/Automation.tsx`）。

## 2026-11-17 macOS 制作与发布能力

- 原因：源码、启动器、打包脚本和数据路径此前按 Windows 写死（`.bat`、`python.exe`、`%LOCALAPPDATA%`、NSIS、`taskkill`）。换到 mac 后开发版直接报“找不到 Python”，`daemon.rs::data_dir()` 在缺少 `LOCALAPPDATA` 时回退到 `env::temp_dir()`，导致 `zly-edit` 与桌面端数据目录分叉；发布用 Chrome 只认 Windows 安装路径，制作与发布链路无法成立。
- 数据目录：新增 `backend/app/platform_paths.py`：Windows `%LOCALAPPDATA%`、macOS `~/Library/Application Support`、Linux `$XDG_DATA_HOME` 或 `~/.local/share`。`app/config.py`、`app/standalone/bootstrap.py`、`drama_main.py` 与 Rust `daemon.rs::data_dir()` 共用同一规则，CLI 与桌面端不再分叉。
- GUI PATH：macOS 从 Finder 启动不继承登录 shell 的 PATH，`configure_environment` 在 `shutil.which` 之前补 `/opt/homebrew/bin`、`/usr/local/bin`、`~/.local/bin`、`~/.codex/bin`、`~/Library/pnpm` 等（只补存在且未出现的目录，可重复调用）。FFmpeg、PowerShell 与 Agent CLI 因此可被发现。
- 进程与文件：`daemon.rs::process_is_running` 在 unix 用 `libc::kill(pid, 0)`（`EPERM` 视为存活），替换原先“非 Windows 恒为 true”；开发版监督进程校验、`clear_stale_development` 与“该目录已有其他引擎”判定在 mac 上按真实进程状态工作。`reveal_path` 在 macOS 用 `open -R` 在 Finder 中定位。
- Agent：`agents.discover` 统一按 `codex.exe`/`codex.cmd`/`codex` 查 PATH，再回退平台安装目录（Windows `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin`，macOS `~/.codex/bin`）；`runner.discover_codex` 复用同一实现，删除重复的 Windows 硬编码。
- 发布通道：`browser_channel.chrome_candidates` 增加 `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` 与 `~/Applications/...`，并补 `google-chrome` 名称探测；专用配置目录、CDP 端口文件、登录态与回执协议不变。
- 启动与打包：`dev.mjs` 按 `path.delimiter` 解析 PATH、按平台探测 `python3`/`python` 与 `.venv-build/{bin,Scripts}`、按平台命名探测 FFmpeg、默认数据目录改为平台路径、缺 Rust 时区分 MSVC 与 Xcode CLT 提示。新增根目录 `启动漫剧管理开发版.command`、`启动漫剧管理.command`，`desktop-drama-manager/build-mac.sh`（PyInstaller sidecar → `zly-edit-<host>` → Tauri `.app`/`.dmg`），以及 `src-tauri/tauri.mac.conf.json`（`targets=["app","dmg"]`、mac 资源清单、`minimumSystemVersion 11.0`、ad-hoc 签名）。Windows 的 `build.ps1`、`tauri.conf.json` 与 NSIS 配置未改。
- 新建剧目：`library.create_project` 继续调用工作区标准 `tools/新建剧集.ps1`（只用 `New-Item`/`Copy-Item`/`[IO.Path]`，PowerShell 7 在 mac 可执行）；缺 PowerShell 时按平台提示 `brew install --cask powershell`。
- 边界：HTTP 协议、数据库结构、任务与发布回执、账号/封面/核验门、完全访问与越界校验均未改；未签名构建仅供本机使用，分发需 Developer ID 与公证；外部技能内容与 Agent 登录不在仓库内。
- 文件：`backend/app/platform_paths.py`（新增）、`backend/app/{config.py,standalone/bootstrap.py}`、`backend/drama_main.py`、`backend/app/drama/{agents,runner,browser_channel,library}.py`、`backend/tests/test_platform_paths.py`（新增）、`desktop-drama-manager/{dev.mjs,build-mac.sh}`、`desktop-drama-manager/src-tauri/{Cargo.toml,tauri.mac.conf.json}`、`src-tauri/src/{daemon.rs,lib.rs}`、`启动漫剧管理开发版.command`、`启动漫剧管理.command`、`frontend/src/drama/Automation.tsx`、`.gitattributes`、`.gitignore`、`docs/MACOS.md`（新增）及 README、本快照与《功能说明与扩展指南》。
- 验证：Windows 上 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 336 项通过（跳过 6 项；新增 13 项平台路径用例，覆盖三平台数据目录、GUI PATH 去重、Chrome/Agent 候选与回退）；`pnpm --dir frontend build` 75 项测试 + TypeScript + 生产构建通过；Windows `cargo check --bins` 通过，macOS cfg 分支另以 `aarch64-apple-darwin` 独立 crate 完成 type-check。完整 `cargo check --target aarch64-apple-darwin` 在 Windows 主机上因缺少 macOS 交叉编译器（`cc`）在中途的 C 构建脚本处失败，属工具链限制；mac 实机按 `docs/MACOS.md` 复验。
- 回滚：还原上述平台分支即恢复 Windows-only 行为；数据目录无迁移脚本，回退时把 `~/Library/Application Support/com.zly.dramamanager` 拷回 `%LOCALAPPDATA%` 即可，SQLite 与任务记录格式未变。仅回退打包可删除 `tauri.mac.conf.json` 与 `build-mac.sh`，不影响开发版。

## 2026-11-18 删除视频并同步清理关联记录

- 需求：分镜选片与成片页此前只有查看入口。坏 take、试生成成片或外部导入的错误成片只能手动删文件，列表仍以“本地未找到”长期保留，生成记录、选片和工作流继续指向不存在的文件。
- API：新增 `DELETE /api/drama/projects/{project_id}/episodes/{episode}/videos/{file_id}`，无请求体，成功返回刷新后的本集 Detail，并额外带 `deletion` 回执摘要。只接受本集已登记且 `kind` 为 `video` 或 `final` 的文件；删除前重新扫描本集，要求目标为普通文件且位于本集制作目录或 `03_交付成片/<集号>/`，不接受符号链接、目录外路径或已不在本地的文件。
- 关联清理：物理删除视频文件，并清理空的版本子目录；重写 `03_生成方案` 下含 `outputs` 的 JSON，移除 `path` / `localPath` 指向该文件的条目，其他 take、镜头与批次保留；若视频是本版工作流的 `finalVideo`，删除该工作流 JSON；路径命中 `00_项目管理/成片保留记录.json` 当前采用项时移除该集条目；从本集选片移除对应 `fileId` 并递增 `revision`；在 `02_分集制作/<集号>/06_后期工程/清理/<集号>_素材删除记录.json` 追加删除回执，记录原路径、文件名、SHA-256、字节数、资产 ID、take 及被清理的生成记录/工作流/选片/账本清单。
- 守卫：发布中、待核对、已发布或已替代的成片拒绝删除（`publication.status ∈ PENDING_PUBLICATION`、`status` 为 `published`/`reviewing`/`publishing`/`superseded`、存在 `publishedRetention` 或 `finalRetention.status=superseded`）；仍被任一工作流 `inputs` 作为剪辑输入引用的原片拒绝删除；当前选片指纹已命中 `selection.edits`（已进入剪辑工程）的素材拒绝删除；同集存在运行、排队、等待发布或定时发布任务时由 runner 抛出 409。剧本、分镜、提示词、质检证据与发布证据不删除。删除后立即重扫本集，前端据此刷新选片、成片和工作流列表。
- 文件：`backend/app/drama/{library,runner,api}.py`、`frontend/src/drama/{Shots.tsx,Finals.tsx,App.tsx,api.ts}`、`backend/tests/test_drama_delete_video.py`（新增 8 项）、`frontend/src/drama/{Shots.test.tsx,Finals.test.tsx}`、本快照与《功能说明与扩展指南》、README。无数据库迁移，不改任务、发布、授权、选片 revision 语义、用户技能或全局 Codex 配置。
- 验证：新增后端 8 项用例覆盖候选片/成片删除、生成记录与选片清理、工作流与保留账本移除、已发布守卫、剪辑工程守卫、同集任务互斥及 API 路由；前端 77 项测试、TypeScript 与生产构建通过。全量后端 344 项中 `test_drama_scheduling` 的实时调度用例在整套并发下超时一次，单独复跑 4.9 秒通过，属于既有计时用例波动，与本次路由和 Library 改动无关。
- 回滚：移除该路由、前端删除入口及 Library 删除方法即可恢复只读行为；已删除文件不可恢复，但回执保留原 SHA-256 与平台资产 ID，可按原生成记录补下载。回滚不触碰任务、工作流历史或已保留的删除回执。

## 2026-11-18（同日补充）整集删除并清空本地内容

- API：新增 `DELETE /api/drama/projects/{project_id}/episodes/{episode}?confirm=<集号>`。`confirm` 必须与路径集号一致（忽略大小写），否则返回 400；集号继续由 `episode_root` 的 `S01E01` 正则校验，拒绝目录穿越，集目录为符号链接时直接拒绝。
- 清空范围：递归删除 `02_分集制作/<集号>`（剧本、分镜、生成方案、生成记录、原片、图片、成片、质检、工作流、选片、本集清理回执）和 `03_交付成片/<集号>`；删除 `99_临时文件` 下以本集号开头且带边界分隔的临时目录（`S01E010` 不会误中 `S01E01`）；保留其他集数、公共资产和项目根文件。
- 项目级记录：扫描 `00_项目管理/*.json`，移除 `episodes[集号]` 条目（成片保留记录、发布后清理记录等），并移除 `files` 中路径位于本集 `02_分集制作/<集号>` 或 `03_交付成片/<集号>` 的键（版本保留记录）；`剧集删除记录.json` 本身跳过。每次整集删除向 `00_项目管理/剧集删除记录.json` 追加回执，记录文件数、字节数、工作流版本、临时目录和被更新的账本；回执写入失败时删除结果带 `warning`，不回滚已删除内容。
- 守卫：runner 在同集有运行、排队、等待发布或定时发布任务时返回 409；任一工作流 `publication.status` 为 `publishing`/`submitted`/`needs_check`/`reviewing` 或工作流 `status` 为 `publishing`/`reviewing` 时拒绝删除，先处理 AI 任务。已发布（`published`）的本地集允许按明确确认删除，抖音线上作品不在本地删除范围。已完成的 AI 任务历史与独立剪辑工程不随整集删除，需在各自入口处理。
- 界面：集数列表的“更多操作/右键菜单”新增“删除整集…”，打开确认弹层；弹层列出清除范围与不可恢复提示，必须手工输入完整集号后才能点“永久删除整集”。成功后刷新剧目集数与资料库；若删除的是当前打开集，则清除选中并返回剧目主页。
- 文件：`backend/app/drama/{library,runner,api}.py`、`frontend/src/drama/{EpisodeList.tsx,App.tsx,api.ts,EpisodeList.test.tsx}`、`backend/tests/test_drama_delete_episode.py`（新增 6 项）、本快照与《功能说明与扩展指南》、README。无数据库迁移，不改任务、发布、授权、选片 revision 语义、用户技能或全局 Codex 配置。
- 批量删除：新增 `POST /api/drama/projects/{project_id}/episodes/delete`，请求 `{episodes: [...], confirm: "删除N集"}`，N 为去重后的集数（1–100），确认串忽略空白差异。服务端先对全部集做预检（集号格式、目录存在、符号链接、正在发布/待核对工作流），runner 再逐集检查运行、排队、等待发布与定时发布任务；任一预检失败时不删除任何集。通过后逐个复用单集删除并跳过中间的项目详情重扫，返回 `{deleted, failures, project}`；文件占用等执行期失败写入 failures，已成功集保留删除回执，界面保留失败集的选择便于重试。
- 批量界面：集数列表批量栏新增“删除已选（N 集）”，确认弹层列出去重后的集号，必须输入“删除N集”才能提交；单集与批量共用清空范围、项目级账本规则和删除回执。
- 验证：新增后端 11 项用例（6 项单集、5 项批量）覆盖确认串、整集清空、跨集与临时目录边界、项目级账本清理、待核对发布拒绝、任务互斥、批量预检与 API 路由；前端 77 项测试、TypeScript 与生产构建通过；全量后端 355 项通过（跳过 6 项）。此前一次全量运行中既有实时调度计时用例在整套并发下偶发超时，单独复跑 4.9 秒通过，后续全量未再复现。
- 回滚：移除该路由、集数菜单与确认弹层、Library 删除方法即可恢复；已删除的整集内容不可恢复，删除回执保留文件数、字节数、工作流版本与账本变更，但不保存每个大视频的哈希。回滚不触碰其他集数、AI 任务历史与独立剪辑工程。

## 2026-11-18（同日补充）按剧本生成抖音横竖封面

- 需求：图片页此前只能查看已有素材，封面要么在发布回合由 AI 补，要么手工放到目录。新增“按剧本生成封面”：管理器读取本集剧本，提取剧名与剧情摘要生成可编辑提示词，调用已配置的云端生图渠道一次生成横版 4:3 与竖版 3:4，直接落到本集封面目录；本版工作流可编辑时同步登记 `covers`，发布准备直接使用，不再依赖抖音推荐或发布回合临时生图。
- 配置：沿用 AI 执行器设置里的 `coverImage` 区块，新增 `provider` 与 `skillScript`。`openai_images` 走 OpenAI 兼容 `/images/generations`（`baseUrl` 默认 `https://api.openai.com/v1`，模型默认 `gpt-image-1`，单张超时 150 秒）；`openai_api_skill` 执行本机 `openai-api-image` 技能脚本（默认模型 `gpt-image-2.5-flare`，超时 300 秒），脚本路径留空时依次探测 `~/.sclaw/agent/skills/openai-api-image/scripts/openai_image.py` 与 `~/.codex/skills/openai-api-image/scripts/openai_image.py`。旧配置没有 `provider` 时按直连模式处理，原有抖音推荐超时回退行为不变。
- 凭据：管理器保存的 API Key 继续用本机凭证主密钥加密，界面只回显掩码；技能模式若管理器填了 Key，仅通过子进程环境变量 `OPENAI_API_KEY` 传入，不写命令行、提示词或项目文件，也不覆盖技能的既有配置；未填 Key 时用脚本 `--status` 检查技能自己保存的凭据（结果按脚本 mtime 缓存 30 秒），缺失则明确提示先保存凭据或在此填写。切换 provider 时若模型仍是另一模式的默认值，前端自动换成新模式的默认模型；自定义模型不覆盖。
- 提示词：默认取本集最新一份 Markdown/TXT 剧本（可在弹层切换），标题取首个一至三级标题，文件名兜底；正文去掉 frontmatter、HTML 注释、代码块及角色/服装/时长/模型/提示词等元数据行，按句号截取约 1600 字摘要。提示词要求人物、关系、环境来自剧本，选取最有冲突或悬念的一刻，只保留剧名一处中文标题，模型写不好中文则改为纯画面，并分别适配横竖构图。用户可在弹层里改标题与提示词，标题上限 80 字，提示词上限 12000 字且不得短于 20 字；生成时再按横竖方向追加构图要求。
- 生成与落盘：两张图并行请求，模型输出 1024×1536 / 1536×1024 后居中裁切到精确 3:4 / 4:3，写出 `S01E01_抖音封面_竖版_3x4_<版本>.png` 与 `S01E01_抖音封面_横版_4x3_<版本>.png`。目录优先用工作流 `paths.coverDir`，否则用 `02_分集制作/<集号>/04_生成素材/图片/封面/<版本>/`，并校验必须位于本集目录内。已存在同名文件时追加时间戳与序号，绝不覆盖旧图；旧文件即使被工作流替换也保留，便于回退。
- 工作流登记：生成前检查本版工作流；存在 `publication.status` 属于待发布/待核对、工作流状态为 `published`/`reviewing`/`publishing`/`superseded`、有 `publishedRetention` 或 `finalRetention.status=superseded` 时直接拒绝，不生成也不改记录。生成期间不持管理器全局锁，完成后重新核对同集任务再写回，避免生图几分钟占住其他集的任务入口。登记时保留工作流其他字段，写入两张封面的 `path`/`sha256`/`ratio`/`provider`/`model`/`source=script_generation`/`script`/`prompt`/`generatedAt`，并追加 `coverGeneration` 摘要；随后由 `publication.cover_candidates` 优先使用显式登记的封面，不再被目录里多份历史封面的 glob 冲突挡住。本版没有工作流（仅剧本或还没成片）时仍生成文件并返回 `registered:false`，提示先生成或导入本版成片，不擅自创建工作流。生成后若同集已有任务启动，登记失败只返回 `registrationError`，已生成的图片保留。
- API：新增 `GET /api/drama/projects/{project_id}/episodes/{episode}/cover-context?scriptId=&version=`，返回剧本列表、当前选中剧本、标题、默认提示词、可选版本及各版可登记/阻断状态、现有封面、渠道可用性与本集任务占用；新增 `POST /api/drama/projects/{project_id}/episodes/{episode}/cover`（201），请求 `{version?,scriptId?,title?,prompt?}`，返回 `{detail,version,title,prompt,script,provider,model,covers,registered,registrationError}`。`GET/PUT /api/drama/ai/settings` 的 `coverImage` 增加 `provider`、`skillScript`，`runner` 的公开设置增加 `coverGenerationSupported`。
- 前端：`Images.tsx` 顶部新增“按剧本生成封面”，弹层可切换剧本/版本、改标题与提示词、预览本版已登记封面，显示当前渠道、模型、可能产生费用的提示以及本集任务占用或不可用原因；生成成功刷新本集资料，登记失败按警告保留结果。`Automation.tsx` 的封面生图区块增加模式选择与技能脚本路径，按模式显示 Base URL、模型和 Key 的填写说明。深浅两套主题沿用现有样式变量。
- 边界：不改数据库结构、任务/发布/授权/选片 revision 语义、用户技能内容或全局 Codex 配置；不自动点击发布，不绕开发布前账号、文案、成片哈希、点击门与核验。生成是显式付费操作，只有用户点击并确认提示词后才调用；发布回合的抖音推荐超时回退仍是独立入口，继续使用固定回退提示词。
- 验证：新增 `backend/tests/test_drama_cover_generation.py` 11 项，覆盖两种 provider 默认值与非法值、技能脚本缺失、Key 仅经环境变量传给子进程、剧本标题/摘要提取、直连双比例生成与命名/不覆盖、上下文、生成登记、已发布版本阻断、显式登记封面优先；相关封面回退 10 项保持通过。后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 366 项通过（跳过 6 项）；`pnpm --dir frontend build` 85 项测试、TypeScript 与生产构建通过。夹具使用本地伪造的 HTTP/脚本响应，未消耗真实生图额度，也未在真实抖音发布现场验证新封面；上线前请用一集未发布版本实际生成并核对横竖图与标题文字。
- 回滚：移除两个封面路由、`Images.tsx` 生成入口与 `Automation.tsx` 新模式字段即可恢复只读封面；`cover_image.py` 的直连/技能分支和 `cover_generation.py` 可整体保留但不调用。已生成图片与已写入的 `covers`/`coverGeneration` 是用户内容，回滚代码不删除；需要撤销登记时手工恢复工作流 JSON。

## 2026-11-18（同日补充）项目库直接生成项目合集封面

- 需求：分集封面已经能从剧本生成，但项目库卡片仍只能展示 `01_公共资产/封面` 里已有的合集图或最新分集封面；想给整部剧做一张门面图，必须先手工找目录、用外部工具生成。项目卡新增“生成封面”，选中剧目就能从本剧剧本生成一张 16:10 横版合集封面，并立即成为项目库卡片封面。
- 取材：`project_cover.project_scripts` 扫描本剧所有 `02_分集制作/<集号>/01_剧本` 下的 Markdown/TXT，按集号、剧本版本自然倒序排列；默认取最新一集的最新版本，弹层可切换。标题默认剧名，也允许在弹层改到 80 字。`cover_image.build_project_prompt` 去掉 frontmatter、代码块和角色/服装/时长/模型等元数据，截取约 1600 字剧情摘要，要求人物、关系和环境来自剧本，只保留剧名一处中文标题，模型写不好中文则改为纯画面，并明确 16:10 横版构图。
- 生图：`cover_image.generate_project_cover` 复用现有 `coverImage` 配置的 `openai_images` 直连或 `openai_api_skill` 本机技能模式，只请求一张 1536×1024，再居中裁切到精确 16:10；直连单张超时 150 秒，技能 300 秒；Key 仍由本机凭证主密钥加密，技能模式只经子进程 `OPENAI_API_KEY` 传递。
- 落盘：输出到 `01_公共资产/封面/合集/vNNN/<剧名>_合集封面_16x10_vNNN.png`，同目录写 `_提示词_vNNN.txt` 与 `_生成记录_vNNN.json`（含剧本集号、剧本 SHA-256、提示词 SHA-256、图片 SHA-256、比例、尺寸、provider/model）。每次生成分配下一个空闲版本，旧版本图片、提示词与记录全部保留；同一版本文件已存在时追加时间戳，不覆盖。生成先写系统临时目录，完成后在短锁内分配版本并原子替换到项目目录，慢速网络请求不占管理器全局锁。
- 项目卡封面选择：新增 `00_项目管理/项目封面.json` 显式清单，记录本次生成的图片、提示词、记录和版本；`library.collection_cover` 先校验清单中的图片（必须在本剧目录内、普通文件、图片后缀）并优先返回，再回退原有“合集 > 剧名 > 其他图 > 最新分集封面”的扫描顺序。这样即使 `01_公共资产/封面` 里还有排序更靠后的旧合集图，项目卡也稳定显示本次生成结果。清单缺失或图片被删时自动回退旧规则，不破坏已有项目。
- API：`GET /api/drama/projects/{project_id}/cover-context?scriptId=` 返回剧本列表、默认/选中剧本、剧名、提示词、现有项目封面、生图渠道可用性与不可用原因；`POST /api/drama/projects/{project_id}/cover`（201）接收 `{scriptId?,title?,prompt?}`，返回刷新后的 `project`、`version`、`title`、`prompt`、`episode`、`provider`、`model`、`cover{path,url,sha256,ratio}`、`promptPath`、`recordPath`，清单写入失败时带 `warning` 但保留图片。与分集封面路由分离，不改分集工作流、发布状态或选片。
- 前端：`ProjectCard` 的可点击主体外新增“生成封面”按钮（与“打开封面文件夹”同处操作行，避免按钮嵌套）；新增 `ProjectCoverModal`，可切换取材剧本、改标题与提示词、预览当前项目封面、显示渠道与费用提示；成功后用返回的 `project` 立即替换项目库列表中的卡片，无需刷新整页。
- 边界：本功能只生成项目库门面图，不登记任何分集工作流，也不替代分集 4:3/3:4 抖音封面；没有可用剧本时明确阻断，不生成占位图。生成是显式付费操作；标题文字仍由模型生成，可能出现错字或无字，首次使用需目视核对。
- 验证：新增 `backend/tests/test_drama_project_cover.py` 5 项，覆盖最新剧本与剧名提取、版本化落盘/提示词/记录/清单、显式清单优先于旧合集图、二次生成保留旧版、无剧本阻断、单图 16:10 裁切与不覆盖；项目卡新增 1 项静态渲染用例。后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 371 项通过（跳过 6 项）；`pnpm --dir frontend build` 86 项测试、TypeScript 与生产构建通过。夹具使用伪造生图响应，未消耗真实额度，也未在桌面窗口目视验收弹层；首次真实生成请核对项目卡裁切、标题文字与 `项目封面.json`。
- 回滚：移除两个项目封面路由、`ProjectCard` 生成按钮、`ProjectCoverModal` 与 `project_cover.py` 调用即可恢复原只读项目封面；已生成的图片、提示词、记录和 `项目封面.json` 是用户内容，回滚代码不删除。

## 2026-11-18（同日补充）封面设置可从上游拉取生图模型

- 需求：封面设置里的模型此前只能手填，用户需要自己记住服务商的模型 ID；中转或兼容服务的模型名又经常变化。现在直连模式可从服务端 `/models` 读取可用模型，选中后写回同一个模型字段，同时保留手动输入作为兜底。
- 后端目录：`OpenAICompatibleClient.list_models()` 以 GET 请求 `{baseUrl}/models`，只读取目录、不生成图片；兼容标准 `{"data":[...]}` 和直接返回数组两种格式，复用 `parse_model_catalog` 解析 `id/label`，错误经 `raise_llm_http_error` 转成明确的鉴权、计费、超时或服务错误。新增 `cover_image.list_models()`：直连模式可按表单里尚未保存的 `provider/baseUrl/apiKey` 探测；`apiKey` 留空时使用已加密保存的 Key，临时 Key 只用于本次请求，不落盘、不回显。技能模式没有远程目录，直接返回 400 并提示手动填写技能支持的模型。
- 筛选规则：按模型 ID 中的 `image`、`gpt-image`、`dall-e`、`flux`、`stable-diffusion`、`sdxl`、`seedream`、`kolors`、`qwen-image`、`wanx`、`hunyuan-image`、`ideogram`、`recraft`、`imagen` 等标记筛出图片模型；上游一个都没有时返回完整目录并标记 `filtered:false`，避免自定义代理使用不透明模型名时被误判为空。返回 `{models:[{id,label,image}],total,filtered,message}`。
- API：新增 `POST /api/drama/ai/cover-models`，请求 `{provider?,baseUrl?,apiKey?}`，返回上述目录；未保存的新地址和新 Key 可直接测试，缺少 Key、非法 URL、技能模式或上游错误都经现有 `call()` 转成 400。原有 `GET/PUT /ai/cover-image` 和生成接口不变。
- 前端：`Automation.tsx` 的“生图模型”在直连模式改为可搜索 `AutoComplete`，右侧“拉取模型”按钮只调用目录接口；拉到列表后展示“已筛选 N 个图片模型/未识别出明显图片模型”的说明，失败显示错误提示且不清空已填模型；当前模型为空时自动填入列表第一项，已有自定义模型不覆盖。切换到技能模式时隐藏拉取按钮和目录提示，恢复手填技能模型。交互修复：`AutoComplete` 会把表单里的当前模型当作搜索词，已保存的 `gpt-image-1` 不在新目录时，点开只命中 `gpt-image-1-mini`、`gpt-image-1.5`。现在将 `coverModelSearch` 与表单值分离，聚焦、选中和清空都重置搜索，只有主动输入才筛选；`allowClear` 可恢复全部候选，目录提示会额外说明当前值不在本次目录但仍可手动保存；弹层挂到 `document.body` 并提高 `z-index`，避免被说明或滚动容器遮挡。
- 边界：拉取模型是只读网络请求，不会触发生图、不扣生图额度，也不验证该模型是否真的支持图片生成或当前账号是否有权限；最终仍需用户保存设置并实际生成一次确认。模型目录可能包含聊天、嵌入或语音模型，筛选只是启发式；中转服务的 `/models` 可能需要额外鉴权或根本不提供，此时继续手填。不改变任务、发布、授权、选片 revision 或数据库结构。
- 验证：新增封面生图用例增至 16 项，覆盖图片模型筛选与全量回退、技能模式/缺 Key/非法 URL 阻断、`/models` 对象与数组响应解析、401 鉴权错误、路由透传未保存字段及 400 映射。后端全量 376 项通过（跳过 6 项）；`pnpm --dir frontend build` 86 项测试、TypeScript 与生产构建通过。另用已保存 Key 实测官方 `/models`：上游 98 个模型，筛出 11 个图片模型；管理器页面下拉候选共 11 项（虚拟列表可滚动），未记录或回显 Key。
- 回滚：移除 `POST /ai/cover-models` 路由、`runner.cover_models`、`cover_image.list_models`/`looks_like_image_model` 与 `OpenAICompatibleClient.list_models`，并把前端 `AutoComplete`、搜索状态、`allowClear`、弹层样式、按钮和目录提示恢复为 `Input` 即可；模型字段和已保存设置不受影响。

## 2026-11-18（同日补充）AI 设置弹层统一提交封面配置

- 根因：`AiSettingsModal` 内并列两个 `Form`。底部 Modal `onOk` 调用 `save()`，只 `PUT /ai/settings`；封面表单的 `enabled/provider/baseUrl/model/skillScript/apiKey` 只由正文里的“保存封面生图设置”调用 `PUT /ai/cover-image`。用户打开“启用封面生图”后点底部“保存设置”，界面状态已变但请求未包含封面字段，所以重新打开仍从后端读回关闭状态。
- 实现：抽出 `saveCoverValues()` 统一读取 `coverForm.getFieldsValue(true)`、提交封面接口并回写 `cover` 状态。`save()` 在 `settings.coverGenerationSupported === true` 时先校验执行器表单和封面表单，保存 `/ai/settings` 后再调用 `saveCoverValues()`；成功提示区分“AI 设置已保存”和“AI 设置和封面生图设置已保存”。若封面保存失败，执行器设置已保存、弹层保持打开，顶部错误和 `message.error` 同时说明“封面生图设置未保存”，避免误报全部成功。单独保存封面的按钮继续保留；正文增加“底部保存会同时保存这里”的说明。
- 边界：`apiKey` 仍只在非空时提交，留空不清除已保存的加密 Key；不改后端接口、任务/发布/授权/选片语义或数据库结构。`saveCover()` 继续复用同一提交函数。
- 验证：真实桌面窗口按用户路径操作——打开“启用封面生图”→点底部“保存设置”→`GET /api/drama/ai/settings` 返回 `coverImage.enabled=true`、`available=true`、`hasApiKey=true`→重新打开设置，开关可访问性状态为 `selected=true`。前端 `pnpm --dir frontend build` 86 项测试、TypeScript 与生产构建通过；未生成图片、未消耗生图额度。
- 回滚：将 `save()` 恢复为只提交 `/ai/settings`，删除 `saveCoverValues()` 复用和底部说明即可；已保存的 `coverImage` 与加密 Key 不受影响。

## 2026-11-18（同日修正）项目合集封面改为 1080×1080 方图

- 问题：用户明确抖音合集封面最佳尺寸为 1080×1080；旧实现 `PROJECT_SIZE="1536x1024"`、`PROJECT_RATIO=(16,10)`，实际生成 16:10 横图，尺寸和比例都不符合要求。
- 实现：`cover_image.py` 改为请求模型原生方图 `1024x1024`（OpenAI Images 支持的尺寸），`_crop_to_ratio` 先保证 1:1，再由新增 `_resize_to` 用 LANCZOS 精确缩放到 `1080x1080`；新增 `PROJECT_OUTPUT_SIZE/PROJECT_OUTPUT_TEXT`，生成结果返回 `outputSize`，记录中的 `width/height` 为实际 1080。提示词改为 1:1 方形、人物脸部和标题保持在中央约 60% 安全区，避免项目卡按 16:10 预览时裁掉关键信息。
- 落盘与兼容：`project_cover.py` 文件名改为 `<剧名>_合集封面_1080x1080_vNNN.png`，ratio 回退改为 `1:1`；旧 `_16x10_` 图片、提示词、生成记录和 `项目封面.json` 均保持可读，不自动迁移、不删除。项目卡 CSS 仍是 16:10 + `object-fit:cover`，这是预览容器，实际输出文件是完整方图，卡片中会上下裁切。
- 前端：`ProjectCoverModal` 的费用提示改为“1080×1080 的 1:1 方形抖音合集封面”。
- 验证：`python -X utf8 -B -m unittest backend.tests.test_drama_project_cover -q` 5 项通过，断言请求 `1024x1024`、最终文件 `1080x1080`、比例 `1:1`、文件名 `_1080x1080_`，以及旧版保留和显式清单优先；后端全量 376 项通过（跳过 6 项，耗时约 328 秒）。`pnpm --dir frontend build` 86 项测试、TypeScript 与生产构建通过。夹具使用伪造生图响应，未调用真实 API、未消耗额度。
- 回滚：恢复 `PROJECT_SIZE/PROJECT_RATIO/PROJECT_RATIO_TEXT`、删除 `_resize_to` 调用及文件名/文案改动即可；已生成的 1080 方图和旧 16:10 图都是用户内容，回滚不删除。

## 2026-11-18（同日修正）桌面壳文件夹定位的成功判定

- 根因：Tauri 2 命令返回 Result<(), String> 时，Ok(()) 序列化后由 invoke 解析成 
ull。rontend/src/standalone/desktop.ts 的 invokeCommand 又把 invoke 拒绝也转成 
ull，ProjectCard.openProjectCoverFolder 与 Images.openImageFolder 用 
esult === null 当作失败，成功路径因此弹出“无法打开…请确认封面仍在本地”，而资源管理器随后才显示，形成“先报错再打开”。
- 实现：desktop.ts 新增 
unShellAction(command, path)，
evealPath/openPath 改为返回 Promise<boolean>，只把捕获到的 invoke 拒绝视为失败；pickDirectory/pickMediaFiles/pickMediaFolder 仍用 invokeCommand，普通浏览器返回 
ull 的既有语义不变。两个调用方函数改为返回是否真正定位成功，message.error 移到按钮点击处，仅在 alse 时显示。
- 边界：
eveal_path/open_path 的 Rust 实现、Tauri 权限清单、读取范围与路径校验均未改动；普通浏览器中不显示按钮，也不调用桌面命令。
- 验证：rontend/src/drama/{ProjectCard,Images}.test.tsx 增加成功返回 	rue、失败返回 alse 的断言；pnpm --dir frontend build 通过（94 项测试、TypeScript、生产构建）。未运行后端测试（后端未改动）。
- 回滚：恢复 invokeCommand 包装与 
esult === null 判断即可。

## 2026-11-18：项目标题复制与抖音合集描述（只读整理）

- 原因：项目库只能打开剧目，剧名需要手工选择复制；抖音合集简介要在平台外另写，而管理器已保存每集真实发布标题、简介、话题和合集名，可以直接复用。
- 实现：新增 `backend/app/drama/collection_copy.py`，按集号自然序扫描 `02_分集制作/<集号>/06_后期工程/工作流`，从新到旧按字段补齐 `episodeTitle`、`publishing.title/description/tags/collection.name`；合集名取 `Counter` 最高频（同频取较新），话题取标签与简介 `#` 的高频项，角色取最新剧本“人物：”行的“名字（岗位）”；无发布文案时用最新剧本标题《…》和剧名兜底。`compose()` 生成四行：合集名＋题材、最多三条看点、集数与角色、话题；`variant` 轮换看点。全部函数只读，不写工作流、剧本、台账或清单。
- 接口与前端：新增 `GET/POST /api/drama/projects/{project_id}/collection-copy`（payload `collectionName`、`variant`），复用 `api.call` 的 400 映射；前端新增 `CopyTextButton`、`clipboard.copyText`（异步剪贴板失败回退 textarea + `execCommand`）、`CollectionCopyModal`；项目卡标题区改为“封面按钮＋标题按钮＋复制按钮＋集数按钮”，不再有嵌套按钮，卡片操作区新增“生成合集描述”；项目概览页也提供剧名复制与合集描述入口。
- 边界：整理不调用模型/生图、不访问抖音、不写项目目录；合集名长度 40，`variant` 0–50；描述只是草稿，平台字数与审核仍以抖音页面为准，复制失败会提示手动复制。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 383 项通过（跳过 6 项，新增 7 项覆盖真实发布文案、旧版本补字段、无文案剧本兜底、手动合集名与看点轮换、未知剧目/超长名称、接口路由）。`pnpm --dir frontend build` 通过（92 项测试、TypeScript、生产构建）。用真实《我的同事都开挂了》只读调用确认合集名取到“女同事轮流来我工位”、话题与周屿/唐予宁两个角色，界面未做桌面截图验收。
- 回滚：删除新增模块/组件/测试并还原 `api.py`、`manager_publication.py`、`App.tsx`、`ProjectCard.tsx`、`api.ts`、`drama.css` 即可；无数据迁移与落盘产物。

## 2026-11-18（同日补充）项目库整剧删除

- 需求：此前只能删单条素材、单集或批量集数，删掉一部不再做的剧必须离开管理器手工删目录；残留的 AI 任务、定时发布预约还会指向不存在的路径。项目库卡片新增“删除整剧”，一次清空一部剧的全部本地文件，并同步清空本剧在应用数据里的任务记录。
- `Library.delete_project(project_id, confirm)`：要求 `confirm.strip()` 与本剧目录名完全一致，否则拒绝；只允许删除 `01_剧集项目/<剧名>` 这一层，命令拒绝工作区根目录（单剧模式）、`01_剧集项目` 之外的其他目录、符号链接/联接点目录。删除前遍历全部集调用既有 `_assert_episode_removable`，任一集处于 `publishing/submitted/needs_check/reviewing` 或 `publishing/reviewing` 时整部不删。新增 `is_link`（Windows 用 `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT` 识别 junction，Python 3.10 没有 `Path.is_junction`）、`tree_summary`（文件数与字节数）与 `assert_no_links`（目录树内任何符号链接/联接点都拒绝，避免 `rmtree` 穿过链接删到外部）。通过后用 `shutil.rmtree` 删除，失败抛 `ValueError` 说明已保留剩余文件；随后清理 `self.files` 与 `self.projects` 缓存。
- 回执：因为剧目录已不存在，回执写应用数据目录 `project-deletions.json`（`schemaVersion`、`deletions[]`，每项含 `deletedAt/name/projectId/path/episodes/workflowVersions/summary`）；回执写入失败只返回 `warning`，不改变删除结果。
- `WorkflowRunner.delete_project(project_id, confirm)`：在 `self.lock` 与 `library.lock` 下先做占用预检——按 `projectId` 或 `projectRoot` 归属本剧，且状态属于 `ACTIVE | {scheduled_for_publish}`、在 `clients/workers` 中、或 `_holds_publication_channel` 为真时抛 `FileExistsError`（API 映射 409），整部不删。删除成功后 `_purge_project_tasks` 移除本剧已结束任务的 `ai-tasks/<taskId>/`（task.json、日志、事件、发布凭据副本），并清掉 `cancelled/clients/workers/requests` 中的内存残留，返回 `tasksRemoved`；其他剧目任务不受影响。
- API：新增 `DELETE /api/drama/projects/{project_id}?confirm=<剧名>`，成功返回 `{deleted, projectId, path, episodes, summary, tasksRemoved?, warning?}`；与既有 `DELETE /projects/{id}/episodes/{episode}`、`POST /projects/{id}/episodes/delete` 分开，不改选片、发布、工作流或剪辑协议。
- 前端：`ProjectCard` 新增可选 `onDelete`，只有项目库页传入时才渲染红色“删除整剧”，保持“可点击主体 + 独立按钮行”结构避免按钮嵌套；新增 `ProjectDeleteModal`，弹层说明删除范围、目录、不可恢复与剪辑工程素材失效，`projectDeleteReady` 要求输入完整剧名后才启用删除按钮，成功后由 `App` 从列表移除该项目并在必要时回退到项目库视图，同时刷新任务列表。`drama.css` 增加图标右对齐与弹层正文样式。
- 边界与取舍：删除是显式破坏性操作，不入回收站；不修改 `drama-library.json` 之外的应用配置，不触碰工作区其他剧目、`01_公共资产` 之外的共享目录或磁盘上其他路径。已创建的独立剪辑工程保留，但其素材路径失效。任务记录随剧删除是有意为之：这些记录只描述已不存在的剧，留着会形成悬空引用；需要留档请先备份剧目录与应用数据。
- 验证：新增 `backend/tests/test_drama_delete_project.py` 7 项，覆盖剧名确认、只删目标剧并保留同工作区另一部、回执内容、待核对发布阻断、单剧工作区根目录阻断、活动任务 409（`FileExistsError`）、已结束任务记录随剧清理、API 的 400/403/200 与删除后工作区列表。后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 390 项通过（跳过 6 项）；`pnpm --dir frontend build` 97 项测试、TypeScript 与生产构建通过；`ProjectCard.test.tsx` 增加删除按钮渲染用例，新增 `ProjectDeleteModal.test.tsx` 2 项确认门槛用例。未删除真实剧目录，也未在桌面窗口目视验收弹层。
- 回滚：移除 `DELETE /api/drama/projects/{project_id}` 路由、`runner.delete_project`/`_purge_project_tasks`/`_task_belongs_to`、`Library.delete_project` 与两个 helper、`ProjectDeleteModal`、`ProjectCard` 的 `onDelete` 按钮及 `App` 的状态即可；已删除的剧目录无法通过代码回滚恢复。

## 2026-11-18（同日补充）纯图文剧本与抖音图文发布

- 需求与范围：此前管理器只管理视频分集，图文内容只能手工整理后到抖音网页发布。本次在不改变视频制作、选片、剪辑、定时发布和 AI 任务协议的前提下，新增“图文作品”纵向链路：识别纯图文剧本、生成可编辑的图文草稿、按顺序选择本地图片、复用管理器专用 Chrome 的抖音“发布图文”通道，并在点击前保留现场、点击后到作品管理核验。图文不创建 `ai-tasks` 任务，也不复用视频工作流的 `finalVideo/publishing` 结构。
- 剧本识别与解析：新增 `backend/app/drama/photo_script.py`。`parse_script(text)` 先去掉 BOM/frontmatter，再按 `作品类型/内容形式/剧本类型/形式：图文`、前 2000 字的“图文剧本/图文作品”、或“至少两个页标题且至少一个 `文案：`”判定 `kind='photo'`；普通视频剧本返回 `kind='video'`，仍可手动做图文。页边界优先 `第N页/图N/PN`（可带 `#`），其次在完全没有页标题和 `---` 时用 `##/###` 小节，最后才按空行分段；第一个页标题之前的标题/类型/标签区会被丢弃。每页输出 `heading/caption/visual/prompt/text`，标签行用 `标签：`/`话题：`；`suggested_description()` 只拼接页面文案，不调用模型。解析是只读的，不改写剧本。
- 草稿与资产：新增 `backend/app/drama/photo_post.py`。草稿固定为 `02_分集制作/<集号>/06_后期工程/图文作品/<集号>_图文作品.json`，字段包括 `schemaVersion/project/episode/scriptId/scriptPath/scriptType/title/description/tags/collection/declaration/account/images/revision/status/publication/preparation`；每张图片记录 `path/caption/sha256/size/width/height`。图片候选来自 `Library.episode()` 已扫描的 `04_生成素材/图片` 与 `03_交付成片/<集号>`，不额外建立媒体索引，避免产生失效的 `/files/<id>/media` 链接。
- 校验与乐观锁：`save_post()` 要求 `revision` 与磁盘一致（否则 409），标题 ≤20 字、描述 ≤1000 字、话题 ≤10 个且每个 ≤20 字、图片 1–35 张、单张 ≤50 MB、仅 png/jpg/jpeg/webp、路径必须在本剧目录内、不得重复；保存时重新计算 SHA-256 并递增 `revision`。图草稿允许暂时无图/无文案，但 `prepare_post()` 会用 `_readiness()` 统一列出缺失项并拒绝；已有发布点击记录、`publication.status in {published,reviewing,unverified}` 时禁止保存。准备后修改任何内容会改变 `revision` 或 `draftSha256`，`confirm_post()`/`photo_channel.publish()` 会拒绝旧准备，必须重新准备。
- 管理器 Chrome 图文通道：新增 `backend/app/drama/photo_channel.py`，复用 `browser_channel` 的 `status/launch/_new_tab/_connect/_target/_close_tab`、专用 profile 与 CDP。准备流程：打开 `content/upload` → 点击“发布图文”标签 → 等待图片 `input[type=file]` → 用 `DOM.setFileInputFiles` 一次写入有序图片列表 → 等标题/描述表单出现且无“上传中” → 填写标题（原生 setter + input/change/blur）与描述/话题（优先 Slate `data-slate-editor`，回退 textarea）→ 复用视频通道的合集/自主声明选择器 → 截图 → 写 `<集号>_图文发布准备_<id>.json` 并停在 `awaiting_publish_confirm`。准备记录保存 `revision/draftSha256/images/title/description/tags/account/targetId/evidence`，不点击发布。
- 单次点击与核验：`photo_channel.publish()` 先核对记录状态、点击计数、`revision`、`draftSha256`、图片 SHA-256、回执是否已存在，再读页面表单确认标题/描述/图片仍在；随后先写 `clickAttemptedAt/publishClickCount=1` 再调用视频通道的 `_click_publish()`。点击后的 `_wait_submission()` 单独实现：只把“发布成功/提交成功/审核中/跳转作品管理”视为提交，不把图文编辑器自身的 URL 变化误判为成功；出现安全验证/发布失败/核验超时抛 `browser_channel.UnverifiedPublish`（`clicked=True`），准备记录置 `unverified`，回执不伪造。真实回执写 `<集号>_图文发布记录_<id>.json`，并通过 `browser_channel._verify_publication()` 在作品管理按标题前缀读取 `已发布/审核中/未通过`，附带截图证据。
- 发布编排与并发：`PhotoPostMixin` 加入 `WorkflowRunner` 基类。`prepare_post()`/`confirm_post()`/`abandon_post()` 都在 `self.browser_lock` 内执行，和视频管理器发布共用同一个 Chrome 槽位；`prepare_post()` 还会调用 `_assert_episode_available()`，同集有活动 AI 任务时拒绝。`prepare_post(auto_publish=True)` 在准备成功后同线程继续 `confirm_post()`，利用 `browser_lock` 的 `RLock` 保持槽位；默认仍为 `autoPublish=False`，由用户点“确认发布（仅一次）”。`confirm_post()` 成功后把草稿 `status` 置为 `published`/`reviewing`、`publication` 写入回执路径/点击时间/核验结果，并递增 `revision`；`abandon_post()` 只关闭未点击的发布页并把草稿恢复为 `draft`。
- API：新增 `GET/PUT /api/drama/projects/{project_id}/episodes/{episode}/photo-post`，`GET` 支持 `scriptId` 查询；`POST .../photo-post/prepare`（`revision`、`account`、`autoPublish`）、`POST .../photo-post/confirm`（`revision`）、`POST .../photo-post/abandon`（`expectedUpdatedAt`）。`GET /api/drama/ai/settings` 增加只读 `photoPostSupported: true`，前端据此判断能力；旧客户端与旧任务不受影响，无数据库迁移。
- 前端：新增 `frontend/src/drama/PhotoPost.tsx` 并挂到分集页签“图文作品”（位于“图片与封面”和“成片”之间）。页面展示剧本识别结果、页数、标题/描述/话题/合集/自主声明/账号字段、每页缩略图 + 配图选择 + 文案 + 上移/下移/删除，支持“添加一页”“一键加入全部图片”“按剧本页重置”；`editorFrom()` 优先恢复已保存草稿，没有草稿时用解析页文案预填。未识别为图文时显示手动编辑提示；准备完成后显示“发布页已准备完成，尚未提交”和“确认发布（仅一次）”；点击后未核验时显示红色“结果待核对”并锁定保存/准备/编辑。所有颜色使用 `--studio-*` 变量，沿用浅色/暗色主题。
- 验证：新增 `backend/tests/test_drama_photo_post.py` 8 项，覆盖图文识别与页面/图片上下文、保存顺序与 SHA-256、revision 冲突、重复/越界/缺失图片、35 张与标题上限、缺标题阻断、准备→确认的单次发布、准备后改稿拒绝、通道在点击前拒绝变化草稿、放弃准备；`backend.tests.test_drama_photo_post + test_drama_library + test_drama_manager_publication` 57 项通过。`pnpm --dir frontend build` 通过：102 项测试（含新增 `PhotoPost.test.tsx` 5 项）、TypeScript 与生产构建。未连接真实抖音图文发布现场；`photo_channel` 的 DOM 选择器按当前创作者中心“发布图文”页面编写，首次真实使用需核对标签页、图片输入框、标题/描述编辑器和作品管理标题命中；未消耗生图或模型额度。
- 回滚：先放弃未点击的图文准备，停止点击后的核对，再移除 `photo_script.py`/`photo_post.py`/`photo_channel.py`、`PhotoPostMixin` 基类、五条 `/photo-post` 路由、`photoPostSupported` 字段、`PhotoPost.tsx`/测试与分集页签及 `drama.css` 的 `.dm-photo-*` 样式；已保存的 `图文作品` 草稿、`07_质检/抖音发布` 回执和项目图片保留，不会被回滚删除。

## 2026-11-18（同日再补充）图文作品本机图片上传

- 需求：此前“图文作品”只能从 `Library.episode()` 已扫描的 `04_生成素材/图片` 与 `03_交付成片/<集号>` 里选图，用户把新图放进项目目录后还要等重新扫描。现在页面内可直接上传本机图片，上传后立即进入候选并自动填入空页，不新建媒体索引，也不改变图文的草稿与发布协议。
- 后端：`photo_post.upload_image(root, episode, filename, content_type, data)` 先用 Pillow 的 `verify()` + `load()` 解码，按真实格式映射为 `.png/.jpg/.webp`；GIF、BMP、损坏文件、空文件和超过 `MAX_IMAGE_BYTES`（50 MB）的请求直接抛 `ValueError`。文件名只保留 stem，替换 `<>:"/\\|?*` 和控制字符，截断到 60 字；目录固定为 `03_交付成片/<集号>/图文`，用 `safe_path` 防越界、拒绝符号链接目录，`open('xb')` 保证不覆盖，重名追加 `_<序号>`。写入失败会删除半成品。
- 编排与 API：`PhotoPostMixin.upload_photo_image()` 在 `library.lock` 内写盘，随后调用 `Library.episode()` 刷新索引并重建 `photo_post.context()`，把新图合并 `sha256/size` 后返回 `{image, context}`。新增 `POST /projects/{project_id}/episodes/{episode}/photo-post/images`，`UploadFile` 最多读 `MAX_IMAGE_BYTES + 1` 字节，成功 201；`ValueError/OSError` 仍由既有 `call()` 映射 400。上传不写草稿、不改 revision、不触发准备/发布。
- 前端：`PhotoPost.tsx` 增加隐藏的 `input[type=file][multiple]`、工具栏“上传图片”、每页上传图标、空缩略图点击上传与整行拖放。`uploadImages()` 先按 MIME/扩展名和 50 MB 做客户端预检，再逐张调用 `api.uploadFile()`；每成功一张就把它并入 `context.images`，并填入起始页或其后第一个空页，没有空页则追加。上传期间 `busy='upload'` 禁用其他动作；已发布/待核对时入口禁用。`api.ts` 新增 `uploadFile<T>()`，直接提交 `FormData`，不手写 `Content-Type`，沿用 `ApiError` 的 400/409 错误文本。
- 兼容与边界：仍只支持 png/jpg/jpeg/webp；上传的图进入 `03_交付成片/<集号>/图文/` 后会出现在所有本集图片候选里，但不删除、不改名用户在磁盘上的原文件。图片数量上限仍在保存/准备时按 35 张校验；上传本身不把文案烧录进图片，也不改变 SHA-256 校验逻辑。
- 验证：`backend/tests/test_drama_photo_post.py` 由 8 项增至 12 项，新增“上传后落盘并刷新候选”“路径穿越文件名清理且不覆盖”“空文件/损坏文件/GIF/超限拒绝”三项，以及一项真实 multipart 上传接口用例；专项 12 项通过。`pnpm --dir frontend build` 通过：102 项测试、TypeScript 与生产构建；`PhotoPost.test.tsx` 增加“上传图片”“点击上传 / 拖入图片”渲染断言。未连接真实抖音图文页面，未在桌面窗口目视验收拖拽；首次使用请刷新开发页或重启后端以加载新路由。
- 回滚：移除 `upload_image`、`upload_photo_image`、`POST .../photo-post/images`、`PhotoPost.tsx` 的上传/拖拽入口与 `api.uploadFile`，并撤回对应 CSS/测试即可；已上传图片保留在 `03_交付成片/<集号>/图文/`，不随代码回滚删除。

## 2026-11-18（同日再补充）图文文件夹打开与候选刷新

- 需求：上传按钮解决了“从系统选图”，但用户仍可能想直接把图片复制进本集图文目录，或把生成的图片批量拖进去。页面需要能打开这个目录，并在不丢失当前编辑的情况下重新识别新文件。
- 后端目录：新增 `image_folder(root, episode)`（固定 `03_交付成片/<集号>/图文`）与 `ensure_image_folder()`；后者拒绝符号链接目录并 `mkdir(parents=True, exist_ok=True)`。`upload_image()` 复用它，`photo_post.context()` 新增 `imageFolderPath` 绝对路径，`imageFolder` 相对路径保留。
- 打开接口：`POST /projects/{project_id}/episodes/{episode}/photo-post/folder` 调用 `PhotoPostMixin.photo_post_folder()`，在 `library.lock` 内建目录并返回 `{path, relative}`；不写草稿、不改 revision、不触发发布。打开动作仍由桌面壳完成，前端 import `openPath`（Tauri `open_path`），普通浏览器返回 false，按钮不渲染。
- 刷新：新增 `refreshImages()`，调用既有 `GET .../photo-post`，只把返回的 `images/channel/preparation/publishReady/reasons` 合并进当前 context，不调用 `apply()`，因此不会用草稿覆盖标题、描述、话题、文案和行顺序。新文件进入 `context.images` 后即可在配图下拉框选择，也可点“一键加入全部图片”批量填页。
- 一键加入全部图片：`addAllImageRows(rows, images, limit)` 先保留已有配图，按 `context.images` 的顺序填满空页，再把所有未使用的候选图片追加成新页；候选来自 `Library.episode()` 对 `04_生成素材/图片` 与 `03_交付成片/<集号>` 的递归扫描，因此所有子文件夹都会被包含。函数不改标题/描述/话题，空页原有文案保留，已选图片不重复；结果按 `limits.images`（35）截断。`fillAllImages()` 点击时先重新请求 `GET .../photo-post` 获取最新磁盘文件，再调用该 helper 并提示图片数/文件夹数；缺图或超限时给出警告，不再逐页手选。
- 识别边界：`Library.episode()` 每次都会遍历 `03_交付成片/<集号>`，手动复制进去的 png/jpg/jpeg/webp 会在刷新时进入候选；非图片、超过 50 MB、路径越界或符号链接文件不会通过既有保存校验。上传和手动放入共用同一目录与同一套保存 SHA-256 校验。
- 验证：`backend/tests/test_drama_photo_post.py` 增至 13 项，新增“`photo_post_folder` 建目录 + 手动放入图片被 context 识别”用例，并在 multipart API 用例中调用 `POST .../photo-post/folder` 验证 200；专项 13 项通过。`pnpm --dir frontend build` 通过：104 项测试、TypeScript、生产构建；`PhotoPost.test.tsx` 增加“打开图文文件夹”“刷新图片”“一键加入全部图片”渲染断言，以及“跨文件夹一次加入并保留页文案”“去重并按 35 截断”两项纯函数用例。未在桌面窗口目视验收系统文件管理器弹出，未连接真实抖音页面。
- 回滚：移除 `imageFolderPath` 字段、`image_folder`/`ensure_image_folder`/`photo_post_folder`、`POST .../photo-post/folder`、前端两个按钮与 `refreshImages()` 即可；已存在目录和图片保留。若要同时撤回一键加入，再移除 `addAllImageRows`/`fillAllImages` 与“一键加入全部图片”按钮。

## 2026-11-18（同日再补充）图文默认文案、声明与账号候选

- 需求：没有剧本或草稿字段为空时，标题、描述、话题、合集会让“准备发布页”无法继续，用户被迫手填；自主声明是自由输入，容易与抖音弹层的单选项文字不一致；账号候选只来自本集工作流，其他集或定时发布用过的账号看不到。
- 后端默认值：新增 `_default_title(root, episode, parsed)`、`_default_description()`、`_default_tags()`、`_default_collection()`。标题优先 `parsed.title`，否则“剧名 + 集号”（超过 20 字退回剧名）；描述优先各页文案，否则“剧名 + 集号 + 图文作品”；话题优先剧本标签，否则剧名；合集优先草稿已填值，否则剧名。`context()` 用这些值生成 `suggested`，并新增 `suggested.collection`。`save_post()` 在解析当前剧本后对空标题/空描述补默认值，空声明补 `内容由AI生成`；长度校验仍执行，超长不会被静默截断。
- 前端回退：`editorFrom()` 在 `draft` 和 `suggested` 都为空时，用 `projectName + episode` 生成标题，用同样信息加“图文作品”生成描述，话题/合集回退到剧名，声明回退到 `内容由AI生成`。因此页面一打开就能直接准备发布，用户仍可改。
- 自主声明：`PHOTO_DECLARATIONS` 固定为 `内容由AI生成`、`虚构演绎，仅供娱乐`、`个人观点，仅供参考`、`取材网络`，用 Ant Design `Select` 单选，默认第一项；`browser_channel._select_declaration()` 仍按单选项文字精确匹配，若站点文案变化会在点击发布前失败并保留现场。
- 账号候选：`PhotoPost.tsx` 挂载时像 `Finals.tsx` 一样请求 `GET /projects/{project_id}/publish-options`，把返回的 `knownAccounts` 与本集 `context.knownAccounts`、当前草稿账号合并成 `AutoComplete` 选项；该接口的来源是视频任务 `publishQueue/schedule.snapshot` 和各集工作流 `publishing.account`。没有历史账号时仍允许直接输入；账号只是记录与核对字段，不改变 Chrome 登录身份。
- 兼容与边界：不新增数据库字段、不改变发布协议。旧草稿的空声明在下次保存时补成 `内容由AI生成`；已有非空声明保持不变。默认文案不调用模型、不编造剧情，只是项目/剧本事实。声明文字未在真实抖音页面复核，首次发布需确认单选项文字。
- 验证：`backend/tests/test_drama_photo_post.py` 增至 14 项，新增“无剧本时 context 与 save 自动补默认值”用例；原“缺标题阻断”用例改为“空标题自动补剧本标题并完成准备/单次发布”。`pnpm --dir frontend build` 通过：105 项测试、TypeScript、生产构建；`PhotoPost.test.tsx` 增加无剧本默认值和“内容由AI生成”渲染断言。
- 回滚：移除四个 `_default_*` helper、`suggested.collection`、`save_post` 的默认值分支和 `editorFrom` 回退；把声明 `Select` 恢复为 `Input` 并移除 `PHOTO_DECLARATIONS`；移除账号 `publish-options` 请求即可。已保存草稿和发布回执保留。

## 2026-11-18（同日再补充）图文发布通道选择器修复

- 真实故障一：`content/upload` 当前默认停在“发布视频”，页面同时有“发布图文”标签。旧 `_wait_photo_upload_page()` 在切换前只接受 `上传图文/图片格式/最多支持上传35张图片/添加图片`，因此在视频页直接等待 45 秒并报“没有找到抖音图文上传入口”。旧 `_switch_to_photo_tab()` 又把视频卡片里的通用文案“点击上传”当作切换成功，可能过早选择视频文件框。现在 `_wait_photo_upload_page()` 接受“发布视频 + 发布图文”标签栏或图片输入框；`_photo_editor_ready()` 只以图片输入框/图文提示作为图文就绪信号；`_switch_to_photo_tab()` 点击精确文本的标签后轮询图片编辑器，`_set_images()` 不再用二次等待掩盖切换失败。
- 真实故障二：视频页合集选择器是 `[class*=select-collection]`；图文页是“添加合集”区域内的两个 Semi Select，其中类型选择器带 `select-mix-type-*`，实际合集值选择器没有这个类。新增 `_collection_select_js()` 同时定位两种结构；`_select_collection(..., required=False)` 供图文准备使用。账号没有草稿合集时保持“不选择合集”，准备记录写 `collectionWarning`，不再阻塞。视频发布仍使用 `required=True`，缺合集仍报错。
- 验证与证据：新增 `backend/tests/test_drama_photo_channel.py` 5 项用例，覆盖视频页就绪但不误判图文、标签点击后等待图片框、已打开图文页不点击、切换失败、缺失合集可跳过；图文专项 19 项通过，后端全量 409 项通过（跳过 6 项）。真实账号执行 `prepare`：13 张图片写入，标题/描述/话题/声明正确，状态 `awaiting_publish_confirm`，截图 `02_分集制作/S01E01/07_质检/抖音发布/S01E01_图文发布准备_20261118_234419_a89dff8f.png`，未点击发布。
- 回滚：恢复 `_wait_photo_upload_page`/`_switch_to_photo_tab` 旧实现与 `_select_collection` 的视频专用 DOM 查询即可；先放弃未点击准备，保留的记录、截图和草稿不随代码回滚删除。

## 2026-11-19：有成片即可预约（外部成片按需登记工作流）

- 原因：`publish_options` 只按 `06_后期工程/工作流/<集号>_工作流_v*.json` 枚举可预约版本，外部导入的成片（`03_交付成片/<集号>/`）没有工作流记录，预约抽屉只显示“尚无可发布工作流，请先完成本集制作”，必须先回成片页“标记已审”才能排期。实际上预约快照与到点发布只要求真实成片、账号、非重复发布和文案，不要求先跑一遍 AI 制作。
- 实现：`scheduling.publish_options` 在本集没有任何工作流版本时，读取 `Library.episode()` 中真实存在且未清理的成片（kind=final）作为候选，返回 `needsRegistration=true` 与 `needsAccount=true`，`reason` 说明预约时自动登记；该读取接口保持只读，不创建文件。`create_publish_schedules` 对没有工作流文件的版本调用 `final_review.register_imported_final()` 写入最小工作流（`source.type=external_import`、`status=ready_for_review`、登记成片相对路径与 SHA-256），随后沿用既有 `register_publishing_account` 与本批整体校验。缺账号时不写任何文件，直接按原 AccountRequired 文案拒绝。
- 边界：版本一律从成片文件名 `v###` 取，文件名无版本时用 `final_review.imported_version()` 分配下一个空号；登记前再次核对派生版本与所选版本一致，避免并发写错版本。已有工作流的集数仍走原逻辑（已发布、待核对、质检阻断、成片缺失、已有任务继续拒绝），同一版本不会出现两套记录。成片仍须位于本集制作目录或 `03_交付成片/<集号>/`；哈希、账号、封面缺失判定、到点前自动补封面、Chrome 发布与回执核验全部沿用原逻辑。
- API/前端：`GET /projects/{id}/publish-options` 的 versions 新增可选 `needsRegistration`；`PublicationSchedules.tsx` 选中该项时显示“外部成片 · 填账号后自动登记工作流”与提示标签，“不可预约”默认文案改为“本集还没有可用的成片文件，请先导出或导入成片后再预约。”，不再表述成必须先完成本集制作。POST 请求体格式不变。
- 文件：`backend/app/drama/scheduling.py`、`backend/tests/test_drama_scheduling.py`、`frontend/src/drama/{PublicationSchedules.tsx,PublicationSchedules.test.tsx,api.ts}` 及三份主文档。
- 验证：`python -X utf8 -B -m unittest backend.tests.test_drama_scheduling backend.tests.test_drama_final_review backend.tests.test_drama_manager_publication -q` 78 项通过（新增“有成片无工作流可预约”用例：读取选项不落盘、缺账号不落盘、登记后可建预约且快照 SHA-256 与成片一致）；`pnpm --dir frontend build` 通过：106 项测试、TypeScript 检查与生产构建。
- 回滚：仅撤回本节的 `needsRegistration` 候选与 `_register_final_for_schedule`，已登记的工作流记录、任务与成片保留（格式与成片页“标记已审”产生的一致）。

## 2026-11-19：视频号发布通道（复用 SAU，与抖音状态机隔离）

- 需求：抖音已发布的版本（如宜昌Online S00E01 v046，`publication.status='published'`）在成片页所有发布按钮被平台隔离守卫禁用，无法再次发布到微信视频号；而本机 `social-auto-upload`（SAU）工具的视频号通道已可用（登录 cookie 存于 `cookies/tencent_uploader/<账号>.json`，`submit_publish` 的草稿判定已修为以 `post/post_draft` 接口响应为准）。需要一个不碰抖音状态机的独立视频号发布通道。
- 后端：新增 `backend/app/drama/tencent_publish.py`（`TencentPublishMixin`，并入 `WorkflowRunner` 基类）。守卫只读本工作流新增的 `channels.tencent` 字段，完全不读 `publication`/`status`/`publishedRetention` 等抖音字段，因此抖音已发布、待核对或已替代的版本均可发视频号；仅拦截：未审看或成片哈希不符（`humanReview` + `review_matches(hash_files=True)`）、本版已有视频号 `publishing`/`published` 记录、本集有活动任务（`_assert_episode_available`）、SAU 不可用。发布流程：同步写入 `channels.tencent.status='publishing'` → 后台线程调用 SAU venv Python 执行 `sau_cli.py tencent upload-video --account <账号> --file <成片> --title/--desc/--tags [--draft]`（cwd=SAU 根，15 分钟超时）→ 按退出码写回 `published`/`draft_saved`/`failed` 与回执。回执写入 `02_分集制作/<集号>/07_质检/视频号发布/<集号>_视频号发布记录_<版本>_<时间>_<uuid>.json` 及同名日志（含完整 stdout/stderr、命令、objectId 语义上 SAU 侧幂等不会重复创建）。SAU 根解析顺序：工作流 `integrations.publisherRoot` → 管理器设置新增键 `tencentPublisherRoot`（`settings()`/`save_settings()` 白名单同步增加）。
- API：`GET /projects/{id}/episodes/{episode}/finals/{file_id}/tencent-status?account=&check=`（SAU 就绪状态、cookie 校验可选项、当前记录、登录进程状态）；`POST .../tencent-login`（以 SAU `--headed` 弹出可见浏览器窗口扫码登录，进程句柄记录在模块内并暴露 loginRunning）；`POST .../publish-tencent`（`{sha256, account, draft, headed}`，返回刷新后的本集 detail）。三条端点均不创建 Codex 任务、不占用管理器 Chrome 槽位（SAU 使用自己的 patchright 浏览器）。
- 前端：`Finals.tsx` 新增「视频号发布」按钮与「视频号发布」账号/存草稿行。关键隔离：按钮禁用只取决于审看状态与 `channels.tencent` 自身状态（`publishing`/`published` 禁止重复），不受抖音 `reviewReason`（如“本版已有发布…”）影响；抖音已发布版本照常可用。通道提示 Alert：SAU 未就绪、登录失效（带“打开视频号登录”按钮）、扫码等待中、发布进行中、草稿已保存、发布失败（含 lastError）。`publishing` 期间每 4 秒轮询 tencent-status，结束后拉取最新 detail 并提示结果。`api.ts` 的 `Workflow` 新增 `channels.tencent`，导出 `TencentPublishState`/`TencentChannelStatus` 类型。
- 已知边界：封面自动随发布下发——SAU `--thumbnail-landscape/--thumbnail-portrait` 读取本版 `covers` 中整数精确匹配 4:3/3:4 的已登记封面，缺失或比例不符时跳过该张不报错；地理位置/合集/自主声明为抖音概念，不参与视频号命令；重发已 `published` 的视频号版本仍被拒绝（与抖音防重复一致，重发请用新后期版本）；SAU cookie 失效时的报错直接透传 SAU 消息。已发表的视频号作品平台不支持回改封面，换封面需删除旧作品后用新版本重发。
- 文件：`backend/app/drama/{tencent_publish.py,api.py,runner.py,library.py}`、`backend/tests/test_drama_tencent_publish.py`、`frontend/src/drama/{Finals.tsx,Finals.test.tsx,api.ts}` 及三份主文档。
- 验证：`python -X utf8 -B -m unittest backend.tests.test_drama_tencent_publish -v` 11 项通过（核心用例：抖音已发布的工作流可发视频号且抖音字段逐字段未变；重复发布拦截且不调用 SAU；未审看拒绝；草稿模式 `draft_saved`；SAU 失败记 `failed` 且可重试；SAU 缺失拒绝；`tencentPublisherRoot` 设置兑底；cookie 校验解析；已登记封面随命令下发、缺失/比例错误跳过；API 三条路由含登录进程状态）。`pnpm --dir frontend build` 通过：107 项测试、TypeScript 与生产构建（Finals.test.tsx 新增“抖音已发布版本视频号按钮可用、已发视频号后禁用”用例）。后端全量 419 项通过（跳过 6 项）。
- 同日补充（封面生成与下发）：宜昌Online S00E01 v046 按全局约定用 openai-api-image 技能（gpt-image-2.5-flare high，参考本集成片 @2s 帧 + v035 封面样式）生成竖版/横版底图，PIL 精确裁剪到 1023x1364（3:4）与 1364x1023（4:3），经 `inspect_covers.py` 校验后登记进本版 `covers`（含 path/sha256/ratio/provider/model/source/script/prompt/reference/generatedAt）。`tencent_publish.py` 新增 `_collect_tencent_thumbnails`：发布时从 `covers` 读取比例精确匹配的封面传给 SAU；测试 9→11 项，全量复跑 421 项通过（跳过 6 项）。已发表作品不支持回改封面，新封面自下次发布生效。
- 同日补充（默认可见浏览器）：用户反馈看不到发布过程；视频号通道改为默认 `--headed`（SAU patchright Chromium 可见窗口，与抖音管理器发布的体验一致），前端新增「显示浏览器窗口」开关（默认开启，关闭则传 `--headless`），API payload 增加可选 `headed` 字段；登录流程本就是有头模式不变。

## 2026-11-20：SAU 路径自动发现（新登记剧本不再逐集配置）

- 真实故障：宜昌Online S01E11（新剧本，工作流由“标记已审”登记）点「视频号发布」报“未找到 social-auto-upload 工具”——`integrations.publisherRoot` 只有 AI 制作流程会写入，登记/导入的工作流没有；管理器设置 `tencentPublisherRoot` 也未配置。
- 修复一（自动发现）：`resolve_sau_root(root, state, settings)` 新增第三级回退——从剧目根目录向上最多 5 级查找 `tools/social-auto-upload/sau_cli.py`，同一资料库下的所有剧集开箱即用；解析顺序变为工作流 integrations → 管理器设置 → 向上搜索。三个调用点（status/login/publish）统一传入 projectRoot。
- 修复二（设置持久化）：`AiSettings` API 模型补上 `tencentPublisherRoot` 字段（此前 runner 层支持但 PUT /ai/settings 会剥离该键，导致设置存不进去）；PUT round-trip 已加测试。
- 账号默认：视频号账号全局默认 `wechat_channels`（前端预填 + 服务端默认）；抖音账号沿用 `publish-options` 的 `knownAccounts` 跨集自动带出，无需逐集配置。
- 同日补充（封面通用语义）：「本地封面（缺失时 AI 生成）」成为平台无关约定——视频号通道 `_resolve_tencent_thumbnails` 先用已登记封面，本地封面模式下缺失时调 `cover_image.generate_pair`（管理器 AI 封面模块，OpenAI API 约定，提示词取发布简介 ≥20 字）生成横竖版、`_crop_exact` 精确裁剪到 4:3/3:4、经 `cover_generation.register_covers` 登记后随命令下发；生成不可用或失败不阻塞发布，原因写入 `channels.tencent.coverWarning` 与回执并在前端提示。`publish-tencent` payload 增加 `coverSource`（与发布封面下拉共用取值）。新增 4 项测试；全量 426 项通过（跳过 6 项）。
- 已知边界：向上搜索限 5 级且要求 `tools/social-auto-upload/sau_cli.py` 存在；多 SAU 安装时优先级为 integrations > 设置 > 向上搜索。视频号 cookie 寿命短（实测约 2-3 小时～一夜），过期时成片页红色提示 + 「打开视频号登录」扫码即可。
- 文件：`backend/app/drama/{tencent_publish.py,api.py}`、`backend/tests/test_drama_tencent_publish.py`（13 项）、三份主文档。
- 回滚：撤回 `resolve_sau_root` 的向上搜索分支与 `AiSettings.tencentPublisherRoot` 字段即可；已写入各工作流的 `integrations.publisherRoot` 保留。
- 回滚：从 `WorkflowRunner` 基类移除 `TencentPublishMixin`、删除三个端点与 `Finals.tsx` 的按钮/提示/轮询、撤回 `channels` 字段透传即可；已写入的 `channels.tencent` 记录、回执与日志保留（不影响抖音状态机），SAU cookie 与登录文件保留。

## 2026-11-19：成片页手动确认已发布（任务已结束时补登记）

- 需求：管理器发布任务读到“审核中”即以 `completed`、发布队列 `done` 结束，工作流保持 `status=reviewing`。平台随后通过审核时，`Automation.tsx` 的 `canMarkPublished` 因 `publishQueue.state === 'done'` 不再显示入口，成片页也没有入口，真实结果无法回写，本集长期停在待核对。用户确认要在成片页补一个入口，复用原 `mark-published` 后端校验。
- 后端：`library.py` 的集数详情在每条工作流摘要中新增只读 `publication: {status, method, publishClickedAt, confirmedAt, url, note}`（不含核验截图与证据对象），供成片页判断是否仍待核对。复用既有 `POST /api/drama/ai/tasks/{task_id}/mark-published`（`manual_publication.py`）：不要求队列未 `done`，仍校验任务属发布阶段、版本一致、`expectedUpdatedAt`、任务非活动、无会话清理、工作流未被替代、矩阵账号一致与工作流哈希未变；写入 `02_分集制作/<集号>/07_质检/抖音发布/<集号>_人工确认发布_<版本>_<uuid>.json`，置 `publication.status`/`status` 为 `published`，保留原 AI 回执、核验证据和队列历史。
- 前端：`Finals.tsx` 新增 `tasks`/`onPublicationConfirmed` 入参，按 `projectId + episode + version + target=publish` 取最新发布任务；仅当 `publication.status ∈ {submitted, needs_check, reviewing}`、任务非活动、未人工确认且未进入会话清理时渲染“标记已发布”。弹窗仅链接与备注（均可空），打开时重新 `loadTasks()` 取最新 `updatedAt`；成功回调触发 `App.tsx` 的 `refreshKey` 与 `reloadTasks()`，卡片随后展示人工确认时间与作品链接。`api.ts` 的 `Workflow` 新增 `publication` 可选字段。
- 边界：不新增端点、不新增写库路径；审核未通过时提前标记由弹窗文案提醒，后端仍只记录“用户确认为已发布”的事实；运行中任务、已确认、已替代、账号不一致仍被拒绝；成片页的审看、AI 发布、管理器发布与视频号守卫均不改变。任务页原 `canMarkPublished` 语义保持（队列 `done` 不显示），两个入口互不替代。
- 文件：`backend/app/drama/library.py`、`backend/tests/test_drama_manual_publication.py`、`frontend/src/drama/{Finals.tsx,Finals.test.tsx,App.tsx,api.ts}` 及三份主文档。
- 验证：`python -X utf8 -B -m unittest backend.tests.test_drama_manual_publication -v` 10 项通过（新增：任务已 `completed`、队列 `done`、工作流 `reviewing` 时仍可人工确认，且摘要先报告 `reviewing` 后变为 `published`）；后端全量 423 项通过（跳过 6 项）。`pnpm --dir frontend build` 通过：108 项测试、TypeScript 与生产构建（Finals.test.tsx 新增“提交后任务已结束仍提供标记已发布、确认后隐藏、运行中不提供”用例）。
- 回滚：撤回 `Finals.tsx` 的按钮/弹窗与 `Workflow.publication` 字段、`App.tsx` 传参即可；已写入的人工确认回执与工作流 `published` 状态保留。

## 2026-11-20：视频号缺标题时发布前自动生成文案

- 需求：视频号发布要求 `publishing.title` 非空，缺标题时 `publish_final_to_tencent` 直接抛“发布配置缺少标题”并停在成片页。用户要求标题在发布时自动生成，而不是先手工补文案。
- 后端：新增 `backend/app/drama/publish_copy.py`，`ensure_publishing_copy(root, episode, version, state)` 只读本地记录推导文案后按需回写。标题优先级：已有标题 → 同集其他版本标题（含 `episodeTitle`）→ `合集名` / 项目 `README.md` 首个 H1 / 项目目录名 + “第N集｜本集钩子”。钩子取 `episodeTitle` 或剧本首个标题（先提取《…》并去掉 SxxExx、“剧本与构图执行稿 vNNN”等后缀）；标题上限 30 字，与剧名重复时自动去重。简介优先级：已有简介 → 同集其他版本简介 → 剧本“事故与推进”一句 + “《剧名》第N集，本集完整剧情请看视频。”。不生成话题、AI 声明、封面或发布状态。
- 写入边界：`_persist` 在 `JSON_LOCK` 内重读工作流，校验 `project/episode/version` 一致且 `publishing` 为字典，仅为空字段写入；同时追加 `publishing.autoCopy={source:'local_records', fields, generatedAt}`，已有文案绝不覆盖，审看、发布、封面、保留记录和哈希单据不动。`publication.preparation_fingerprint` 把 `autoCopy` 与 `title/description/tags` 一起从指纹中排除，避免定时发布补封面校验被文案来源标记影响。
- 通道：`TencentPublishMixin.publish_final_to_tencent` 在写 `channels.tencent='publishing'` 前调用 `ensure_publishing_copy`，用返回的标题/简介启动 SAU；`channels.tencent` 与 `07_质检/视频号发布/*.json` 记录 `title`、`description`、`tags`、`copyAutoFilled`，便于核对平台实际收到的文案。自动生成不调用模型、不访问网络，因此不会拖慢发布。
- 前端：`Finals.tsx` 在视频号设置下说明“缺文案自动生成、不覆盖已有文案”；发布启动后若 `copyAutoFilled` 非空，提示补齐的字段与实际标题。`api.ts` 的 `TencentPublishState` 增加 `title` 与 `copyAutoFilled`。
- 文件：`backend/app/drama/{publish_copy.py,tencent_publish.py,publication.py}`、`backend/tests/{test_drama_publish_copy.py,test_drama_tencent_publish.py}`、`frontend/src/drama/{Finals.tsx,Finals.test.tsx,api.ts}` 及三份主文档。
- 验证：`python -X utf8 -B -m unittest backend.tests.test_drama_publish_copy backend.tests.test_drama_tencent_publish -q` 23 项通过；后端全量 434 项通过（跳过 6 项）；`pnpm --dir frontend build` 通过（108 项测试、TypeScript 与生产构建）。真实数据干跑：`我的同事都开挂了 S01E11 v005` 生成“女同事轮流来我工位 第11集｜两个页签互相盖掉”，`宜昌Online S01E11 v001` 生成“宜昌Online 第11集｜空降伍家岗”，均 ≤30 字。
- 回滚：撤回 `publish_copy.py` 与 `tencent_publish.py` 中的调用、`publication.preparation_fingerprint` 的 `autoCopy` 排除项、前端提示即可；已写入工作流的标题/简介、`publishing.autoCopy`、`channels.tencent` 回执与日志保留。

## 2026-11-21：分集列表抖音发布徽标

- 需求：管理器发布核验通过后分集列表只显示工作流状态（如“审核中”），用户要求列表直接标记“抖音已发布”。
- 实现：`library.project_detail()` 扫描本集全部版本工作流的 `publication.status`：任一 `published` → `douyinPublication='published'`；否则命中 `reviewing/submitted/needs_check` → `'reviewing'`；均无 → `''`。只读推导，不写入工作流，无数据迁移；后续新增的无发布版本不会抹掉已有标记（抖音上的作品仍在）。
- 前端：`EpisodeList.tsx` 新增 `douyinBadge()`，用 Ant Design Tag 显示「已发布」（success）/「已发布·审核中」（warning），悬停提示核验来源；`api.ts` 的 `Episode` 增加可选 `douyinPublication`；`drama.css` 增加 `.dm-episode-pub` 尺寸，双主题沿用 Ant Design token。
- 文件：`backend/app/drama/library.py`、`backend/tests/test_drama_library.py`、`frontend/src/drama/{EpisodeList.tsx,EpisodeList.test.tsx,api.ts,drama.css}`。
- 验证：`python -X utf8 -B -m unittest backend.tests.test_drama_library -q` 26 项通过；后端全量 436 项通过（跳过 6 项）；`pnpm --dir frontend build` 通过（109 项测试、TypeScript 与生产构建）。真实数据核验：Vibe知识大赏 16 集（含 S01E38/S01E39/S01E44）返回 `reviewing` 徽标。
- 回滚：撤回 `douyinPublication` 计算与列表徽标渲染即可；工作流 `publication` 记录与发布回执不受影响。

## 2026-11-23：抖音 AI 智能推荐封面主动触发生成

- 现场与根因：管理器发布走“AI智能推荐”封面时，有时会卡住很久，用户手动点编辑器内的「AI生成封面」按钮后速度明显加快。根因：抖音创作者中心的 AI 推荐封面不会在打开编辑器后自动开始生成，需要点「AI生成封面」按钮才触发；`browser_channel._select_first_ai_cover` 此前只被动轮询等待列表就绪，最坏等满 `AI_COVER_TIMEOUT=240` 秒才超时，体感即“卡住半天”。用户手动点按钮即时触发生成，因此更快。
- 修复：`_select_first_ai_cover` 在轮询发现列表未就绪时，主动在当前可见的封面编辑器弹窗内点击一次「AI生成封面」按钮（限定 `.dy-creator-content-modal-wrap` 内、非 disabled、文本精确匹配），只点一次，随后继续轮询等待就绪；按钮不存在或已禁用（如已在生成中）时维持原被动等待，行为不变。就绪判定、第一张选择、「完成」解禁门禁、封面回退与队列语义全部未动。
- 文件与验证：`backend/app/drama/browser_channel.py`、`backend/tests/test_drama_browser_channel.py`（新增 `CoverTriggerCase` 3 项：列表未就绪时点一次按钮、等待期间不重复点击、按钮不可用时维持被动等待）。新增 3 项通过；后端全量 439 项，1 项失败为既有环境依赖（`test_drama_cover_generation` 的 `test_skill_provider_has_its_own_default_model_and_encrypted_key` 需本机存在 `openai-api-image` 技能脚本，与本次改动无关）；前端 109 项测试、TypeScript 与生产构建通过。
- 回滚：还原 `_select_first_ai_cover` 的主动点击分支（删除 `triggered` 逻辑与按钮脚本）即恢复被动等待行为；封面回退、准备记录、证据截图与发布回执均不受影响。

## 2026-11-24 分集封面增加成片取帧和自定义提示词

- 原来的分集封面上下文在缺少剧本时退出，导致外部导入的成片无法从图片页制作封面。现在 `GET .../cover-context` 同时返回可选成片、版本、关联状态和 `scriptError`。`POST .../cover` 可传 `source=script|video|manual`。成片模式传本集扫描得到的 `videoId` 与 `frameTime`，后端校验目录、版本和文件。旧的按剧本请求可继续使用。
- `cover_generation.py` 用本地 FFmpeg 提取所选帧。`cover_image.py` 沿用双版并行渲染，直连模式由 `llm_client.py` 用 multipart 请求 `POST /images/edits`，技能模式使用 `--reference`。按剧本和自定义提示词使用文本生图。输出以整数尺寸裁切至精确的 4:3 和 3:4，按原版本目录另存。[OpenAI Images API](https://developers.openai.com/api/reference/resources/images/methods/edit)
- 成片模式在两张图片成功后复查文件 SHA-256 和工作流状态，沿用 `final_review.register_imported_final` 为导入成片登记 `ready_for_review`，然后更新 `covers` 和 `coverGeneration`，记录视频、时间和哈希。已进入发布或替代流程的版本受原检查保护。自定义提示词和剧本模式可保存独立封面文件，可编辑的工作流会同步登记。生图期间 `runner` 暂占用本集并计入后端活动状态，完成或失败后释放，其他集可并行。
- 前端 `Images.tsx` 使用 `EpisodeCoverModal.tsx`，沿用 Ant Design 和全局主题。`api.ts` 与 `backend/app/drama/api.py` 扩展分集封面字段。`manager_publication.py` 转交后端生成逻辑，沿用原分集 API 路径和现有配置。
- 验证命令为 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`（445 项，跳过 6 项）和 `pnpm --dir frontend build`（109 项前端测试、TypeScript 和生产构建通过）。封面回归覆盖无剧本无工作流、导入成片真实取帧、精确比例、模型请求、同集互斥和失败重试。Vite 桌面浅色和暗色检查使用独立资料库和本地模拟生图服务。
- 回滚时撤回本节涉及的分集封面代码和测试，再重建前端及对应后端。保留已生成图片和成片关联记录。

## 2026-11-24 抖音发布前核对话题热度

- 原因是已登记的发布标签缺少发帖时的抖音数据。`douyin_topics.py` 复用 `publish_copy.script_text` 读取采用剧本，从内容关键字、画面手法、系列定位和已填写文案派生短词。匹配基于本集证据，过滤泛引流词。
- `browser_channel.prepare` 在抖音创作者中心上传成片后试搜最多 12 个候选。通过可见话题结果的名称与数值定位同名项，支持数值及万、亿单位。作品描述保留正文，话题去重后最多 5 个，共用 1000 字限制。优先从候选菜单选取并读回。菜单选取不成功时直接填写已核对名称，查不到可用数值时沿用原标签。再次确认前检查话题及数量。
- 通过原管理器发布准备记录返回可选的 `topicSelection` 字段，记录来源、核对时间、搜索词、实际采用项和填写方式。发布后随回执保存。工作流的原文案、预约交付哈希、账号及单次提交保护沿用原协议。AI 执行器的真实发布回合有同样的话题核对指令。
- 变更涉及 `douyin_topics.py`、`publish_copy.py`、`browser_channel.py`、`manager_publication.py`、`runner.py`、任务页与 API 类型，以及相关后端和前端测试。`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 运行 449 项，跳过 6 项，其余通过。`pnpm --dir frontend build` 的 110 项前端测试、TypeScript 检查和生产构建通过。话题搜索和选择通过独立 Chrome 本地夹具验证。任务展示通过独立 Vite 桌面双主题验证。真实抖音页面已核对 `vibecode` 搜索结果，正式提交待实际发布时验证。
- 回滚可撤回上述变更并重建。历史任务缺少 `topicSelection` 时按原发布记录读取，已写入的证据可保留。

## 2026-11-25 抖音管理器发布账号与 Chrome 配置绑定

- 原因是成片与预约虽然记录发布账号，管理器专用 Chrome 原先共用一份登录。手动发布、定时发布与改用管理器发布均沿用本任务登记的账号，定时任务继续核对预约快照。页面可预先打开对应账号的 Chrome 登录。
- `browser_channel.py` 为账号选择持久化 Chrome 配置，并从创作者中心页面同源读取当前用户身份。旧 `publish-chrome` 目录留在原位，身份确认后可以绑定给匹配的账号。其他账号各用 `publish-chrome-accounts/` 下的独立目录和 CDP 连接。首次精确匹配任务的抖音号、昵称或用户标识后，在 `publish-chrome-accounts.json` 固定平台用户标识。后续登录改了昵称也可凭平台用户标识核对。Cookie 由各自的 Chrome 配置保存。
- 上传前与提交前均核对实际登录身份。身份不匹配或无法读取时，任务停在 `blocked / browser_account`，释放未提交的队列占用。原发布授权仍适用，修复登录后由用户重新准备。旧版准备记录缺少身份校验，尚未提交时需重新准备。已提交的回执与人工核验路径保留。
- `GET /ai/browser-channel` 增加可选 `account`，`POST /ai/browser-channel/launch` 接收可选 `{account}`。无账号的调用仍打开原有配置，兼容图文入口。相关文件包括 `browser_channel.py`、`manager_publication.py`、`runner.py`、`api.py` 和前端成片、预约、任务与 API 类型。无数据库迁移。
- 验证命令为 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 和 `pnpm --dir frontend build`。使用独立 data-dir 验证账号路由、旧配置复用、提交前拦截以及桌面操作。
- 回滚前停止本次发布任务，等连接收尾后撤回本节代码并重建。保留原 Chrome、独立账号目录、账号绑定文件、任务与发布回执。旧版会继续用原 Chrome 配置。

## 2026-11-25 同一成片的管理器发布按账号防重

- 原因是成片页与发布工作线程沿用工作流单一发布记录，原账号发布完成后，按钮会锁住整个成片版本。手动「管理器发布」现在接受独立任务账号，重新核对同一已审成片的路径、版本和 SHA-256，以及本账号是否已有提交。已被替代的成片仍然受保护。
- `manager_publications.py` 维护可选的 `managerPublications`。追加账号任务持久化 `managerTargetAccount`，提交尝试、发布状态、核验和回执按账号写入。原工作流账号及主发布字段保留，副账号沿用成片和文案，使用自己的 Chrome 和账号身份。来自原账号的合集不自动写入副账号表单。发布前通过已核对的平台身份阻止用别名重发同一个账号。
- `browser_channel.py` 在点击前登记发布意图。崩溃、核验不明或发现旧账号回执时保留本任务核验路径。队列按本任务账号读取真实回执，人工确认也写回对应账号。前端展示账号级状态并允许手动选账号。
- 改动涉及 `manager_publications.py`、浏览器发布、管理器任务、队列恢复、人工登记和成片页。新增字段兼容旧工作流和已有账号。后端全量 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 运行 472 项，跳过 6 项，其余通过。`pnpm --dir frontend build` 的 114 项前端测试、TypeScript 检查和生产构建通过。桌面浅色、暗色验证使用独立成片和模拟账号。
- 回滚前停止账号级任务并等连接收尾，保留工作流、账号级记录、回执和各 Chrome 登录目录，再撤回本节代码并重建。

## 2026-11-25 管理器账号扫码登记

- 原因是成片页此前需要先手填账号名，用户无法直接管理已登录账号。新的「管理器账号」入口可打开独立 Chrome 登录，并从创作者中心的同源身份响应读出账号和昵称。完成登记后，成片页直接下拉选择，管理器 Chrome 预约在需要账号时也可选择。
- `browser_accounts.py` 负责账号列表和登记进度，复用 `browser_channel.py` 的 Chrome 配置与平台身份核验。已核对的旧账号可纳入列表。账号配置与发布回执保留，上传和提交前仍各核对一次平台身份。
- 本机 `GET /ai/browser-accounts` 返回账号列表和待登记会话。通过 `POST /ai/browser-accounts/enroll` 打开登记窗口，`POST /ai/browser-accounts/enroll/{id}/check` 核对并登记已登录账号，`DELETE /ai/browser-accounts/enroll/{id}` 取消登记，`POST /ai/browser-accounts/import-legacy` 识别原有发布 Chrome 的登录。前端沿用 Ant Design 和现有主题。
- 创作者接口只返回稳定账号标识时，`browser_channel.py` 读取创作者中心本身使用的同源账号资料接口。仅在平台用户标识一致时补齐昵称和抖音号。旧账号点击「打开 Chrome」核对后刷新显示，任务账号、Chrome 配置和回执仍使用原绑定。[创作者中心](https://creator.douyin.com/creator-micro/home)
- 后端使用 `python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 运行 483 项，跳过 6 项，其余通过。`pnpm --dir frontend build` 的 121 项前端测试、TypeScript 检查和生产构建通过。桌面开发页使用隔离数据验证扫码结果登记，以及旧账号核对后昵称同步到列表和成片下拉框。
- 回滚时取消正在等待的登记并等发布任务收尾，再撤回本节代码并重建。保留 Chrome 配置、账号绑定、工作流与发布回执。

## 2026-11-25 抖音话题截断修复

- 原来的创作者编辑框清除与选区更新在同一脚本中执行，清除结果也未读回。话题确认主要检查末尾新加入的短语，可能漏掉前面搜索过程留下的截断词。`browser_channel.py` 将选择文字与键盘删除分开，确认文本为空后才搜索，候选点击前核对编辑框里的完整搜索词。
- 原生选择后读回整段作品描述。文本写入发现差异时清空后重填一次。封面准备完成后再次核对并修复变动，保存核对后的页面快照。最终点击前在账号核对之后读回正文和话题，发现缺字、残留或多余文本时停止提交。`runner.py` 对 AI 执行器也增加相同要求。
- 原有发布准备记录使用已保存的正文和标签即可核对，无须迁移。改动涉及浏览器通道、AI 发布提示和相关测试。`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 运行 488 项，跳过 6 项，其余通过。`pnpm --dir frontend build` 的 121 项前端测试、TypeScript 检查和生产构建通过。独立 Chrome 本地夹具验证了清除仅删除最后一字、搜索结果先于完整输入、填写末字截断及残留文本阻止确认。
- 回滚时撤回本节的编辑框操作、描述校验和发布提示更新，保留现有发布记录及证据。

## 2026-11-25 发布合集默认沿用项目库名称

- 原因：管理器发布只读取工作流 `publishing.collection.name`，为空时完全不选集；管理器分账号发布还会强制清空合集。项目库剧目名已经稳定，用户希望未显式配置合集时默认使用它。
- `browser_channel._collection_name` 先取工作流合集名，为空时回退 `projectRoot` 的目录名。`prepare` 以 `required=False` 调用 `_select_collection`，账号下没有同名合集时保持不选合并写入 `collectionWarning`，不中断上传、填写和封面准备。分账号发布不再清空合集，发布回执按本账号实际选中的合集写入 `{name}`。
- 前端 `BrowserPreparation` 增加可选 `collectionWarning`，任务页展示已选合集或未选原因。API 路径、任务字段、工作流格式、数据库与 Chrome 登录目录均不变；旧准备记录无需迁移。
- 文件：`backend/app/drama/browser_channel.py`、`backend/tests/test_drama_browser_channel.py`、`frontend/src/drama/{api.ts,Automation.tsx}`。验证：`python -X utf8 -B -m unittest backend.tests.test_drama_browser_channel backend.tests.test_drama_manager_publication backend.tests.test_drama_cover_fallback backend.tests.test_drama_photo_channel -q`（80 项通过）；`pnpm --dir frontend build`（121 项测试、TypeScript 与生产构建通过）。
- 回滚：撤回 `_collection_name` 回退、`required=False`、分账号合集与回执改动即可恢复原行为；保留已生成的准备记录、回执和已发布作品。

## 2026-11-25 发布受阻存草稿与重新准备续用

- 原因：准备失败时页面虽然保留，但重新准备会先 `abandon` 关闭旧标签并新开上传页，整条链路重传成片；抖音草稿和「继续编辑」完全没用上，Chrome 重启后现场也会丢。
- `browser_channel.py` 新增 `_save_draft`：失败且页面仍有发布表单时，关闭残留封面弹层、按按钮文字「暂存离开/存草稿/存为草稿/保存草稿」点击一次，读到保存成功提示或跳转草稿管理才算 `saved`，否则记 `unverified`；页面出现安全验证时完全不点。实测抖音当前发布页的草稿按钮文案为「暂存离开」，该账号的创作者中心没有独立草稿箱入口。`prepare` 的异常分支把 `draft`（含 `videoSha256`、`targetId`、标题、简介、标签）写入准备记录，并把记录挂到异常的 `preparation` 属性上，供任务线程即时展示。
- `prepare(..., previous=)` 的续用顺序：同账号配置下仍在的旧标签页（`saved_tab`）→ 上传页「继续编辑」提示（`continue_editing`）→ 作品管理草稿箱按标题查找并打开（`draft_box`）。实测该账号的草稿入口是上传页的「你还有上次未发布的视频，是否继续编辑？」横幅，作品管理没有草稿箱页签；点「继续编辑」后草稿编辑页的标题、简介和横竖封面都会恢复，话题文本前会多一个 `*` 标记，比对时已归一。草稿箱只按可见文字（草稿箱 → 标题前 12 字 → 编辑）操作，打开后必须读回标题与正文/话题与保存的草稿完全一致才继续，否则关闭并回退全新上传。`_wait_upload_page` 现在返回 `form`/`upload`；上传页若自行恢复了草稿，只有内容匹配本版才继续，避免把本版文案填进别人的草稿。
- `manager_publication._manager_prepare_work` 重新准备时不再先 `abandon` 旧准备，而是把 `previous` 传给 `prepare`；旧标签由 `prepare` 在确认需要全新上传后关闭。失败消息按草稿状态追加「已存入抖音草稿」或「未读到保存确认」。前端 `BrowserPreparation` 增加可选 `draft` 与 `resumedFrom`，任务卡展示保存/续用状态。
- 兼容性：API、Chrome 配置、工作流、数据库均不变；旧准备记录没有 `draft` 时按原流程处理。成片 SHA-256 变化时禁止续用，避免发布旧成片。未新增点击发布的路径，单次发布点击、确认门、账号核对与回执校验保持不变。
- 文件：`backend/app/drama/browser_channel.py`、`backend/app/drama/manager_publication.py`、`backend/tests/test_drama_publication_draft.py`、`backend/tests/test_drama_manager_publication.py`、`backend/tests/test_drama_scheduling.py`、`frontend/src/drama/{api.ts,Automation.tsx,Automation.test.tsx}`。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`（507 项通过，跳过 6 项）；`pnpm --dir frontend build`（123 项前端测试、TypeScript 与生产构建通过）。草稿箱定位为按可见文字的最佳努力路径，失败会安全回退全新上传；建议在真实账号上实测一次存草稿与续用。
- 回滚：撤回上述 `prepare` 存草稿/续用分支、任务消息和前端展示即可恢复原行为；保留已生成的准备记录、抖音草稿和发布回执。

## 2026-11-26 CodeBuddy 只读模型目录

- 原因：CodeBuddy 走 ACP，设置页和单集任务此前只做 `initialize` 握手，模型目录为空，用户只能凭记忆手填模型 ID。CodeBuddy CLI 的支持模型由其动态 `--help` 输出维护，可以在不建立会话的前提下读取。
- `model_catalog.codebuddy_models` 校验程序路径后，用现有 `process_argv` 执行一次 `<codebuddy> --help`（整体限时 25 秒，Windows npm `.cmd` 仍经 cmd 启动）。从输出匹配 `Currently supported: (...)`，按逗号切分，去除空白、去重，过滤超过 255 字符或含控制字符的 ID，返回模型列表和来源说明。
- `load_models` 先查 `CATALOG_LOADERS`，再回退 ACP 握手；`CATALOG_LOADERS` 增加 `codebuddy`。Qoder 和自定义 ACP 仍只握手，不创建会话或推理。目录查询不读取、不写入 CodeBuddy 配置与登录状态，不建立 ACP 会话，不发送提示。
- 前端 `AiModelFields`、API `/api/drama/ai/models` 路径与字段不变；有候选时沿用现有搜索、刷新和手填。帮助没有列表或超时时，保留原有「暂时无法读取模型目录」警告和手填路径。任务的模型快照、续跑、授权、发布队列与数据库均不变。
- 文件：`backend/app/drama/model_catalog.py`、`backend/tests/test_drama_models.py`、`README.md`、本文档及功能说明。
- 验证：真实本机 CodeBuddy CLI 读取到 17 个模型；`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 运行 517 项，跳过 6 项，其余通过；`pnpm --dir frontend build` 的 123 项前端测试、TypeScript 检查与生产构建通过。
- 回滚：从 `CATALOG_LOADERS` 移除 `codebuddy` 并删除 `codebuddy_models` 即恢复仅握手；已保存的模型、任务和会话均保留。

## 2026-11-26 项目容量快照与成片批量删除

- 原因与边界：项目库需要逐剧展示硬盘占用，成片页需要一次清理多个试版；两者都不得削弱既有单条删除保护。容量统计只读，批量删除只处理本集真实成片，不把原片、缺失文件或目录外路径纳入批量协议。
- 容量实现：`Library.workspace_storage()` 先在工作区锁内取得项目 ID 和根路径快照，再逐剧调用 `tree_summary()`；遍历期间不持有 Library 锁，完成后重新核对项目根路径和工作区未变化。`os.walk(..., followlinks=False)` 跳过符号链接及 Windows junction/reparse point，只累计普通文件的 `st_size` 和文件数，单文件读取失败不伪造容量。`list_projects()` 不同步做全量容量扫描。扫描结果按项目返回，单个项目失败写入 `failures`，不阻塞其他剧目。
- 删除复用：原 `delete_video()` 的路径、文件类型、链接、发布状态、替代状态、剪辑输入、剪辑工程及 SHA-256 守卫拆为 `_prepare_video_deletion()`，提交与回执逻辑拆为 `_commit_video_deletion()`。单条删除仍走同一对方法，保持原 API 和清理语义；连续批量删除采用当前选片快照，避免先前已删条目被旧快照写回。
- 批量事务边界：`Library.delete_finals()` 去重并限制 1–100 项，校验“删除N个成片”确认串，确认所有目标均为本集可用成片，并对每一项完成预检后才进入提交循环。预检异常整批抛出且不删除文件；提交阶段 `OSError`／`ValueError` 记为单项失败，成功项照常清理。`WorkflowRunner.delete_finals()` 与单条删除共用 episode 占用检查，运行、排队、等待发布和定时任务继续返回冲突。`POST` 响应保留新鲜 `Detail`、`deletions` 和 `failures`。
- 接口：`GET /api/drama/workspace/storage` 返回 `{workspace, projects:[{projectId,files,bytes,scannedAt}], failures, scannedAt}`；`POST /api/drama/projects/{project_id}/episodes/{episode}/videos/delete` 接收 `{fileIds,confirm}`，沿用 `/api/drama` 的本机 Origin 校验。原 `DELETE .../videos/{file_id}`、整集删除、审看、发布和视频号协议不变，无数据库或素材格式迁移。
- 前端：`App.tsx` 用递增请求序号防止旧工作区容量响应覆盖新工作区，在初始加载、刷新、切换、新建、封面生成和删除后触发异步统计；`ProjectCard.tsx` 展示容量及加载／失败状态。`Finals.tsx` 维护去重选择、全选半选、计数、确认串和失败项，`reconcileFinalSelection()` 在详情刷新后移除消失文件；批量确认使用 Ant Design Modal 和 danger 操作，弹层列出文件与总字节数。主题样式只使用 `--studio-*` 语义变量。
- 文件：`backend/app/drama/{library,runner,api}.py`、`backend/tests/{test_drama_library,test_drama_delete_video}.py`、`frontend/src/drama/{api,App,ProjectCard,Finals,drama.css}`、`ProjectCard.test.tsx`、`Finals.test.tsx`，以及本文档、功能说明和 README。
- 验证：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 运行 525 项，跳过 6 项，其余通过；`pnpm --dir frontend build` 的 130 项前端测试、TypeScript 检查与生产构建通过。专用 5198／7968 端口和独立 `tmp/storage-batch-delete-ui-*` data-dir 使用合成 mp4 完成真实桌面页浅暗主题验收：容量 11.1 KB 显示并在删除后刷新为 7.1 KB；全选 3 个成片时已发布 v001 触发整批预检失败，三个文件全部保留；取消不删；仅选择 v002／v003 并输入正确确认串后成功删除，v001、原片和 v001 工作流保留，v002 工作流及采用账本清理，回执累计 2 条。
- 兼容与回滚：旧客户端忽略新增响应字段；容量是逻辑文件大小而非 NTFS／APFS 分配块。撤回新增路由、runner／library 批量入口、前端批量控件和容量展示并重建即可恢复旧行为，单条删除继续可用。已经删除的本地成片不能由代码回滚恢复，只能从删除前备份找回；回执、其他集数、用户素材、任务和发布证据不得在回滚时清理。正式安装版需重新构建才包含本功能。

## 2026-11-26 跨分集成片批量删除协议

- 原因与边界：原批量选择属于单个 `Detail`，切换 URL 中的分集后组件重挂载会丢失选择。项目级协议只接受本剧目内真实成片，目标身份为 `(episode,fileId)`，不把项目路径、文件系统路径或原片交给客户端提交。
- 接口：新增 `POST /api/drama/projects/{project_id}/finals/delete`，Pydantic 模型限制 1–100 个 `{episode,fileId}`，确认串为去重后的“删除N个成片”。响应为 `{projectId,deletions,failures}`，成功项附集号及完整删除回执，失败项附集号、文件名和原因。原 `POST .../episodes/{episode}/videos/delete` 与 `DELETE .../videos/{file_id}` 保持不变，沿用 `/api/drama` 本机 Origin 校验。
- 事务边界：`WorkflowRunner.delete_project_finals()` 先取得项目根路径，对涉及的全部唯一分集调用 `_assert_episode_available()`，任何运行、排队、等待发布或定时任务冲突都在 Library 提交前拒绝。`Library.delete_project_finals()` 随后归一化、去重并逐集缓存 `root/ep/detail/finals`，对所有目标完成 `_prepare_video_deletion()` 后才进入 `_commit_video_deletion()` 循环；预检异常整批抛出且不删文件，提交期文件无法删除记为单项失败，其余成功项继续。守卫同时读取抖音 `publication`／`managerPublications` 和视频号独立 `channels.tencent`，两平台的 `published`／`publishing` 均拒绝删除。工作流目录或 JSON 不可读时严格遍历与解析失败会直接中止预检，不跳过发布保护；文件 unlink 成功后的关联记录或回执写入失败通过 `cleanupError`／`receiptError` 返回为已删警告，不再误报未删除，选片 `selectionItem` 只在写入成功后置真。
- 前端状态：`App.tsx` 持有 `selectedFinalTargets: FinalSelectionTarget[]`，切换项目时清空，切换分集时保留。`Finals.tsx` 只把当前分集 ID 映射为受控复选框；详情刷新仅通过 `reconcileSelectedFinalTargets()` 清理当前分集消失目标。`FinalBatchDelete.tsx` 在分集标题下渲染项目级批量栏和确认 Modal，因此切换分集或页签仍可见。删除回执通过 `reconcileDeletedFinalTargets()` 立即移除成功目标，失败目标保留；任一选中分集忙碌时禁用按钮，后端仍做最终占用校验。`cleanupError`／`receiptError` 在单条和批量删除界面显示警告，批量栏仍清除已删文件选择。
- 文件：`backend/app/drama/{library,runner,api}.py`、`backend/tests/test_drama_delete_video.py`、`frontend/src/drama/{api,App,Finals,FinalBatchDelete,drama.css}`、`Finals.test.tsx`、`FinalBatchDelete.test.tsx`，以及本文档、功能说明和 README。
- 验证：新增 11 项后端用例覆盖跨集删除与去重、后集受保护时整批不删、原片／未知 ID／确认串／数量限制、任一集任务占用拒绝、API Origin、视频号已发布／发布中保护、回执写入失败仍按已删返回、选片写入失败不误报已清理，以及工作流目录／JSON 不可读时整批拒绝；聚焦删除测试 25 项通过。`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q` 全量 536 项通过（跳过 6 项）；`pnpm --dir frontend build` 的 134 项前端测试、TypeScript 与生产构建通过。5199／7978 端口和独立 `tmp/cross-final-delete-ui-*` data-dir 使用合成 mp4 完成真实桌面页验收：跨集选择从 1 集增至 2 集，抖音已发布 v002 和视频号已发布 v003 分别使整批预检失败且全部文件保留；取消保护项后两项跨集删除成功，仅保护文件和工作流保留，两集各有回执，项目卡片刷新为 3.2 KB。首次验收发现已删的他集目标滞留在批量栏，已改为按成功回执立即清理并补部分失败回归测试，复测批量栏在删除后直接消失。
- 兼容与回滚：旧单集与单条 API、选片 revision、任务互斥、发布证据和清理回执不变，无数据库迁移。撤回跨集模型／路由、runner／library 方法、项目级选择和 `FinalBatchDelete` 并重建即可恢复旧界面。已删除文件不能由代码回滚恢复，只能从删除前备份找回；回滚不得清理其他集数、用户素材、回执、任务或发布证据。正式安装版需重新构建才包含本功能。

## 2026-11-27 成片删除强制放开发布状态

- 原因与边界：11-26 的批量删除把 `reviewing`／`published` 等发布状态作为硬拦截，导致用户明确勾选的已审核成片仍无法删除。新规则以用户勾选和确认弹层为准，单条、单集批量和跨集批量共用同一预检／提交实现。
- 守卫变化：`_prepare_video_deletion()` 不再读取或拒绝抖音 `publication`／`managerPublications`、视频号 `channels.tencent`、`publishedRetention`／`finalRetention` 等发布状态；命中本版 `finalVideo` 的工作流仍加入 `finalWorkflows`，提交时随成片删除。任务占用、路径／链接、SHA-256、剪辑输入、剪辑工程引用和工作流严格遍历／JSON 解析保持不变。
- 前端与回执：`Finals.tsx` 单条操作改称“强制删除”，`FinalBatchDelete.tsx` 明确警告已审核／已发布／待核对／已替代版本也会清理。批量响应、成功项清选择、失败项保留、`cleanupError`／`receiptError` 与逐集回执协议不变；平台作品和质检／发布证据不受本地删除影响。
- Windows 占用处理：`Finals.tsx` 的 `releaseFinalPreviews()` 在单条或批量提交前暂停并移除当前预览的 media source，请求失败且节点仍连接时恢复预览；`FinalBatchDelete.tsx` 在部分失败时保留弹层并展示 `{episode,name,message}`。`App.tsx` 将切项目／切分集重置与同集刷新拆开，批量弹层 key 包含 projectId 和 episodeId，因此部分成功后的详情刷新不会卸载失败弹层。`_commit_video_deletion()` 仅对 `winerror=32` 每 50 ms 重试，最长 1.5 秒，持续占用时返回关闭播放器／浏览器标签页的可操作提示，不识别或结束占用进程。
- 文件与验证：改 `backend/app/drama/library.py`、`backend/tests/test_drama_delete_video.py`、`frontend/src/drama/{App,Finals,FinalBatchDelete}.tsx` 与对应测试、本文档、功能说明、README。聚焦删除测试 28 项通过，覆盖抖音各发布状态、视频号 `published`／`publishing`、管理器发布记录、保留记录、WinError 32 重试与持续占用；后端全量 539 项通过（跳过 6 项），前端 137 项测试、TypeScript 与生产构建通过。隔离 data-dir 的真实桌面页验证已发布与审核中成片跨集强删、两个工作流与采用账本同步清理、两集回执完整、WinError 32 部分失败时弹层保留、释放占用后重试成功、选择栏消失及项目容量刷新；整集删除的原有发布保护不变。
- 兼容与回滚：API 路径和请求／响应结构不变，无数据库迁移。恢复发布状态守卫和原确认文案并重建即可回滚；已强制删除的本地文件不能由代码恢复，只能从删除前备份找回。

## 2026-11-28 项目库重命名与抖音合集大小写匹配

- 原因与边界：项目库名就是剧目目录名，抖音发布在工作流未登记合集时按目录名回退匹配合集，此前比较是精确等值，"Vibe知识大赏"（项目）与"vibe知识大赏"（抖音合集）大小写不同就无法自动选中。需要支持在管理器内重命名剧目，并让合集匹配容忍大小写差异；不得移动、覆盖用户素材，不得在改名时留下不可续跑的旧任务。
- 抖音合集匹配：`browser_channel._select_collection()` 的下拉精确/前缀匹配、选中读回和 `_ensure_form()` 的合集一致性核对全部改为大小写折叠比较；抖音下拉选项文本、发布页实际值仍按原文读回并写进回执。标题、简介、自主声明等其他核对保持精确。
- `Library.rename_project(project_id, new_name)`：剧名校验与新建剧目同一规则（1–80 字、无路径分隔符与特殊字符、不以点/空格结尾）；只允许 `01_剧集项目/<剧名>` 层，单剧模式、符号链接/联接点目录直接拒绝；同名冲突在 Windows 大小写不敏感文件系统上用 `os.path.normcase` 判同——仅大小写差异视为同目录允许改名（`Vibe知识大赏` → `vibe知识大赏`），真实同名目录拒绝；`os.rename` 对 `winerror=32` 占用重试 1.5 秒，仍占用提示关闭播放器/预览窗口。改名后清空 `projects/files` 缓存。
- 记录同步：`_sync_records_after_rename()` 遍历剧目树内 JSON（跳过隐藏目录、`node_modules`、`__pycache__`、`99_临时文件`），把顶层 `project == 旧名` 的记录改为新名，覆盖工作流（`library.episode` 归属校验、`publication.py`/`publish_copy.py`/`publication_recovery.py`/`browser_channel.py` 均按此核对）、选片、`00_项目管理/本地工作流配置.json`（冷却策略）、`07_质检/抖音发布` 发布回执（发布恢复核对）与图文草稿；工作流 `publishing.collection.name` 等于旧名时一并改写。文件名（如封面图）不改。`00_项目管理/剧目重命名记录.json` 记录每次 `renamedAt/from/to/records`，写入失败只返回 `warning`。
- 任务记录：`WorkflowRunner.rename_project()` 先按删除整剧同款占用预检（封面生成中、`ACTIVE | {scheduled_for_publish}`、`clients/workers`、`_holds_publication_channel` 任一命中即 409），改名成功后改写 `ai-tasks/<id>/task.json` 的 `projectId/projectName/projectRoot`（新 ID 为新路径 `identity()`），旧任务保持可续跑、可清理；`projectId` 缺失时不写空值。
- 接口：新增 `POST /api/drama/projects/{project_id}/rename`（复用 `ProjectPayload`），成功返回 `{oldName,name,path,projectId,recordsUpdated,tasksUpdated,warning?}`；`ValueError→400`、`FileExistsError→409` 映射沿用 `api.call`。项目 ID 变化是预期行为（ID 为路径哈希），旧打开链接需从项目库重新进入。
- 前端：`ProjectCard` 新增"重命名剧目"图标按钮，剧目概览页新增同名入口；新增 `ProjectRenameModal`（`projectRenameReady` 要求改名且不含非法字符）与 `ProjectRename` 类型；成功后刷新工作区列表，若重命名的是当前打开剧目则跳转到新项目 ID，同时刷新任务列表。
- 文件：`backend/app/drama/{library,runner,api,browser_channel}.py`、`backend/tests/test_drama_rename_project.py`（新增 10 项）、`frontend/src/drama/{api.ts,App.tsx,ProjectCard.tsx,ProjectRenameModal.tsx,ProjectRenameModal.test.tsx}`，以及本文档、功能说明和 README。无数据库迁移，不改选片 revision、发布授权、剪辑协议、用户技能或全局 Codex 配置。
- 验证：新增用例覆盖目录改名与记录同步、归属校验保持通过、发布回执同步、仅大小写改名、非法/同名/单剧拒绝、任务占用拒绝、任务记录改写与旧任务按新归属可续跑清理、API 200/400/422；后端全量 549 项通过（跳过 6 项），前端 139 项测试、TypeScript 与生产构建通过。
- 兼容与回滚：旧客户端忽略新增字段；历史回执的 `project` 字段会被同步为新名以保持发布恢复/归属核对可用，原始改名历史由重命名回执保留。撤回 rename 路由、`rename_project`/`_sync_records_after_rename`、任务改写、重命名弹窗并重建即可回滚；合集匹配回滚即恢复精确比较。已改名的目录不会自动恢复，可用重命名功能改回。正式安装版需重新构建才包含本功能。

## 2026-11-28 成片页快速打开成片文件夹

- 需求与边界：成片页增加"打开成片文件夹"，一键在文件管理器中定位本集成片；只读打开，不改素材。沿用封面文件夹的 `reveal_path` 桌面命令（Windows `explorer /select`、macOS `open -R`），仅在桌面壳可用。
- 定位规则：`finalsFolderEntries(detail)` 从本集 Detail 的 `kind=final` 且本地存在的成片里收集去重后的所在文件夹（`absolutePath` 为后端返回的文件绝对路径，按正反斜杠统一裁出父目录），`preferredFinalsFolder()` 优先选含 `03_交付成片` 的交付目录，否则取列表第一个；无本地成片时不渲染按钮。打开动作对所选文件夹内的首个成片执行 `revealPath`（资源管理器打开该文件夹并选中文件），失败提示目录不在本地。
- 文件：`frontend/src/drama/Finals.tsx`（`finalsFolderEntries`/`preferredFinalsFolder` 工具函数与全选行按钮）、`frontend/src/drama/drama.css`（`.dm-final-open-folder` 右对齐）、`frontend/src/drama/Finals.test.tsx`（新增 3 项）、本文档与功能说明、README。不改后端 API 与桌面命令协议。
- 验证：`pnpm --dir frontend build` 的 142 项测试、TypeScript 与生产构建通过；开发页冒烟确认成片卡片正常渲染、纯浏览器运行时不显示该按钮（与桌面限定一致）。回滚撤回按钮、工具函数与样式并重建即可。

## 2026-11-28 发布记录可作废（平台作品删除后释放账号重发）

- 需求：管理器/AI 通道发布的成片被用户在抖音端手动删除后，原「审核中/待核对/发布中」记录永久占用账号（`assert_can_publish` 与成片页 `managerPublicationBlocksAccount` 双重拦截），同账号无法重发本版；需要显式作废入口。
- 后端：新增 `POST /api/drama/ai/tasks/{task_id}/discard-publication`（`manual_publication.py::discard_publication`，复用 `MarkPublishedPayload` 的 `version`/`expectedUpdatedAt`/`note`）。守卫沿用 mark-published：目标为 publish、已入发布阶段、版本一致、任务不在 `workers/clients` 且非活动状态、原工作区、工作流路径归属。仅允许 `publishing|submitted|needs_check|reviewing` 状态的记录；分账号记录经 `manager_publications.save_result` 置 `cancelled`（保留原回执字段），并把工作流级 `publishing|reviewing` 状态降级为 `ready_to_publish`；主记录置 `cancelled` 且 `status` 置 `ready_to_publish`。写 `02_分集制作/<集号>/07_质检/抖音发布/<集号>_发布记录作废_<版本>[_<账号键>]_<uuid>.json`（`originalStatus`/`discardedAt`/`note`），队列置 `done` 并 `_reconcile_publication_holders`。`manager_publications._is_submission` 对 `cancelled` 直接返回 False（含 `clickAttemptedAt` 残留的记录），因此不再占用账号、不再参与 `has_scoped_publication` 的整集删除保护；`PENDING_PUBLICATION` 不变。
- 前端：`Finals.tsx` 主记录在「标记已发布」旁、分账号记录在「管理器发布记录」列表内各渲染带 Popconfirm 的红色「作废记录」（仅记录关联任务已结束时显示）；`managerPublicationNonBlockingStatuses`（原 retryable 集合）加入 `cancelled`，标签「已作废」。作废成功后刷新详情与任务，账号选择与「管理器发布」立即解禁。
- 兼容与回滚：已发布记录不可作废；`mark-published`、预约、会话清理协议不变；无数据迁移，历史记录未作废前行为不变。验证：后端全量 553 项通过（新增 4 项：主记录作废/分账号含点击证据作废/已发布与运行中拒绝/路由冒烟）、前端 143 项（新增 1 项渲染与占用断言）与生产构建通过。回滚撤回路由与按钮即可；已作废记录与回执保留，如需恢复占用把记录状态改回原值并删除作废回执。
