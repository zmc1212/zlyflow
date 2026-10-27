---
name: ZLY 漫剧管理桌面界面
description: 本地漫剧资料库、分镜选片、AI 工作流与内置剪辑的双主题操作界面
colors:
  primary: "#435ce8"
  primary-hover: "#526bf2"
  primary-active: "#344bcf"
  primary-dark: "#5b65e6"
  primary-dark-hover: "#6974ef"
  accent-dark: "#9aa8ff"
  canvas: "#f8f9fa"
  chrome: "#ffffff"
  surface: "#ffffff"
  surface-raised: "#f4f6f8"
  canvas-dark: "#0f1115"
  chrome-dark: "#13161b"
  surface-dark: "#171a20"
  surface-raised-dark: "#1e2229"
  field-dark: "#20252d"
  hover-light: "rgba(15, 23, 42, .05)"
  hover-dark: "rgba(255, 255, 255, .07)"
  border-light: "rgba(15, 23, 42, .08)"
  border-dark: "rgba(255, 255, 255, .10)"
  border-strong-light: "rgba(15, 23, 42, .16)"
  border-strong-dark: "rgba(255, 255, 255, .18)"
  primary-soft-light: "rgba(67, 92, 232, .10)"
  primary-soft-dark: "rgba(127, 141, 246, .17)"
  text: "#171a1f"
  text-dark: "#f3f5f7"
  text-secondary: "#4b5563"
  text-secondary-dark: "#c0c7d0"
  text-muted: "#6b7280"
  text-muted-dark: "#9ba5b1"
  text-subtle: "#7c8794"
  text-subtle-dark: "#929ca8"
  success: "#047857"
  success-dark: "#6ee7b7"
  warning: "#b45309"
  warning-dark: "#fbbf24"
  danger: "#b91c1c"
  danger-dark: "#fda4af"
  media: "#111827"
  media-dark: "#090b0f"
  scrim: "rgba(9, 12, 17, .72)"
  scrim-dark: "rgba(3, 5, 8, .82)"
  focus: "rgba(67, 92, 232, .28)"
  focus-dark: "rgba(154, 168, 255, .34)"
typography:
  display:
    fontFamily: '"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "27px"
    fontWeight: 650
    lineHeight: 1.35
    letterSpacing: "-0.025em"
  headline:
    fontFamily: '"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "24px"
    fontWeight: 650
    lineHeight: 1.5
    letterSpacing: "-0.02em"
  title:
    fontFamily: '"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.5
  body:
    fontFamily: '"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.7
  label:
    fontFamily: '"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "11px"
    fontWeight: 500
    lineHeight: 1.5
  mono:
    fontFamily: 'Consolas, "Microsoft YaHei", ui-monospace, monospace'
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.85
rounded:
  sm: "4px"
  md: "8px"
  lg: "12px"
  xl: "14px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  2xl: "24px"
  3xl: "30px"
  page: "38px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "#ffffff"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "0 16px"
    height: "40px"
  button-default:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "0 16px"
    height: "40px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.text-secondary}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "36px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "40px"
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    padding: "16px"
    height: "auto"
  library-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.xl}"
    padding: "0"
    height: "auto"
---

# Design System: ZLY 漫剧管理桌面界面

## Overview

**Creative North Star: "可回溯的制作桌面"**

这是一个面向本地创作者的 Operate 界面：把目录、版本、镜头选择、提示词、清理结果、AI 运行与剪辑工程放在同一条可追踪路径里。视觉优先级由任务而不是装饰决定；浅色默认给资料阅读留出宽阔的纸面画布，暗色用于夜间媒体检查，蓝色只承担当前路径、主要动作和可采用状态。

界面实际继承 Ant Design、Lucide、`StudioThemeProvider` 和 `--studio-*` 语义变量。`dm-*` 管理端、`sa-*` 独立工程入口与 `se-*` 内置剪辑器各自限定样式范围，但共享同一组主题角色、焦点语义和控件高度。媒体预览刻意保持近黑色，避免视频画面被浅色页面抢走注意力。

