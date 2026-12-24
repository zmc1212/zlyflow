import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent } from "react"
import { useLocation, useNavigate } from "react-router-dom"
import { Alert, Button, Checkbox, Collapse, Dropdown, Empty, Image, Input, Modal, Popover, Select, Space, Spin, Tooltip, message as antMessage } from "antd"
import type { MenuProps } from "antd"
import {
  Activity, ArrowDown, ArrowUp, BookOpen, Check, ChevronDown, CircleStop, Copy, Download, Eye, Gauge, GitBranch, Globe,
  LoaderCircle, MessageSquareText, MoreHorizontal, PanelLeftClose, PanelLeftOpen, Paperclip, Pencil, RefreshCw, RotateCcw,
  Search, Sparkles, ThumbsDown, ThumbsUp, Trash2, Wand2, X, Zap,
} from "lucide-react"
import { ApiRequestError, type User } from "../api"
import { PATHS, workspaceSessionPath } from "../paths"
import { AttachmentCard, AttachmentRail } from "../chat/attachments"
import { composerKeyDown } from "../chat/composer-keydown"
import { formatSessionTime, sortSessionsByUpdated } from "../chat/session-list"
import { groupTasksByCreatedAt } from "../task-groups"
import type { ChatMergeEvent } from "../chat/merge-event"
import { MessageFoot } from "../chat/message-foot"
import { UsageStatsCard } from "../chat/usage-stats"
import { aggregateSessionUsage } from "../chat/usage"
import { subscribeRunStream } from "../chat/run-stream"
import {
  WORKSPACE_API, assistantMarkdown, downloadText, editWorkspaceSession, emptyWorkspaceSelections,
  feedbackWorkspaceMessage, forkWorkspaceSession, isWorkspaceRunning, mergeWorkspaceEvent,
  searchWorkspaceSessions, uploadWorkspaceAttachment, workspaceErrorDetail, workspaceGet, workspaceMutate,
  type WorkspaceAttachment, type WorkspaceCatalog, type WorkspaceDetail, type WorkspaceKnowledgeLibrary,
  type WorkspaceMessage, type WorkspaceMessagePart, type WorkspaceQuestion, type WorkspaceResource,
  type WorkspaceRun, type WorkspaceSearchResult, type WorkspaceSelections, type WorkspaceSession,
} from "./api"
import WorkspaceResourceMarket from "./WorkspaceResourceMarket"
import WorkspaceKnowledgeManager from "./WorkspaceKnowledgeManager"
import WorkspaceTrajectory from "./WorkspaceTrajectory"
import MarkdownContent from "./MarkdownContent"
import "./workspace.css"

const SUGGESTIONS = [
  "写一篇 800 字的产品介绍，语气专业但有温度",
  "把一个模糊的想法整理成可执行的方案",
  "润色这段文案，让它更有说服力",
  "阅读我的资料，提炼关键结论和行动建议",
]

// 与生成页任务栏一致：时间分组内先渲染 5 条，其余按需展开（懒加载）。
const SESSION_GROUP_PREVIEW = 5

function formatFullTime(value: string | null | undefined): string {
  if (!value) return ""
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN", { hour12: false })
}

function sessionIdFromPath(pathname: string): string | null {
  const prefix = `${PATHS.workspace}/`
  if (!pathname.startsWith(prefix)) return null
  const rest = pathname.slice(prefix.length)
  if (!rest || rest.includes("/")) return null
  return decodeURIComponent(rest)
}

