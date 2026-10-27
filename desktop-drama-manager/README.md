# ZLY 漫剧管理

基于已有 ZLY 智能剪辑引擎的独立 Windows 桌面应用。分支 `codex/local-drama-manager`，项目、数据库、签名密钥和 WebView 配置与原智能剪辑、导演台分离。

## 使用

安装 `tmp/target-build/release/bundle/nsis/ZLY 漫剧管理_1.0.1_x64-setup.exe`，或在本源码工作树双击根目录的 `启动漫剧管理.bat`。应用数据位于 `%LOCALAPPDATA%/com.zly.dramamanager`，默认导出位于用户视频目录的 `ZLY 漫剧管理`。

1. 连接含 `01_剧集项目` 的工作区，或含 `02_分集制作` 的单剧目录；无需搬迁或上传文件。
2. 打开剧目和集数，阅读剧本，查看分镜、提示词、图片、成片及工作流。文档默认显示数值版本最高的文件；这不代表内容已获验收。
3. 分镜页按镜头查看各版本和 take，播放原片，查看生成记录和资产 ID；每个镜头选择一条，记录理由。
4. 点击“用选片进入剪辑”。在独立工程库内创建时间线；相同选片复用原工程，不覆盖手工修改。已有素材缺失或 SHA-256 改变时要求重新核对。
5. 点击“AI 制作”，指定后期版本，选择制作到待发布或制作并发布。任务页显示进度、中断和需要处理的步骤，可继续原 Codex 会话。

扫描不修改剧目。选片写入对应集数 `06_后期工程/选片/<集号>_选片.json`，使用 revision 乐观锁和素材 SHA-256；不会改写已有生成、工作流或发布记录。已清理媒体保留来源与清理状态，管理端不自动恢复、重生成或上传。

新剧目调用所选多剧工作区既有的 `tools/新建剧集.ps1`，拒绝同名覆盖。单剧模式不提供跨剧创建。

## AI 执行器

自动查找本机 `codex.exe` 和 `$CODEX_HOME/skills/local-drama-workflow/SKILL.md`；设置中可以指定实际路径及模型。模型留空沿用 Codex 当前供应商、账号与权限配置，不在本应用保存 API Key 或 Cookie。

1.0.1 起使用本机 `codex app-server` 的双向 stdio 协议，记录会话 ID、结构化结果与任务日志。新任务和旧任务续跑均明确使用 `workspace-write`，只把本剧目录和本管理端工程库加入可写范围；额外命令、文件、网络、工具及网站授权通过任务内卡片等待用户明确回复。不会把未回复自动当作拒绝，也不会自动批准、改写全局网站策略或收集密码/验证码。

续跑使用 `thread/resume` 继续原 session，覆盖旧 `exec` 的只读运行策略，不新建制作/发布任务。1.0.0 的“用户拒绝授权”记录保留；这类非交互失败不证明用户点击过拒绝。已有实际网站拒绝仍需通过正常授权处理，客户端不绕过。授权连接中断时原请求失效，旧按钮返回冲突，不能重放。

剪辑调用明确指定本包内 `zly-edit.exe` 与本管理端 data-dir，避免写入旧剪辑工具工程库。原 skill 不做复制或分叉，也未修改 Codex / WorkBuddy 两端技能。协议说明参考 [Codex App Server](https://learn.chatgpt.com/docs/app-server)。

一键流程依赖 Codex 中真实可用的 WorkRally、图片生成与日常 Chrome 工具。缺少工具、权限、登录或验证码时停止在明确状态。AI 回合结束不等于发布成功；以本集实际工作流和 creator_ui 发布回执为准。首次交付完成模型响应及工具发现检查，没有对生产剧集实际生成或发布。

## 开发与构建

- API：`python -X utf8 -B backend/drama_main.py --data-dir <独立测试目录> --port 7868`
- UI：`pnpm --dir frontend dev:drama`（5178，代理至 7868）。默认只验证桌面。
- 构建前端：`pnpm --dir frontend build:drama`
- 新模块测试：在 `backend` 中运行 `python -X utf8 -B -m unittest discover -s tests -p test_drama_library.py -q`（需要 httpx）。
- 剪辑回归：根目录运行 `python -X utf8 -B -m unittest backend.tests.test_standalone_smart_edit -q`。
- 真实本地权限探针：`python -X utf8 -B backend/tests/probe_codex_permissions.py`，只在本项目临时目录验证两处 JSON 写入，不访问浏览器或制作/发布接口。
- 授权 UI 夹具：`python -X utf8 -B backend/tests/serve_drama_approval_ui.py`，7871 上使用本机协议进程展示等待/回复流程，不连接真实模型或网站。
- Windows 包：`powershell -NoProfile -ExecutionPolicy Bypass -File desktop-drama-manager/build.ps1 -NodeDir <Node20目录> -BuildPython <已有构建环境python> -FfmpegDir <FFmpeg与许可证目录> -TargetDir tmp/target-build`。

首次使用新的构建环境可省略 `-BuildPython`，用 `-PythonExe` 指定 Python 3.10。普通安装用户无需另装 Python / Node / FFmpeg；AI 工作流仍需要本机 Codex 与现有技能环境。安装包含本地引擎、CLI、FFmpeg/FFprobe；所有应用服务只监听随机回环端口。

验证覆盖目录/版本解析、缺失与清理状态、越界路径、选片冲突/哈希、真实视频导入与复用、Range 视频读取、跨站限制、Codex 任务保存/会话恢复，以及既有剪辑回归。真实抖音完整发布须按用户明确指定的集数执行验收。