当前文档依据 `frontend/src/drama`、全局主题/样式和 standalone 编辑器代码，以及 `.impeccable/review/` 中真实桌面视口截图整理。既有截图是 Chrome 桌面页夹具（1920×919 与 1920×863）；本次授权确认夹具 `approval-waiting.png`、`approval-answered.png`、`approval-waiting-dark.png` 均为 1920×863。它们不代表原生 Tauri 视觉验收；本文也不宣称新的品牌批准、性能结论或实际生成/发布结果。

**Key Characteristics:**

- 目录优先：先看到真实项目、集数和文件来源，再进入操作。
- 冷中性色表面配单一蓝色操作强调，状态同时由文字、图标或标签表达。
- 版本、可播放性、采用状态、清理状态和发布回执彼此分层，不互相替代。
- 分镜页与剪辑器都以多栏工作区承载高密度信息，播放器和时间线保持独立的近黑/调色层。
- 浅色为默认，暗色通过根级 Provider、Ant Design token 与 `data-theme` 一起切换。
- 授权确认是任务内的显式等待态：请求范围、回答控件、当前请求动作和独立停止入口都留在任务上下文中。

**The Traceability-First Rule.** 任何“采用”“已清理”“需要处理”或发布相关状态都必须保留可读的来源、原因或回执；颜色不是唯一含义。

## Colors

调色是冷白/冷灰工作台配 Studio Blue 操作强调，并以近黑媒体层隔离画面。浅色和暗色共享语义角色，但不共享底色；暗色通过 `data-theme="dark"` 重映射 `--studio-*` 变量。

### Primary

- **Studio Blue** (`#435ce8`；暗色 `#5b65e6`)：Ant Design primary、当前导航、主按钮、选片与时间线选中状态。
- **Blue Hover / Active** (`#526bf2` / `#344bcf`；暗色 hover `#6974ef`)：主动作的悬停和按下反馈，不另造高饱和强调色。
- **Dark Accent Text** (`#9aa8ff`)：暗色主题中需要在深表面上保持对比的链接、活动文本与选中标签。

### Neutral

- **Canvas / Chrome / Surface / Raised** (`#f8f9fa` / `#ffffff` / `#ffffff` / `#f4f6f8`)：页面画布、侧栏与顶栏、内容面、抬升面；暗色对应 `#0f1115`、`#13161b`、`#171a20`、`#1e2229`。
- **Field Dark** (`#20252d`)：暗色输入与可编辑字段的独立层，不把所有区域压成纯黑。
- **Text / Secondary / Muted / Subtle** (`#171a1f`、`#4b5563`、`#6b7280`、`#7c8794`)：标题、正文、辅助说明与弱提示；暗色对应 `#f3f5f7`、`#c0c7d0`、`#9ba5b1`、`#929ca8`。
- **Border / Strong Border** (`rgba(15, 23, 42, .08)` / `rgba(15, 23, 42, .16)`)：分栏、表面边界和焦点前的结构线；暗色使用白色 0.10 / 0.18 的对应层级。
- **Semantic Status**：成功、警告、危险分别使用 `#047857`、`#b45309`、`#b91c1c`；暗色改为 `#6ee7b7`、`#fbbf24`、`#fda4af`。每种状态同时显示文字或图标。
- **Media / Scrim** (`#111827` / `rgba(9, 12, 17, .72)`)：播放器和弹层遮罩；暗色媒体为 `#090b0f`，遮罩加深。

**The Two-Surface Rule.** 内容表面始终通过 canvas、chrome、surface、raised 的色阶建立层次；播放器可以近黑，但资料、表单和任务状态不能退化成一整块纯黑。

## Typography

**Display Font:** `"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif`

**Body Font:** `"Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif`

**Label/Mono Font:** 标签继续使用中文阅读字体；代码、文件原文和时间码使用 `Consolas, "Microsoft YaHei", ui-monospace, monospace`。

