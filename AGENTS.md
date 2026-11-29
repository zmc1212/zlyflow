# ZLY 本地漫剧管理器项目规则

## 开始工作前

1. 阅读本文件、`README.md`、`功能说明与扩展指南.md` 和 `docs/ARCHITECTURE.md`；桌面开发与构建详见 `desktop-drama-manager/README.md`。
2. 以当前源码和架构快照为准。修改前检查工作区状态，保留用户已有改动，不回滚无关文件。
3. 默认使用简体中文交流；代码、命令、路径、API 名称和错误信息保持原文。日常分析与进度直接回复，只有明确长期价值或项目要求时才保存独立文档。

## 项目范围与运行边界

- 本仓库只保留本地漫剧资料库、分镜选片、单镜返修、Codex AI 工作流与内置剪辑、转写、导出，以及对应桌面壳（Windows / macOS）。
- `frontend/src/drama` 是管理器入口；`frontend/src/standalone` 和其 `smart-edit/` 是本地剪辑界面；主题由根级 Provider 驱动。
- 后端入口是 `backend/drama_main.py`，`backend/app/drama` 管理剧目和 AI 任务。`standalone`、`director_assistant`、`media_studio` 中留下的模块均为本地剪辑依赖，名称保留以兼容现有调用。
- `desktop-drama-manager` 是唯一桌面壳。不要恢复旧视频工作台、导演台、ComfyUI、七牛云、MySQL 或服务器部署代码。
- 双击 `启动漫剧管理开发版.bat`（Windows）或 `启动漫剧管理开发版.command`（macOS）启动源码后端、Vite 与真实 Tauri 窗口；前端默认 `127.0.0.1:5178`，后端默认 `127.0.0.1:7868`，端口占用自动回退。显式端口冲突报错，不关闭其他服务。
- 开发 UI 在 Vite 页面自查，不用旧 release 的静态快照验证源码。前端热更新、Python 安全重启、Rust 增量编译；开发不反复制作安装包。
- 前端生产构建必须使用 `pnpm --dir frontend build` 或 `build:drama`，两者均通过 `clean-dist.mjs` 清理 `frontend/drama-dist`。Windows 清理使用校验后的绝对路径与 PowerShell `Remove-Item -LiteralPath`。
- `启动漫剧管理.bat` / `启动漫剧管理.command` 运行已有正式构建；源码清理后交付新安装包需执行 `desktop-drama-manager/build.ps1`（Windows）或 `desktop-drama-manager/build-mac.sh`（macOS）。
- 默认应用数据在 `%LOCALAPPDATA%/com.zly.dramamanager`（macOS 为 `~/Library/Application Support/com.zly.dramamanager`，由 `backend/app/platform_paths.py` 统一解析，不要在别处硬编码平台路径）；测试必须使用独立临时 data-dir。不要同时用开发版和正式版操作同一数据目录。
- 剧目扫描只读；选片写入对应集数的 `06_后期工程/选片/`，必须保留 revision 乐观锁、素材哈希和越界路径校验。不要清理用户剧本、视频、选片、工作流记录或应用数据库。
- AI 任务通过本机 Codex App Server 和现有技能执行。保留当前完全访问设置、授权协议、原会话续跑与单镜返修边界；不得复制、分叉或改写用户技能和全局 Codex 配置。
- `/api/standalone`、`/api/projects/{id}/smart-edit` 及 `zly-edit` CLI 是既有本地剪辑协议，保持兼容。健康检查中的 `app=ZLY 智能剪辑` 是工作流技能兼容标识，不是旧产品入口。

## 界面标准

- 统一使用现有 Ant Design 表单、选择、输入、弹层、表格和反馈组件。不要重复手写同功能 UI 或增加同功能本地包装层。
- 统一支持浅色和暗色主题，浅色默认，选择按浏览器持久化。使用根级 Provider、Ant Design token 和 `data-theme`，不在页面维护独立主题状态。
- 颜色优先使用 `--studio-*` 语义变量或 Ant Design token。浅色画布 `#f8f9fa`、表面 `#ffffff`、主文本 `#171a1f`；暗色画布 `#0f1115`、表面 `#171a20`、抬升表面 `#1e2229`、主文本 `#f3f5f7`。弹层必须继承当前主题。
- 标签、说明、数据与状态在双主题下必须清晰；状态不能只靠颜色表达。
- 默认只开发和验证桌面端，不主动进行手机适配、移动视口或移动截图。只有用户当前任务明确要求时才进行。
- 新增 UI 依赖应维护活跃、许可清晰并锁定版本；升级后完成构建与桌面回归。

## 变更与验证

- 涉及目录、入口、端口、API、数据库、任务协议或前端状态的重大变更，必须同步更新 `docs/ARCHITECTURE.md`、`功能说明与扩展指南.md`（末尾带日期章节）和 `README.md`。
- 记录日期、原因、受影响文件、兼容性、验证命令和回滚方式；至少执行后端测试、前端构建，涉及界面补充桌面端检查。
- 后端测试：`python -X utf8 -B -m unittest discover -s backend/tests -p "test_*.py" -q`。
- 前端构建：`pnpm --dir frontend build`（包含前端测试与 TypeScript 检查）。
- 测试代码放 `backend/tests/` 或 `frontend/src/**/*.test.ts(x)`。临时脚本、日志、截图和 UI 资料只能放已忽略的 `test-results/`、`tmp/` 或 `.tmp/`，验证后及时清理。
- 严禁在根目录或业务源码目录生成临时测试脚本、调试日志或截图；不要提交测试输出、缓存、打包资源和数据库。