function safeFilename(value: string): string {
  const cleaned = value
    .replace(/[\\/:*?"<>|]/g, "_")
    .replace(/\s+/g, " ")
    .replace(/^[\s._]+/, "")
  return cleaned.slice(0, 40).replace(/[\s._]+$/, "") || "创作空间对话"
}

const SELECTIONS_STORAGE_PREFIX = "zly-workspace-selections:"

function rememberedSelectionsKey(userId: string): string {
  return `${SELECTIONS_STORAGE_PREFIX}${userId}`
}

/** 读取该账号上次使用的 Skill / 专家 / 参考资料 / 模型 / 联网选择，用于新建对话的默认值。 */
function loadRememberedSelections(userId: string): WorkspaceSelections | null {
  if (typeof window === "undefined") return null
  try {
    const raw = window.localStorage.getItem(rememberedSelectionsKey(userId))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<WorkspaceSelections> | null
    if (!parsed || typeof parsed !== "object") return null
    return {
      skill_id: typeof parsed.skill_id === "string" ? parsed.skill_id : null,
      expert_id: typeof parsed.expert_id === "string" ? parsed.expert_id : null,
      knowledge_ids: Array.isArray(parsed.knowledge_ids)
        ? parsed.knowledge_ids.filter((id): id is string => typeof id === "string").slice(0, 10)
        : [],
      model_id: typeof parsed.model_id === "string" ? parsed.model_id : "",
      web_search: Boolean(parsed.web_search),
    }
  } catch {
    return null
  }
}

function saveRememberedSelections(userId: string, selections: WorkspaceSelections) {
  if (typeof window === "undefined") return
  try {
    window.localStorage.setItem(rememberedSelectionsKey(userId), JSON.stringify(selections))
  } catch {
    // 浏览器禁用本地存储时静默降级为不记忆
  }
}

function messageMarkdown(message: WorkspaceMessage): string {
  return (message.parts || [])
    .filter((part): part is { type: "markdown"; text: string } => part?.type === "markdown")
    .map((part) => part.text)
    .join("\n\n")
    .trim()
}

type AttachmentPart = Extract<WorkspaceMessagePart, { type: "attachment" }>
type ImagePart = Extract<WorkspaceMessagePart, { type: "image" }>

/** 对话内生成的图片：缩略展示、点击放大预览、可下载原图。 */
function GeneratedImageCard({ part }: { part: ImagePart }) {
  const download = () => {
    const suffix = /\.(png|jpe?g|webp|gif)(\?|$)/i.exec(part.url)?.[1]?.toLowerCase() || "png"
    const name = `${safeFilename(part.prompt || "生成图片")}.${suffix}`
    // 优先走同源任务下载接口，避免跨域云存储地址忽略 download 属性后把页面跳走。
    const href = part.job_id ? `/api/jobs/${encodeURIComponent(part.job_id)}/outputs/0/download` : part.url
    if (!href.startsWith("/") && !href.startsWith(`${window.location.origin}/`)) {
      window.open(href, "_blank", "noopener")
      return
    }
    const link = document.createElement("a")
    link.href = href
    link.download = name
    link.rel = "noopener"
    document.body.appendChild(link)
    link.click()
    link.remove()
  }
  const meta = [part.model_label || part.model, part.aspect_ratio].filter(Boolean).join(" · ")
  return <div className="workspace-generated-image">
    <Image
      className="workspace-generated-image-preview"
      src={part.url}
      alt={part.prompt || "生成图片"}
      preview={{ cover: <span className="workspace-generated-image-cover"><Eye size={15} />放大查看</span> }}
    />
    <div className="workspace-generated-image-meta">
      <div className="workspace-generated-image-text">
        <strong title={part.prompt}>{part.prompt || "生成图片"}</strong>
        {meta ? <small>{meta}</small> : null}
      </div>
      <Button size="small" icon={<Download size={14} />} onClick={download}>下载</Button>
    </div>
  </div>
}

const PASTED_IMAGE_SUFFIXES: Record<string, string> = {
  "image/png": ".png",
  "image/jpeg": ".jpg",
  "image/webp": ".webp",
  "image/gif": ".gif",
  "image/bmp": ".bmp",
}

function clipboardFiles(data: DataTransfer | null): File[] {
  if (!data) return []
  const files = Array.from(data.files ?? [])
  if (files.length) return files
  return Array.from(data.items ?? [])
    .filter((item) => item.kind === "file")
    .map((item) => item.getAsFile())
    .filter((file): file is File => Boolean(file))
}

function normalizePastedFile(file: File): File {
  if (/\.[a-z0-9]+$/i.test(file.name)) return file
  const suffix = PASTED_IMAGE_SUFFIXES[file.type]
  if (!suffix) return file
  return new File([file], `${file.name || "粘贴图片"}${suffix}`, { type: file.type, lastModified: Date.now() })
}

function hasDraggedFiles(event: DragEvent<HTMLElement>): boolean {
  return Array.from(event.dataTransfer?.types ?? []).includes("Files")
}

function toolIcon(status: string) {
  if (status === "failed") return <X size={12} />
  if (status === "running") return <LoaderCircle size={12} className="workspace-spin" />
  return <Check size={12} />
}

function QuestionCard({ question, active, busy, answeredText, onAnswer, onSkip }: {
  question: WorkspaceQuestion
  active: boolean
  busy: boolean
  answeredText?: string
  onAnswer: (question: WorkspaceQuestion, values: string[], custom: string) => void
  onSkip: (question: WorkspaceQuestion) => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [custom, setCustom] = useState("")
  const multiple = question.type === "multiple"
  const toggle = (value: string) => {
    if (!active) return
    setSelected((current) => multiple
      ? current.includes(value) ? current.filter((item) => item !== value) : [...current, value]
      : [value])
  }
  return <div className="workspace-question" data-active={active ? "true" : undefined}>
    <div className="workspace-question-title"><MessageSquareText size={15} /><strong>{question.title}</strong></div>
    {question.options.length > 0 && <div className="workspace-question-options">
      {question.options.map((option) => <button
        key={option.value}
        type="button"
        className="workspace-question-option"
        data-selected={selected.includes(option.value) ? "true" : undefined}
        disabled={!active || busy}
        onClick={() => toggle(option.value)}
      >
        <span className="workspace-question-check">{selected.includes(option.value) ? <Check size={12} /> : null}</span>
        <span><strong>{option.label}{option.recommended ? " · 推荐" : ""}</strong>{option.description && <small>{option.description}</small>}</span>
      </button>)}
    </div>}
    {!active && answeredText && <p className="workspace-question-answered">
      {answeredText.startsWith("跳过") ? "已跳过这个问题" : `已回答：${answeredText}`}
    </p>}
    {active && <div className="workspace-question-custom">
      <Input.TextArea
        value={custom}
        onChange={(event) => setCustom(event.target.value)}
        autoSize={{ minRows: 1, maxRows: 4 }}
        placeholder={question.type === "text" ? "直接写下你的回答" : "也可以补充自定义想法（可选）"}
        disabled={busy}
      />
      <Space size={8}>
        <Button size="small" onClick={() => onSkip(question)} disabled={busy}>跳过</Button>
        <Button
          size="small" type="primary" disabled={busy || (!selected.length && !custom.trim())}
          onClick={() => onAnswer(question, selected, custom.trim())}
        >提交选择</Button>
      </Space>
    </div>}
  </div>
}

function MessageItem({ message, streaming, pendingQuestion, busy, runActive, sessionTitle, index, forking, continuing, feedbackBusy, answersByQuestion, onAnswer, onSkip, onFork, onContinue, onEdit, onFeedback }: {
  message: WorkspaceMessage
  streaming: boolean
  pendingQuestion: WorkspaceQuestion | null
  busy: boolean
  runActive: boolean
  sessionTitle: string
  index: number
  forking: string | null
  continuing: string | null
  feedbackBusy: string | null
  answersByQuestion: Record<string, string>
  onAnswer: (question: WorkspaceQuestion, values: string[], custom: string) => void
  onSkip: (question: WorkspaceQuestion) => void
  onFork: (message: WorkspaceMessage, mode: "branch" | "replay") => void
  onContinue: (message: WorkspaceMessage) => void
  onEdit: (message: WorkspaceMessage, text: string) => Promise<void>
  onFeedback: (message: WorkspaceMessage, value: "up" | "down") => void
}) {
  const [editing, setEditing] = useState(false)
  const [editDraft, setEditDraft] = useState("")
  const [savingEdit, setSavingEdit] = useState(false)
  const text = messageMarkdown(message)
  const assistant = message.role === "assistant"
  if (!assistant) {
    const attachments = (message.parts || []).filter((part): part is AttachmentPart => part?.type === "attachment")
    const startEdit = () => {
      if (busy || runActive) return
      setEditDraft(text)
      setEditing(true)
    }
    const saveEdit = async () => {
      const value = editDraft.trim()
      if (!value || savingEdit) return
      setSavingEdit(true)
      try {
        await onEdit(message, value)
      } catch {
        // 失败原因由页面级错误条展示；保留编辑框，方便用户直接重试。
      } finally {
        setSavingEdit(false)
      }
    }
    return <article className="workspace-message is-user">
      <div className="workspace-user-content">
        {editing ? <div className="workspace-edit-box">
          <Input.TextArea
            value={editDraft}
            onChange={(event) => setEditDraft(event.target.value)}
            autoSize={{ minRows: 2, maxRows: 8 }}
            autoFocus
          />
          {attachments.length ? <p className="workspace-edit-hint">编辑重发不会保留原附件，如需附件请取消后重新发送。</p> : null}
          <Space size={8}>
            <Button size="small" onClick={() => setEditing(false)} disabled={savingEdit}>取消</Button>
            <Button size="small" type="primary" onClick={() => void saveEdit()} loading={savingEdit} disabled={!editDraft.trim()}>发送修改</Button>
          </Space>
        </div> : <>
          <div className="workspace-bubble">{text}</div>
          {attachments.length ? <div className="workspace-attachments">
            <Image.PreviewGroup>
              {attachments.map((part) => <AttachmentCard key={part.attachment.id} attachment={part.attachment} />)}
            </Image.PreviewGroup>
          </div> : null}
          <div className="workspace-user-actions">
            <Tooltip title="编辑并重新发送">
              <Button type="text" size="small" aria-label="编辑并重新发送" icon={<Pencil size={14} />} onClick={startEdit} disabled={busy || runActive} />
            </Tooltip>
          </div>
        </>}
      </div>
    </article>
  }
  const copy = () => {
    if (!text) return
    navigator.clipboard.writeText(text).then(() => antMessage.success("已复制回复")).catch(() => antMessage.error("复制失败"))
  }
  const download = () => {
    if (!text) return
    downloadText(`${safeFilename(sessionTitle)}-${index + 1}.md`, text)
  }
  const usagePart = message.parts.find((part): part is Extract<WorkspaceMessagePart, { type: "usage" }> => part?.type === "usage")
  const usage = usagePart?.usage
  return <article className="workspace-message is-assistant">
    <div className="workspace-message-mark"><Sparkles size={16} /></div>
    <div className="workspace-message-main">
      {message.resource_names?.skill || message.resource_names?.expert ? <div className="workspace-message-tags">
        {message.resource_names.skill && <span><Zap size={12} />{message.resource_names.skill}</span>}
        {message.resource_names.expert && <span><Wand2 size={12} />{message.resource_names.expert}</span>}
      </div> : null}
      {message.parts.map((part, partIndex) => {
        if (!part) return null
        if (part.type === "markdown") {
          if (!part.text.trim()) return null
          return <div className="workspace-markdown" key={partIndex}>
            <MarkdownContent text={part.text} />
            {streaming && partIndex === message.parts.length - 1 ? <span className="workspace-caret" aria-hidden="true" /> : null}
          </div>
        }
        if (part.type === "tool") {
          return <span className="workspace-tool-chip" data-status={part.status} key={partIndex}>
            <span className="workspace-tool-chip-head">{toolIcon(part.status)}{part.label}</span>
            {part.detail ? <small>{part.detail}</small> : null}
          </span>
        }
        if (part.type === "image") {
          return <GeneratedImageCard key={partIndex} part={part} />
        }
        if (part.type === "question") {
          return <QuestionCard
            key={partIndex}
            question={part.question}
            active={pendingQuestion?.id === part.question.id}
            busy={busy}
            answeredText={answersByQuestion[part.question.id]}
            onAnswer={onAnswer}
            onSkip={onSkip}
          />
        }
        if (part.type === "citations") {
          return <Collapse
            key={partIndex} ghost size="small" className="workspace-citations"
            items={[{ key: "sources", label: `参考资料 · ${part.items.length} 处出处`, children: part.items.map((citation) => <blockquote key={citation.id}>
              <strong>{citation.filename} · {citation.section}</strong><p>{citation.text}</p>
            </blockquote>) }]}
          />
        }
        if (part.type === "web_search") {
          return <Collapse
            key={partIndex} ghost size="small" className="workspace-citations"
            items={[{ key: "web", label: `联网来源 · ${part.results.length} 处`, children: part.results.map((item, itemIndex) => <a
              key={`${item.url}-${itemIndex}`} className="workspace-web-result" href={item.url} target="_blank" rel="noreferrer noopener"
            ><strong>{item.title}</strong>{item.site && <small>{item.site}</small>}</a>) }]}
          />
        }
        if (part.type === "usage") return null
        return null
      })}
      {message.error && <Alert type="error" showIcon title={message.error} />}
      <MessageFoot
        className="workspace-message-foot"
        time={new Date(message.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}
        meta={usage && (usage.total_tokens || usage.cost_cny) ? <span className="workspace-usage">
          {usage.total_tokens ? `${usage.total_tokens.toLocaleString()} tokens` : ""}
          {usage.cost_cny ? ` · 约 ¥${usage.cost_cny.toFixed(4)}` : ""}
        </span> : null}
        actionsClassName="workspace-foot-actions"
        actions={<>
          {assistant && ["failed", "cancelled", "interrupted"].includes(message.status) && message.run_id ? <Tooltip title="继续生成：从上一轮中断处继续">
            <Button
              type="text" size="small" aria-label="继续生成"
              icon={<RefreshCw size={14} />}
              loading={continuing === message.id}
              disabled={runActive || Boolean(continuing)}
              onClick={() => onContinue(message)}
            />
          </Tooltip> : null}
          <Tooltip title="有帮助">
            <Button
              type="text" size="small" aria-label="有帮助"
              className={`workspace-feedback${message.feedback === "up" ? " is-active" : ""}`}
              icon={<ThumbsUp size={14} />}
              disabled={feedbackBusy === message.id}
              onClick={() => onFeedback(message, "up")}
            />
          </Tooltip>
          <Tooltip title="没帮助">
            <Button
              type="text" size="small" aria-label="没帮助"
              className={`workspace-feedback${message.feedback === "down" ? " is-active" : ""}`}
              icon={<ThumbsDown size={14} />}
              disabled={feedbackBusy === message.id}
              onClick={() => onFeedback(message, "down")}
            />
          </Tooltip>
          <Tooltip title="从这里分支一个新对话">
            <Button
              type="text" size="small" aria-label="从这里分支"
              icon={<GitBranch size={14} />}
              loading={forking === `${message.id}:branch`}
              disabled={streaming || runActive || Boolean(forking)}
              onClick={() => onFork(message, "branch")}
            />
          </Tooltip>
          <Tooltip title="重放这一轮：分支后重新生成回复">
            <Button
              type="text" size="small" aria-label="重放这一轮"
              icon={<RotateCcw size={14} />}
              loading={forking === `${message.id}:replay`}
              disabled={streaming || runActive || Boolean(forking)}
              onClick={() => onFork(message, "replay")}
            />
          </Tooltip>
          <Tooltip title="复制回复"><Button type="text" size="small" aria-label="复制回复" icon={<Copy size={14} />} onClick={copy} disabled={!text} /></Tooltip>
          <Tooltip title="下载 Markdown"><Button type="text" size="small" aria-label="下载 Markdown" icon={<Download size={14} />} onClick={download} disabled={!text} /></Tooltip>
        </>}
      />
    </div>
  </article>
}

export default function WorkspacePage({ user, csrfToken, onRequestLogin, sidebarCollapsed, onSidebarCollapsedChange }: {
  user: User | null
  csrfToken: string
  onRequestLogin: () => void
  sidebarCollapsed?: boolean
  onSidebarCollapsedChange?: (collapsed: boolean) => void
}) {
  const location = useLocation()
  const navigate = useNavigate()
  const sessionId = sessionIdFromPath(location.pathname)
  const sessionIdRef = useRef<string | null>(sessionId)
  sessionIdRef.current = sessionId
  const [catalog, setCatalog] = useState<WorkspaceCatalog | null>(null)
  const [catalogError, setCatalogError] = useState("")
  const [catalogLoading, setCatalogLoading] = useState(true)
  const catalogRequest = useRef(0)
  const [sessions, setSessions] = useState<WorkspaceSession[]>([])
  const [localSidebarCollapsed, setLocalSidebarCollapsed] = useState(false)
  const collapsed = sidebarCollapsed ?? localSidebarCollapsed
  const setCollapsed = onSidebarCollapsedChange ?? setLocalSidebarCollapsed
  const [expandedSessionGroups, setExpandedSessionGroups] = useState<string[]>([])
  const [detail, setDetail] = useState<WorkspaceDetail | null>(null)
  const [selections, setSelections] = useState<WorkspaceSelections>(() => (
    user ? loadRememberedSelections(user.id) ?? emptyWorkspaceSelections() : emptyWorkspaceSelections()
  ))
  const [draft, setDraft] = useState("")
  const [busy, setBusy] = useState(false)
  const [phase, setPhase] = useState("")
  const [error, setError] = useState("")
  const [market, setMarket] = useState<"skill" | "expert" | null>(null)
  const [knowledgeOpen, setKnowledgeOpen] = useState(false)
  const [renameTarget, setRenameTarget] = useState<WorkspaceSession | null>(null)
  const [renameValue, setRenameValue] = useState("")
  const [mobileHistory, setMobileHistory] = useState(false)
  const [trajectoryOpen, setTrajectoryOpen] = useState(false)
  const [forking, setForking] = useState<string | null>(null)
  const [continuing, setContinuing] = useState<string | null>(null)
  const [feedbackBusy, setFeedbackBusy] = useState<string | null>(null)
  const [pendingAttachments, setPendingAttachments] = useState<WorkspaceAttachment[]>([])
  const [uploading, setUploading] = useState(false)
  const [dragActive, setDragActive] = useState(false)
  const [searchQuery, setSearchQuery] = useState("")
  const [searchResults, setSearchResults] = useState<WorkspaceSearchResult[]>([])
  const [searching, setSearching] = useState(false)
  const [showJump, setShowJump] = useState(false)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const dragDepth = useRef(0)
  const canAttachRef = useRef(false)
  const uploadAttachmentsRef = useRef<(files: FileList | File[] | null) => Promise<void>>(async () => {})
  const feedRef = useRef<HTMLDivElement | null>(null)
  const followRef = useRef(true)
  const detailRef = useRef<WorkspaceDetail | null>(null)
  const detailGeneration = useRef(0)
  const selectionsRef = useRef<WorkspaceSelections>(selections)
  const selectionQueue = useRef<Promise<void>>(Promise.resolve())
  detailRef.current = detail
  selectionsRef.current = selections

  const activeSession = detail?.session && (!sessionId || detail.session.id === sessionId) ? detail.session : null
  const run = detail?.run && isWorkspaceRunning(detail.run) ? detail.run : null
  const resources = catalog?.resources ?? []
  const knowledge = catalog?.knowledge ?? []
  const skill = useMemo(() => resources.find((resource) => resource.resource_type === "skill" && resource.version_id === selections.skill_id), [resources, selections.skill_id])
  const expert = useMemo(() => resources.find((resource) => resource.resource_type === "expert" && resource.version_id === selections.expert_id), [resources, selections.expert_id])
  const selectedModels = catalog?.models ?? []
  const modelCaps = selectedModels.find((model) => model.id === selections.model_id)?.capabilities
  const webSearchSupported = Boolean(modelCaps?.web_search)
  const chatAvailable = Boolean(catalog?.enabled && catalog?.available && selectedModels.length)
  const canAttach = Boolean(
    user && chatAvailable && !run && !uploading
    && market === null && !knowledgeOpen && !trajectoryOpen && !renameTarget,
  )
  canAttachRef.current = canAttach
  const messages = detail?.messages ?? []
  const sessionGroups = useMemo(() => groupTasksByCreatedAt(
    sortSessionsByUpdated(sessions).map((session) => ({ ...session, created_at: session.updated_at || session.created_at })),
    Date.now(),
  ), [sessions])
  const sessionUsage = useMemo(() => aggregateSessionUsage(messages), [messages])
  const title = activeSession?.title || "新对话"
  const pendingQuestion = activeSession?.pending_question ?? null
  const answersByQuestion = useMemo(() => {
    const answers: Record<string, string> = {}
    for (const message of messages) {
      if (message.role !== "user" || !message.answer_to) continue
      const text = messageMarkdown(message)
      if (text) answers[message.answer_to] = text
    }
    return answers
  }, [messages])

  const loadCatalog = useCallback(async (options?: { silent?: boolean }) => {
    if (!user) return
    const requestId = ++catalogRequest.current
    if (!options?.silent) setCatalogLoading(true)
    try {
      let next: WorkspaceCatalog | null = null
      let lastError: unknown = null
      // 弱网或后端重启时首次请求可能长时间无响应：超时后自动重试一次，避免模型下拉一直停在空态。
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          next = await workspaceGet<WorkspaceCatalog>("/catalog", { signal: AbortSignal.timeout(10000) })
          break
        } catch (caught) {
          lastError = caught
          // 登录失效交给全局未授权处理接管，不再重试。
          if (caught instanceof ApiRequestError && caught.status === 401) break
        }
      }
      if (!next) {
        if (lastError instanceof DOMException && lastError.name === "TimeoutError") throw new Error("读取创作资源超时，请点击重试")
        throw lastError ?? new Error("读取创作资源失败")
      }
      if (requestId !== catalogRequest.current) return
      setCatalog(next)
      setCatalogError("")
    } catch (caught) {
      if (requestId !== catalogRequest.current) return
      if (!options?.silent) setCatalogError(workspaceErrorDetail(caught, "读取创作资源失败"))
    } finally {
      if (requestId === catalogRequest.current) setCatalogLoading(false)
    }
    try {
      const sessions = await workspaceGet<WorkspaceSession[]>("/sessions")
      if (requestId === catalogRequest.current) setSessions(sessions)
    } catch {
      // 历史会话失败不影响当前创作选择。
    }
  }, [user])

  const loadDetail = useCallback(async (id: string) => {
    const generation = ++detailGeneration.current
    const next = await workspaceGet<WorkspaceDetail>(`/sessions/${encodeURIComponent(id)}`)
    // 新建会话后立刻发消息时，路由切换触发的读取可能与发送后的读取并发；只认最后一次。
    if (generation !== detailGeneration.current || sessionIdRef.current !== id) return null
    detailRef.current = next
    selectionsRef.current = next.session.selections
    setDetail(next)
    setSelections(next.session.selections)
    return next
  }, [])

  useEffect(() => {
    if (!user) return
    void loadCatalog()
  }, [user, loadCatalog])

  // 从管理设置或其它标签页切回时静默刷新：管理员刚保存的「助手可选模型」无需手动刷新即可出现。
  useEffect(() => {
    if (!user) return
    let lastRefresh = 0
    const refresh = () => {
      if (document.visibilityState === "hidden") return
      const stamp = Date.now()
      if (stamp - lastRefresh < 15000) return
      lastRefresh = stamp
      void loadCatalog({ silent: true })
    }
    document.addEventListener("visibilitychange", refresh)
    window.addEventListener("focus", refresh)
    return () => {
      document.removeEventListener("visibilitychange", refresh)
      window.removeEventListener("focus", refresh)
    }
  }, [user, loadCatalog])

  useEffect(() => {
    const term = searchQuery.trim()
    if (!term) {
      setSearchResults([])
      setSearching(false)
      return
    }
    let alive = true
    setSearching(true)
    const timer = window.setTimeout(() => {
      searchWorkspaceSessions(term)
        .then((results) => { if (alive) setSearchResults(results) })
        .catch(() => { if (alive) setSearchResults([]) })
        .finally(() => { if (alive) setSearching(false) })
    }, 300)
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [searchQuery])

  useEffect(() => {
    if (!user) return
    if (!sessionId) {
      detailGeneration.current += 1
      setDetail(null)
      // 新建对话页恢复该账号记住的创作选项；浏览旧会话不会覆盖这份默认值。
      const remembered = loadRememberedSelections(user.id) ?? emptyWorkspaceSelections()
      selectionsRef.current = remembered
      setSelections(remembered)
      return
    }
    let alive = true
    setError("")
    void loadDetail(sessionId).catch((caught) => { if (alive) setError(workspaceErrorDetail(caught, "读取对话失败")) })
    return () => { alive = false }
  }, [user, sessionId, loadDetail])

  useEffect(() => {
    if (!selectedModels.length) return
    // 模型清单变化（停用/切换供应商）时自动回落到默认模型，避免下拉显示旧 ID 或发送时报「所选模型已停用」。
    if (selections.model_id && selectedModels.some((model) => model.id === selections.model_id)) return
    const fallback = selectedModels[0].id
    const next = { ...selections, model_id: fallback }
    selectionsRef.current = next
    setSelections(next)
    if (user) saveRememberedSelections(user.id, next)
  }, [selectedModels, selections, user])

  // 记住的 Skill / 专家 / 参考资料若已被删除或停用，自动从选择中剔除，避免新建对话带着失效 ID 发送。
  useEffect(() => {
    if (!catalog) return
    const skillId = selections.skill_id && resources.some((resource) => resource.resource_type === "skill" && resource.version_id === selections.skill_id)
      ? selections.skill_id : null
    const expertId = selections.expert_id && resources.some((resource) => resource.resource_type === "expert" && resource.version_id === selections.expert_id)
      ? selections.expert_id : null
    const knowledgeIds = selections.knowledge_ids.filter((id) => knowledge.some((library) => library.id === id))
    if (skillId === selections.skill_id && expertId === selections.expert_id && knowledgeIds.length === selections.knowledge_ids.length) return
    const next = { ...selections, skill_id: skillId, expert_id: expertId, knowledge_ids: knowledgeIds }
    selectionsRef.current = next
    setSelections(next)
    if (user) saveRememberedSelections(user.id, next)
  }, [catalog, resources, knowledge, selections, user])

  useEffect(() => {
    if (!run) return
    const runId = run.id
    const messageId = run.message_id
    return subscribeRunStream<ChatMergeEvent<WorkspaceMessagePart>>({
      url: `${WORKSPACE_API}/runs/${runId}/events`,
      onEvent: (data) => setDetail((current) => current && current.run?.id === runId ? mergeWorkspaceEvent(current, data, messageId) : current),
      onStatus: setPhase,
      onFinish: () => {
        setPhase("")
        const current = sessionIdRef.current
        if (current) {
          void loadDetail(current).catch((caught) => setError(workspaceErrorDetail(caught, "回复已完成，读取结果失败，请刷新")))
        }
        void workspaceGet<WorkspaceSession[]>("/sessions").then(setSessions).catch(() => {})
      },
      onRecovering: () => setPhase("连接暂时中断，正在恢复回复…"),
      onFallback: () => {
        const current = sessionIdRef.current
        if (!current) return
        void loadDetail(current).then((next) => {
          // 断流兜底轮询到运行结束后，同步撤掉「正在恢复回复」提示，避免输入已恢复但提示常驻。
          if (next && !isWorkspaceRunning(next.run)) setPhase("")
        }).catch(() => {})
      },
    })
  }, [run?.id, loadDetail])

  useEffect(() => {
    const feed = feedRef.current
    if (!feed || !followRef.current) return
    feed.scrollTop = feed.scrollHeight
    setShowJump(false)
  }, [detail?.messages, phase, detail?.run?.status])

  function patchDetailSession(next: WorkspaceSession) {
    const current = detailRef.current
    if (!current || current.session.id !== next.id) return
    detailRef.current = { ...current, session: next }
    setDetail(detailRef.current)
  }

  function changeSelections(next: WorkspaceSelections) {
    setSelections(next)
    selectionsRef.current = next
    if (user) saveRememberedSelections(user.id, next)
    const session = activeSession
    if (!session || run) return
    selectionQueue.current = selectionQueue.current.then(async () => {
      const current = detailRef.current
      if (!current || current.session.id !== session.id || isWorkspaceRunning(current.run)) return
      if (JSON.stringify(current.session.selections) === JSON.stringify(selectionsRef.current)) return
      try {
        const updated = await workspaceMutate<WorkspaceSession>(csrfToken, `/sessions/${current.session.id}`, {
          selections: selectionsRef.current, version: current.session.version,
        }, "PATCH")
        patchDetailSession(updated)
      } catch (caught) {
        setError(workspaceErrorDetail(caught, "保存创作选择失败"))
      }
    })
  }

  function chooseResource(resource: WorkspaceResource) {
    void changeSelections(resource.resource_type === "skill"
      ? { ...selections, skill_id: resource.version_id }
      : { ...selections, expert_id: resource.version_id })
  }

  function toggleKnowledge(kid: string) {
    const ids = selections.knowledge_ids.includes(kid)
      ? selections.knowledge_ids.filter((id) => id !== kid)
      : [...selections.knowledge_ids, kid].slice(0, 10)
    void changeSelections({ ...selections, knowledge_ids: ids })
  }

  async function send(options?: { text?: string; question?: WorkspaceQuestion; answerValues?: string[]; skip?: boolean; attachments?: WorkspaceAttachment[] }) {
    if (!user) { onRequestLogin(); return }
    const text = (options?.question || options?.skip ? options?.text ?? "" : options?.text ?? draft).trim()
    const attachments = options?.attachments ?? pendingAttachments
    if (!options?.question && !options?.skip && !text && !attachments.length) return
    if (busy || run || uploading) return
    setBusy(true)
    setError("")
    try {
      await selectionQueue.current
      const latest = detailRef.current
      let session = latest?.session && (!sessionId || latest.session.id === sessionId) ? latest.session : activeSession
      let nextSelections = selectionsRef.current
      if (!nextSelections.model_id && selectedModels[0]) {
        nextSelections = { ...nextSelections, model_id: selectedModels[0].id }
        selectionsRef.current = nextSelections
        setSelections(nextSelections)
      }
      if (user) saveRememberedSelections(user.id, nextSelections)
      if (!session) {
        session = await workspaceMutate<WorkspaceSession>(csrfToken, "/sessions", { selections: nextSelections })
        // 先同步路由 ref，避免紧接着的 loadDetail 因路由尚未重渲染而丢弃结果。
        sessionIdRef.current = session.id
        navigate(workspaceSessionPath(session.id), { replace: true })
        detailRef.current = { session, messages: [], run: null }
        setDetail(detailRef.current)
      } else if (JSON.stringify(session.selections) !== JSON.stringify(nextSelections)) {
        session = await workspaceMutate<WorkspaceSession>(csrfToken, `/sessions/${session.id}`, {
          selections: nextSelections, version: session.version,
        }, "PATCH")
        patchDetailSession(session)
      }
      await workspaceMutate<WorkspaceRun>(csrfToken, `/sessions/${session.id}/messages`, {
        text: options?.skip ? "" : text,
        client_message_id: crypto.randomUUID(),
        question_id: options?.question?.id ?? null,
        answer_values: options?.answerValues ?? [],
        skip: Boolean(options?.skip),
        attachment_ids: attachments.map((attachment) => attachment.id),
      })
      setDraft("")
      setPendingAttachments([])
      followRef.current = true
      const next = await loadDetail(session.id)
      if (next) setSelections(next.session.selections)
      void workspaceGet<WorkspaceSession[]>("/sessions").then(setSessions).catch(() => {})
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "发送失败"))
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    if (!run) return
    try {
      await workspaceMutate(csrfToken, `/runs/${run.id}/cancel`)
      setPhase("正在停止…")
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "停止失败"))
    }
  }

  function startNew() {
    if (run) return
    detailGeneration.current += 1
    setDetail(null)
    setDraft("")
    setPendingAttachments([])
    setError("")
    setMobileHistory(false)
    // 新建对话恢复上次记住的创作选项，而不是沿用刚浏览的旧会话设置。
    const remembered = user ? loadRememberedSelections(user.id) ?? emptyWorkspaceSelections() : emptyWorkspaceSelections()
    selectionsRef.current = remembered
    setSelections(remembered)
    navigate(PATHS.workspace)
  }

  function openSession(id: string) {
    if (run || id === sessionId) { setMobileHistory(false); return }
    setPendingAttachments([])
    setMobileHistory(false)
    navigate(workspaceSessionPath(id))
  }

  async function removeSession(session: WorkspaceSession) {
    try {
      await workspaceMutate(csrfToken, `/sessions/${session.id}`, undefined, "DELETE")
      setSessions((current) => current.filter((item) => item.id !== session.id))
      if (session.id === sessionId) startNew()
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "删除失败"))
    }
  }

  async function saveRename() {
    if (!renameTarget) return
    const value = renameValue.trim()
    if (!value) return
    try {
      const updated = await workspaceMutate<WorkspaceSession>(csrfToken, `/sessions/${renameTarget.id}`, {
        title: value, version: renameTarget.version,
      }, "PATCH")
      setSessions((current) => current.map((item) => item.id === updated.id ? updated : item))
      patchDetailSession(updated)
      setRenameTarget(null)
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "重命名失败"))
    }
  }

  function exportConversation() {
    const content = assistantMarkdown(messages)
    if (!content) return
    downloadText(`${safeFilename(title)}.md`, content)
  }

  async function forkFrom(message: WorkspaceMessage, mode: "branch" | "replay") {
    if (!activeSession || run || forking) return
    setForking(`${message.id}:${mode}`)
    setError("")
    try {
      const result = await forkWorkspaceSession(csrfToken, activeSession.id, { message_id: message.id, mode })
      void workspaceGet<WorkspaceSession[]>("/sessions").then(setSessions).catch(() => {})
      detailGeneration.current += 1
      sessionIdRef.current = result.session.id
      detailRef.current = { session: result.session, messages: [], run: result.run }
      selectionsRef.current = result.session.selections
      setDetail(detailRef.current)
      setSelections(result.session.selections)
      setTrajectoryOpen(false)
      navigate(workspaceSessionPath(result.session.id))
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "分支失败"))
    } finally {
      setForking(null)
    }
  }

  async function continueFrom(message: WorkspaceMessage) {
    if (!activeSession || run || continuing) return
    setContinuing(message.id)
    setError("")
    try {
      await workspaceMutate(csrfToken, `/runs/${message.run_id}/retry`, { client_message_id: crypto.randomUUID() })
      const next = await loadDetail(activeSession.id)
      if (next) setSelections(next.session.selections)
      void workspaceGet<WorkspaceSession[]>("/sessions").then(setSessions).catch(() => {})
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "继续生成失败"))
    } finally {
      setContinuing(null)
    }
  }

  async function editFrom(message: WorkspaceMessage, text: string) {
    if (!activeSession || run) return
    setError("")
    try {
      const result = await editWorkspaceSession(csrfToken, activeSession.id, message.id, text)
      void workspaceGet<WorkspaceSession[]>("/sessions").then(setSessions).catch(() => {})
      detailGeneration.current += 1
      sessionIdRef.current = result.session.id
      detailRef.current = { session: result.session, messages: [], run: result.run }
      selectionsRef.current = result.session.selections
      setDetail(detailRef.current)
      setSelections(result.session.selections)
      setTrajectoryOpen(false)
      navigate(workspaceSessionPath(result.session.id))
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "编辑重发失败"))
      throw caught
    }
  }

  function patchMessageFeedback(mid: string, value: "up" | "down" | null) {
    const current = detailRef.current
    if (!current) return
    detailRef.current = {
      ...current,
      messages: current.messages.map((message) => message.id === mid ? { ...message, feedback: value } : message),
    }
    setDetail(detailRef.current)
  }

  async function rateMessage(message: WorkspaceMessage, value: "up" | "down") {
    if (!activeSession || feedbackBusy) return
    const next = message.feedback === value ? "" : value
    const previous = message.feedback ?? null
    patchMessageFeedback(message.id, next || null)
    setFeedbackBusy(message.id)
    try {
      const updated = await feedbackWorkspaceMessage(csrfToken, activeSession.id, message.id, next)
      patchMessageFeedback(message.id, updated.feedback ?? null)
    } catch (caught) {
      patchMessageFeedback(message.id, previous)
      setError(workspaceErrorDetail(caught, "保存评价失败"))
    } finally {
      setFeedbackBusy(null)
    }
  }

  async function uploadAttachments(input: FileList | File[] | null) {
    const files = input ? Array.from(input) : []
    if (!files.length) return
    if (!user) { if (fileInputRef.current) fileInputRef.current.value = ""; onRequestLogin(); return }
    if (pendingAttachments.length + files.length > 5) {
      // 清空 input，否则用户移除附件后再次选择同一批文件不会触发 change，表现为「点了没反应」。
      if (fileInputRef.current) fileInputRef.current.value = ""
      setError("每条消息最多 5 个附件")
      return
    }
    setUploading(true)
    setError("")
    try {
      // 逐个上传并立即挂到待发送条：多个文件时若后一个失败，前面已成功的附件不会丢。
      for (const file of files) {
        const uploaded = await uploadWorkspaceAttachment(csrfToken, file)
        setPendingAttachments((current) => [...current, uploaded].slice(0, 5))
      }
    } catch (caught) {
      setError(workspaceErrorDetail(caught, "上传附件失败"))
    } finally {
      setUploading(false)
      if (fileInputRef.current) fileInputRef.current.value = ""
    }
  }

  function handlePaste(event: ClipboardEvent<HTMLDivElement>) {
    const files = clipboardFiles(event.clipboardData).map(normalizePastedFile)
    if (!files.length) return
    event.preventDefault()
    if (!canAttach) return
    void uploadAttachments(files)
  }

  function handleDragEnter(event: DragEvent<HTMLElement>) {
    if (!hasDraggedFiles(event) || !canAttach) return
    event.preventDefault()
    dragDepth.current += 1
    setDragActive(true)
  }

  function handleDragOver(event: DragEvent<HTMLElement>) {
    if (!hasDraggedFiles(event) || !canAttach) return
    event.preventDefault()
    event.dataTransfer.dropEffect = "copy"
  }

  function handleDragLeave(event: DragEvent<HTMLElement>) {
    if (!hasDraggedFiles(event)) return
    dragDepth.current = Math.max(0, dragDepth.current - 1)
    if (dragDepth.current === 0) setDragActive(false)
  }

  function handleDrop(event: DragEvent<HTMLElement>) {
    if (!hasDraggedFiles(event)) return
    event.preventDefault()
    dragDepth.current = 0
    setDragActive(false)
    if (!canAttach) return
    void uploadAttachments(event.dataTransfer.files)
  }

  uploadAttachmentsRef.current = uploadAttachments

  useEffect(() => {
    function handleDocumentPaste(event: globalThis.ClipboardEvent) {
      if (event.defaultPrevented || !canAttachRef.current) return
      const target = event.target as HTMLElement | null
      if (target?.closest("input, textarea, select, [contenteditable='true'], .ant-modal-root, .ant-popover, .ant-dropdown, .ant-select-dropdown")) return
      const files = clipboardFiles(event.clipboardData).map(normalizePastedFile)
      if (!files.length) return
      event.preventDefault()
      void uploadAttachmentsRef.current(files)
    }
    document.addEventListener("paste", handleDocumentPaste)
    return () => document.removeEventListener("paste", handleDocumentPaste)
  }, [])

  function removeAttachment(id: string) {
    setPendingAttachments((current) => current.filter((attachment) => attachment.id !== id))
  }

  function sessionMenu(session: WorkspaceSession): MenuProps {
    return {
      items: [
        { key: "rename", label: "重命名", icon: <Pencil size={14} /> },
        { type: "divider" as const },
        { key: "delete", label: "删除对话", danger: true, icon: <Trash2 size={14} /> },
      ],
      onClick: ({ key, domEvent }) => {
        domEvent.stopPropagation()
        if (key === "rename") { setRenameTarget(session); setRenameValue(session.title) }
        if (key === "delete") {
          Modal.confirm({
            title: "删除这个对话？",
            content: "删除后不会影响已经导出的内容。",
            okText: "删除",
            okButtonProps: { danger: true },
            cancelText: "取消",
            onOk: () => removeSession(session),
          })
        }
      },
    }
  }

  function renderSessionRow(session: WorkspaceSession) {
    const updatedFull = formatFullTime(session.updated_at)
    const snapshot = session.resource_snapshot || {}
    const meta = [
      session.message_sequence ? `${session.message_sequence} 条消息` : "",
      snapshot.skill?.name ? `Skill · ${snapshot.skill.name}` : "",
      snapshot.expert?.name ? `专家 · ${snapshot.expert.name}` : "",
    ].filter(Boolean)
    return <Tooltip
      key={session.id}
      placement="right"
      mouseEnterDelay={0.35}
      title={<div className="workspace-session-tooltip">
        <strong>{session.title || "新对话"}</strong>
        {updatedFull ? <span>最近更新 {updatedFull}</span> : null}
        {meta.map((item) => <span key={item}>{item}</span>)}
      </div>}
    >
      <div
        className="workspace-session-row"
        data-active={session.id === sessionId ? "true" : undefined}
        role="button"
        tabIndex={0}
        onClick={() => openSession(session.id)}
        onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") openSession(session.id) }}
      >
        <MessageSquareText size={15} />
        <span className="workspace-session-text"><strong>{session.title}</strong><small>{formatSessionTime(session.updated_at)}</small></span>
        <Dropdown menu={sessionMenu(session)} trigger={["click"]} placement="bottomRight">
          <Button
            type="text" size="small" className="workspace-session-more" aria-label={`${session.title} 更多操作`}
            icon={<MoreHorizontal size={14} />} onClick={(event) => event.stopPropagation()}
          />
        </Dropdown>
      </div>
    </Tooltip>
  }

  if (!user) {
    return <section className="workspace-shell workspace-guest">
      <div className="workspace-guest-card">
        <div className="workspace-guest-mark"><Sparkles size={26} /></div>
        <h1>创作空间</h1>
        <p>登录后即可使用专家、Skill 与知识库，自由创作任意内容。</p>
        <Button type="primary" size="large" onClick={onRequestLogin}>登录开始创作</Button>
      </div>
    </section>
  }

  return <section className={`workspace-shell${collapsed ? " is-sidebar-collapsed" : ""}`}>
    <aside className={`workspace-sidebar${mobileHistory ? " is-open" : ""}`}>
      <div className="workspace-sidebar-head">
        <div className="workspace-brand">
          <span className="workspace-brand-mark"><Sparkles size={17} /></span>
          <div><strong>创作空间</strong><small>自由创作 · 专家 · Skill</small></div>
        </div>
        <Tooltip title="收起对话栏">
          <Button
            type="text" className="workspace-sidebar-collapse" aria-label="收起对话栏" aria-expanded={!collapsed}
            icon={<PanelLeftClose size={16} />} onClick={() => setCollapsed(true)}
          />
        </Tooltip>
      </div>
      <div className="workspace-sidebar-new">
        <Button className="workspace-new-chat" block icon={<Pencil size={15} />} onClick={startNew} disabled={Boolean(run)}>新建对话</Button>
      </div>
      <button type="button" className="workspace-tools-entry" onClick={() => setMarket("skill")}>
        <span><Wand2 size={15} />创作工具与 Skill</span>
        <small>{resources.length}</small>
      </button>
      <Input
        className="workspace-search"
        allowClear
        prefix={<Search size={13} />}
        placeholder="搜索对话"
        value={searchQuery}
        onChange={(event) => { setSearchQuery(event.target.value); setExpandedSessionGroups([]) }}
      />
      <div className="workspace-sidebar-scroll">
        {searchQuery.trim() ? <>
          <div className="workspace-sidebar-label"><span>搜索结果</span><span>{searching ? "…" : searchResults.length}</span></div>
          {searchResults.map((result) => <button
            type="button" className="workspace-session-row workspace-search-result" key={result.session_id}
            onClick={() => { setSearchQuery(""); openSession(result.session_id) }}
          >
            <Search size={14} />
            <span className="workspace-session-text"><strong>{result.title}</strong><small>{result.snippet}</small></span>
          </button>)}
          {!searching && !searchResults.length && <p className="workspace-sidebar-empty">没有匹配的对话</p>}
        </> : <>
          <div className="workspace-sidebar-label"><span>历史对话</span><span>{sessions.length}</span></div>
          {sessionGroups.map((group) => {
            const expanded = expandedSessionGroups.includes(group.key)
            const visibleSessions = expanded ? group.tasks : group.tasks.slice(0, SESSION_GROUP_PREVIEW)
            const hiddenCount = group.tasks.length - SESSION_GROUP_PREVIEW
            return <div className="workspace-session-group" key={group.key}>
              <div className="workspace-sidebar-label workspace-session-group-label"><span>{group.label}</span><span>{group.tasks.length}</span></div>
              {visibleSessions.map(renderSessionRow)}
              {hiddenCount > 0 ? <button
                type="button" aria-expanded={expanded} className="workspace-session-toggle"
                onClick={() => setExpandedSessionGroups((current) => expanded ? current.filter((key) => key !== group.key) : [...current, group.key])}
              ><ChevronDown size={13} />{expanded ? "收起" : `显示其余 ${hiddenCount} 项`}</button> : null}
            </div>
          })}
          {!sessions.length && <p className="workspace-sidebar-empty">还没有历史对话<br />从右侧开始第一次创作</p>}
        </>}
      </div>
      <div className="workspace-sidebar-foot">
        <Button type="text" block icon={<BookOpen size={15} />} onClick={() => setKnowledgeOpen(true)}>知识库<span className="workspace-foot-count">{knowledge.length}</span></Button>
      </div>
    </aside>

    {mobileHistory && <button type="button" className="workspace-sidebar-mask" aria-label="关闭历史对话" onClick={() => setMobileHistory(false)} />}

    <section
      className={`workspace-main${dragActive ? " is-dragging" : ""}`}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      <header className="workspace-topbar">
        <div className="workspace-topbar-left">
          {collapsed ? <Tooltip title="展开对话栏" placement="bottom">
            <Button type="text" className="workspace-sidebar-reopen" aria-label="展开对话栏" icon={<PanelLeftOpen size={17} />} onClick={() => setCollapsed(false)} />
          </Tooltip> : null}
          <Button type="text" className="workspace-history-toggle" aria-label="历史对话" icon={<MessageSquareText size={17} />} onClick={() => setMobileHistory((value) => !value)} />
          <div className="workspace-title">
            <strong>{title}</strong>
            <span>
              {skill && <em><Zap size={11} />{skill.name}</em>}
              {expert && <em><Wand2 size={11} />{expert.name}</em>}
              {!skill && !expert && <small>自由创作</small>}
            </span>
          </div>
        </div>
        <Space size={6}>
          {sessionUsage ? <Popover trigger="click" placement="bottomRight" content={<UsageStatsCard usage={sessionUsage} />}>
            <Tooltip title="会话用量：tokens、缓存命中、积分与费用"><Button type="text" size="small" icon={<Gauge size={15} />} aria-label="会话用量" /></Tooltip>
          </Popover> : null}
          <Tooltip title="查看模型每轮看到的上下文、工具调用与压缩检查点">
            <Button type="text" size="small" icon={<Activity size={15} />} onClick={() => setTrajectoryOpen(true)} disabled={!activeSession}>轨迹</Button>
          </Tooltip>
          <Tooltip title="导出整段对话为 Markdown"><Button type="text" size="small" icon={<Download size={15} />} onClick={exportConversation} disabled={!messages.length}>导出对话</Button></Tooltip>
          <Button type="text" size="small" className="workspace-top-tools" icon={<Wand2 size={15} />} onClick={() => setMarket("skill")}>创作工具</Button>
        </Space>
      </header>

      {catalogError && <Alert
        className="workspace-banner" type="error" showIcon title={catalogError}
        action={<Button size="small" onClick={() => void loadCatalog()}>重试</Button>}
      />}
      {!chatAvailable && catalog && <Alert
        className="workspace-banner" type="warning" showIcon
        title={catalog.enabled === false ? "创作空间对话入口已关闭" : catalog.unavailable_reason || "尚未配置可用的对话模型"}
        description="资源与知识库仍可管理；配置对话模型后即可开始创作。"
      />}
      {!catalog && !catalogError && <div className="workspace-loading"><Spin size="small" /> 正在读取创作资源…</div>}

      <div
        className="workspace-feed"
        ref={feedRef}
        onScroll={(event) => {
          const target = event.currentTarget
          const atBottom = target.scrollHeight - target.scrollTop - target.clientHeight < 80
          followRef.current = atBottom
          setShowJump(!atBottom && messages.length > 0)
        }}
      >
        {!messages.length && !run ? <div className="workspace-welcome">
          <div className="workspace-welcome-mark"><Sparkles size={24} /></div>
          <h1>今天想创作什么？</h1>
          <p>可以自由对话、写作、分析、翻译，也可以选择专家与 Skill，让助手按你的方法完成一份成稿。</p>
          <div className="workspace-suggestions">
            {SUGGESTIONS.map((suggestion) => <button key={suggestion} type="button" onClick={() => { setDraft(suggestion) }}>{suggestion}</button>)}
          </div>
        </div> : messages.map((message, index) => <MessageItem
          key={message.id}
          message={message}
          index={index}
          sessionTitle={title}
          streaming={Boolean(run && message.run_id === run.id && message.status === "streaming")}
          pendingQuestion={pendingQuestion}
          busy={busy}
          runActive={Boolean(run)}
          forking={forking}
          continuing={continuing}
          feedbackBusy={feedbackBusy}
          answersByQuestion={answersByQuestion}
          onAnswer={(question, values, custom) => void send({ question, answerValues: values, text: custom })}
          onSkip={(question) => void send({ question, skip: true })}
          onFork={(target, mode) => void forkFrom(target, mode)}
          onContinue={(target) => void continueFrom(target)}
          onEdit={editFrom}
          onFeedback={(target, value) => void rateMessage(target, value)}
        />)}
        {phase && <div className="workspace-phase"><LoaderCircle size={14} className="workspace-spin" />{phase}</div>}
      </div>

      {showJump ? <button
        type="button" className="workspace-jump-bottom"
        onClick={() => {
          followRef.current = true
          setShowJump(false)
          feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight, behavior: "smooth" })
        }}
      ><ArrowDown size={14} />回到最新</button> : null}

      {error && <Alert className="workspace-error" type="error" showIcon closable title={error} onClose={() => setError("")} />}

      <div className="workspace-composer-shell">
        <div className="workspace-composer" onPaste={handlePaste}>
          <input
            ref={fileInputRef} type="file" hidden multiple
            accept=".txt,.md,.markdown,.json,.csv,.docx,.pdf,image/*"
            onChange={(event) => void uploadAttachments(event.target.files)}
          />
          <AttachmentRail items={pendingAttachments} onRemove={removeAttachment} />
          <Input.TextArea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={composerKeyDown(() => void send())}
            autoSize={{ minRows: 1, maxRows: 8 }}
            placeholder="说说你的想法，也可以添加附件或粘贴已有内容…"
            disabled={!chatAvailable || busy || Boolean(run)}
            className="workspace-composer-input"
          />
          <div className="workspace-composer-toolbar">
            <Tooltip title="添加附件：文本、Markdown、DOCX、PDF 或图片，单个最大 20MB">
              <Button
                type="text" size="small" className={`workspace-tool${pendingAttachments.length ? " is-on" : ""}`}
                icon={uploading ? <LoaderCircle size={15} className="workspace-spin" /> : <Paperclip size={15} />}
                onClick={() => fileInputRef.current?.click()}
                disabled={uploading || Boolean(run)}
              >附件{pendingAttachments.length ? ` · ${pendingAttachments.length}` : ""}</Button>
            </Tooltip>
            <Tooltip title={skill ? `Skill：${skill.name}` : "选择 Skill 方法"}>
              <Button
                type="text" size="small" className={`workspace-tool${skill ? " is-on" : ""}`}
                icon={<Zap size={15} />} onClick={() => setMarket("skill")} disabled={Boolean(run)}
              >{skill ? skill.name : "Skill"}</Button>
            </Tooltip>
            <Tooltip title={expert ? `专家：${expert.name}` : "选择专家视角"}>
              <Button
                type="text" size="small" className={`workspace-tool${expert ? " is-on" : ""}`}
                icon={<Wand2 size={15} />} onClick={() => setMarket("expert")} disabled={Boolean(run)}
              >{expert ? expert.name : "专家"}</Button>
            </Tooltip>
            <Popover
              trigger="click" placement="topLeft" destroyOnHidden
              content={<div className="workspace-knowledge-pop">
                <div className="workspace-knowledge-pop-head">选择参考资料<button type="button" onClick={() => { setKnowledgeOpen(true) }}>管理知识库</button></div>
                {knowledge.length ? knowledge.map((library: WorkspaceKnowledgeLibrary) => <label className="workspace-knowledge-row" key={library.id}>
                  <Checkbox
                    checked={selections.knowledge_ids.includes(library.id)}
                    onChange={() => toggleKnowledge(library.id)}
                    disabled={Boolean(run)}
                  />
                  <span><strong>{library.name}</strong><small>{library.documents.filter((document) => document.status === "ready").length} 份就绪资料</small></span>
                </label>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有知识库" />}
              </div>}
            >
              <Button
                type="text" size="small" className={`workspace-tool${selections.knowledge_ids.length ? " is-on" : ""}`}
                icon={<BookOpen size={15} />} disabled={Boolean(run)}
              >参考资料{selections.knowledge_ids.length ? ` · ${selections.knowledge_ids.length}` : ""}<ChevronDown size={13} /></Button>
            </Popover>
            <Select
              className="workspace-model-select" size="small" variant="borderless" popupMatchSelectWidth={false}
              value={selections.model_id || undefined} onChange={(value) => void changeSelections({ ...selections, model_id: value })}
              options={selectedModels.map((model) => ({ value: model.id, label: model.label }))}
              loading={catalogLoading}
              disabled={Boolean(run)}
              placeholder={catalogLoading ? "模型加载中…" : catalogError ? "模型加载失败" : "选择模型"}
              notFoundContent={catalogLoading
                ? <span className="workspace-model-empty"><Spin size="small" /> 正在加载模型…</span>
                : catalogError
                  ? <Button type="link" size="small" onClick={() => void loadCatalog()}>模型加载失败，点击重试</Button>
                  : "暂无可用模型"}
            />
            <Tooltip title={webSearchSupported ? "联网搜索" : "当前模型不支持联网搜索"}>
              <Button
                type="text" size="small" className={`workspace-tool${selections.web_search ? " is-on" : ""}`}
                icon={<Globe size={15} />}
                disabled={!webSearchSupported || Boolean(run)}
                onClick={() => void changeSelections({ ...selections, web_search: !selections.web_search })}
              >联网</Button>
            </Tooltip>
            <span className="workspace-toolbar-spacer" />
            {run ? <Button
              type="text" className="workspace-send is-stop" aria-label="停止生成"
              icon={<CircleStop size={18} />} onClick={() => void stop()}
            /> : <Button
              type="primary" shape="circle" className="workspace-send" aria-label="发送"
              icon={busy || uploading ? <LoaderCircle size={17} className="workspace-spin" /> : <ArrowUp size={18} />}
              disabled={!chatAvailable || busy || uploading || (!draft.trim() && !pendingAttachments.length)}
              onClick={() => void send()}
            />}
          </div>
        </div>
        <p className="workspace-composer-hint">Enter 发送，Shift+Enter 换行 · 支持拖拽或粘贴附件 · 回复可导出为 Markdown</p>
      </div>
      {dragActive ? <div className="workspace-drop-overlay" aria-hidden="true">
        <div className="workspace-drop-card">
          <Paperclip size={20} />
          <strong>松开即可添加附件</strong>
          <small>支持文本、Markdown、DOCX、PDF 和图片，单个最大 20MB</small>
        </div>
      </div> : null}
    </section>

    <WorkspaceResourceMarket
      open={market !== null}
      tab={market ?? "skill"}
      resources={resources}
      knowledge={knowledge}
      csrfToken={csrfToken}
      canManagePlatform={catalog?.can_manage_platform}
      selectedVersions={{ skill: selections.skill_id, expert: selections.expert_id }}
      onClose={() => setMarket(null)}
      onRefresh={loadCatalog}
      onSelect={chooseResource}
      onOpenKnowledge={() => { setMarket(null); setKnowledgeOpen(true) }}
    />
    <WorkspaceKnowledgeManager
      open={knowledgeOpen}
      libraries={knowledge}
      csrfToken={csrfToken}
      onClose={() => setKnowledgeOpen(false)}
      onRefresh={loadCatalog}
    />
    <WorkspaceTrajectory
      open={trajectoryOpen}
      sessionId={activeSession?.id ?? null}
      onClose={() => setTrajectoryOpen(false)}
    />
    <Modal
      title="重命名对话" open={Boolean(renameTarget)} onCancel={() => setRenameTarget(null)}
      onOk={() => void saveRename()} okText="保存" cancelText="取消" width={420} zIndex={1400}
    >
      <Input value={renameValue} maxLength={100} onChange={(event) => setRenameValue(event.target.value)} onPressEnter={() => void saveRename()} />
    </Modal>
  </section>
}