**Character:** 中文阅读字体让项目名、剧本和状态文案保持 Windows 桌面上的稳定可读性。标题用中等偏高字重建立操作层级，辅助信息显著缩小但保留对比；等宽只出现在技术信息，不承担装饰。

### Hierarchy

- **Display** (650, `27px`, `1.35`)：项目库页标题等入口级标题。
- **Headline** (650, `24px`, `1.5`)：集数页标题和主要工作区标题。
- **Title** (600, `16px`, `1.5`)：项目卡、面板标题和剧目/集数标签。
- **Body** (400, `13px`, `1.7`)：导航、说明、表单帮助和一般操作文字；长剧本文本限制在约 `78ch`。
- **Label** (500, `11px`, `1.5`)：版本、状态、路径和密集工作区的短标签。
- **Mono** (400, `12px`, `1.85`)：Markdown 原文、文件内容和时间码；时间值使用 tabular numerals。

**The Functional-Mono Rule.** 等宽排版只服务于代码、文件原文、路径和时间码；标题、导航和按钮保持中文阅读字体。

## Layout

管理端占满桌面视口（`100dvh`）。`.dm-app` 默认是 `210px` 全局侧栏加内容区；窄桌面调整为 `185px`。顶栏高度为 `66px`，项目库页以约 `38px` 页面内边距、自动填充的 `250px` 以上项目卡和 `24px` 横向间距排列；独立剪辑工程列表的内容最大宽度为 `1280px`，卡片最小宽度为 `270px`。

进入剧目后，内容区增加 `220px` 集数栏。集数栏可搜索并以集号、标题、版本和资料状态组织；右侧用页头与 Ant Design Tabs 分出剧本、分镜选片、分镜与提示词、图片与封面、成片、工作流与记录。剧本页是 `235px` 文件列表加流式阅读区，阅读正文最大宽度为 `78ch`；窄桌面文件栏收至 `200px`。

分镜工作区是 `125px` 镜头列表、流体播放器/多 take 区和 `300px` 来源检查器的三栏结构；窄桌面约为 `105px / fluid / 260px`。播放器采用 `16:10` 容器，多 take 以至少 `120px` 的缩略图栅格排列。工作流任务页是 `280px` 任务列表加主日志区；执行抽屉宽度为 `500px`。当任务为 `waiting_for_input` 时，主日志上方显示警告提示与权限范围摘要，授权/回答请求以最多 `58vh` 高、间距 `14px` 的局部滚动卡片列表呈现。

独立剪辑器的 standalone 入口保留 `10px 12px 12px` 外边距，编辑器本体按素材库、预览、属性检查器和下方时间线组织。常规工作台列为 `280px / minmax(260px, 1fr) / 250px`；超宽屏扩到 `320px / fluid / 280px`，时间线通常占 `292px`，矮视口收至约 `235px`。本设计记录以桌面端为边界，未把移动端或原生 Tauri 尺寸当作已验证事实。

间距以 `4 / 8 / 12 / 16 / 20 / 24px` 为常用节奏，页面级留白约 `30–38px`；长内容通过局部滚动容器承载，避免播放器、检查器和任务日志互相挤压。

## Elevation & Depth

系统主要靠色调分层和 1px 语义边框传达深度，卡片和工作面默认不漂浮。浅色独立工程卡在 hover/focus 时抬升 `2px` 并使用柔和阴影；暗色使用更深、更宽的环境阴影。弹层以统一 scrim、raised surface 和同一主题的 Ant Design token 承载，媒体区用近黑背景与内容面明确区隔。

### Shadow Vocabulary

- **Light ambient** (`0 16px 36px rgba(22, 31, 44, .12)`)：独立工程卡 hover/focus 与浅色下拉/弹层。
- **Dark ambient** (`0 18px 46px rgba(0, 0, 0, .42)`)：暗色工程卡、下拉和 raised surface。
- **Primary soft glow**：品牌标记使用主色的低透明度阴影，保持轻量，不把按钮做成霓虹灯。

**The Toned-Plane Rule.** 先用 surface 层级和边界说明结构，只有可交互抬升态或真正的弹层才使用阴影。

## Shapes

基础表面和控件使用温和的 `8px` 圆角；项目封面使用 `12px`，standalone 工程卡使用 `14px`，授权请求卡使用 `10px`，品牌标记约 `10px`，小状态和时长标记使用 `4px`，工程名徽章与选中状态胶囊使用 `999px`。分镜播放器和图片缩略图保持约 `8–9px`，时间线片段使用更紧的 `4px`。

边框是细而克制的结构线，选中状态通常是 primary-soft 填充配主色文字/边框。`dm-*` 控件和 `se-*` 编辑器控件都保留明显的 `2px` `focus-visible` 轮廓并带小偏移；不要用圆角、阴影或颜色替代键盘焦点。

## Components

### Buttons

按钮的性格是安静、可扫读、动作明确；业务按钮使用 Ant Design，不复制本地 Select/Input/Modal 等组件。

- **Shape:** 基础 `8px` 圆角，Ant Design `40px` 控件高度；密集工具栏按钮约 `28–36px`。
- **Primary:** 使用 Studio Blue 配白色文本，承载“选择工作区”“采用此片”“用选片进入剪辑”“制作到待发布”等主要动作。
- **Default / Ghost:** 默认按钮是 surface + 细边框；刷新、主题和设置等顶栏动作使用 text/ghost 语义，让 chrome 保持安静。
- **Hover / Focus:** hover 提升蓝色或表面对比，focus-visible 使用主题焦点轮廓；主动作不依赖位移或夸张阴影表达状态。

### Cards / Containers

- **Library cards:** 项目库的 `.dm-project-card` 以真实封面为主，封面 `16:10`，标题与集数在图下；无封面时显示摄像板占位而不是空白块。
- **Standalone cards:** `.sa-project-card` 是带边框的 surface 卡，`14px` 圆角，hover/focus 时轻微抬升；加载态直接用 Ant Design Skeleton。
- **Work surfaces:** 分镜、剪辑器和任务日志使用 `8px` 圆角、细边框和 surface 背景；内部用分栏线和 raised 面区分局部层级。

### Inputs / Fields

Input、Select、InputNumber、Switch、Modal、Drawer、Tabs、Alert 等均走 Ant Design，并由根级主题统一 token。常规字段约 `40px` 高、`8px` 圆角和 `12px` 水平内边距；搜索框、版本筛选和提示词选择都应保留清晰的标签/placeholder。focus 使用主色边界与 2px 半透明 ring；错误、警告和不可用状态同时给出文字说明。

### Navigation

全局侧栏是固定的项目与功能入口，顶栏用 breadcrumb 显示项目/剧目/集数上下文。active nav、项目行、集数行和当前镜头行使用 primary-soft 背景与 accent text；hover 只改变表面层，不跳动布局。集数栏、文件栏、镜头栏和任务栏均允许局部滚动，不把长路径塞进页面标题。

### Status Chips

Ant Design `Tag` 和带图标的短标签表达版本、集数、可播放/缺失/已清理、已采用、任务处理中和需要处理。缩略图上的“已采用”是主色小胶囊；可清理媒体在播放器位置显示近黑占位、明确原因和来源信息，而不是模拟一个可播放画面。

### Media / Player

分镜播放器是 `16:10`、近黑背景的真实 `<video controls>`；无法播放时保留 Film 图标、可读状态和下一步提示。成片页与 standalone 预览同样让媒体成为视觉中心，播放器外的资料、检查器和按钮继续使用当前主题表面。

### Shot Workspace

分镜页是本产品的签名结构：左侧按镜头顺序筛选并显示版本/take 数量，中间查看播放器和候选 take，右侧记录采用理由、关联提示词和资产来源。每个镜头只保留一条选择；版本、文件可用性、资产 ID、路径和来源记录必须可分别读取。

### Workflow / Task Surface

AI 制作抽屉明确剧目、集号、后期版本、执行终点和本次说明；任务页把 Codex 执行事件放在时间顺序日志中，并把“需要用户处理/暂时受阻/已中断”与真实作品发布回执分开。`waiting_for_input` 显示“请处理下方请求”的 warning Alert、权限范围摘要与任务内授权请求卡；未处理不会自动批准或视为拒绝，独立“停止 AI 执行”仍可用。验证码、登录或外部能力缺失时停在明确阻断状态，不能用“回合完成”替代发布成功。

**The Explicit-Approval Rule.** 授权或回答必须由当前请求的明确控件触发；不预选、不代答、不把网站权限当成作品发布，失效请求只能显示失败并要求重新读取当前状态。

### Approval Requests

授权请求卡沿用既有 `dm-*` 语义：`20px` 内边距、`10px` 圆角、strong border 和 surface 背景；标题用 ShieldCheck 图标配 accent text，正文保持 `1.8` 行高。请求可展开显示权限 JSON，命令/权限详情在 canvas 色面中以 `12px` 等宽文本局部滚动（最大 `180px`）；服务授权 URL 是带 ExternalLink 图标的 accent link。问题与 MCP schema 动态渲染为 Ant Design Select、Radio、InputNumber 或 Input，选项 placeholder 明确写“请选择，不会自动代选”。问题只提交当前 request；MCP 请求提供允许/拒绝，URL 授权动作显示“我已完成服务授权”；请求失效时不扩大操作范围。

### Standalone Editor

standalone 编辑器沿用既有 smart-edit 视觉协议：素材库、近黑预览、片段属性 inspector 和标题/字幕/画面/配音音乐四轨时间线。时间码使用等宽数字；片段用画面蓝、音频绿、标题棕和红色 playhead 区分，拖动、裁切、选择和播放头仍用既有 `se-*` 语义，不在漫剧管理层另造一套时间线皮肤。

## Do's and Don'ts

### Do:

- **Do** 通过 `StudioThemeProvider`、Ant Design token、`data-theme` 和 `--studio-*` 语义变量接入新界面；浅色默认，暗色成对配置。
- **Do** 保持 `dm-*`、`sa-*`、`se-*` 的样式作用域，优先使用 Ant Design 现有控件和 Lucide 图标。
- **Do** 让版本、采用、可播放性、清理原因、资产 ID、任务状态和发布回执各自可见，并用文字/图标补足颜色含义。
- **Do** 给长路径、日志、剧本文本和提示词保留局部滚动与可读的 78ch 阅读宽度；给时间码、文件原文和代码使用等宽排版。
- **Do** 让真实封面和媒体画面成为项目/分镜的内容中心；缺失媒体要说明原因和来源，不伪造可播放状态。
- **Do** 保留焦点轮廓、`prefers-reduced-motion` 下的静态行为，以及浅/暗两种主题下的对比度。
- **Do** 将 `waiting_for_input`、权限范围、当前请求、未预选回答和独立停止入口一起呈现在任务上下文中。

### Don't:

- **Don't** 新增第二套品牌主色、独立主题状态或与 `--studio-*` 冲突的硬编码底色/文本色。
- **Don't** 把已清理、缺失、待修订、审核中或需要用户处理压成同一个颜色，也不要把“已选片”写成“已发布”。
- **Don't** 把扫描、选片或 Codex 回合结束描述成真实生成、上传或抖音发布成功；发布必须以实际回执和创作者中心核验为准。
- **Don't** 因 Chrome 桌面截图通过就宣称原生 Tauri 视觉、性能或发布验收完成；本文件只记录当前实现与已观察夹具。
- **Don't** 在项目库/资料阅读页面引入装饰性渐变、重阴影、全屏纯黑或无语义的空状态，抢走文件和媒体本身的注意力。
- **Don't** 改写 standalone 时间线的 `se-*` 轨道、片段和 playhead 协议来适配漫剧管理页；需要变化时先确认剪辑器视觉契约。
- **Don't** 把未处理的授权请求显示成已批准、已拒绝或发布成功，也不要让一次回答/授权回复其它请求。
