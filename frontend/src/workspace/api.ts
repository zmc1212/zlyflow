import { ApiRequestError, jsonMutation, requestJson } from "../api"
import { mergeChatEvent, type ChatMergeEvent } from "../chat/merge-event"

export const WORKSPACE_API = "/api/workspace-assistant"

export type WorkspaceSelections = {
  skill_id: string | null
  expert_id: string | null
  knowledge_ids: string[]
  model_id: string
  web_search: boolean
}

export type WorkspaceModelCapabilities = {
  provider: string
  native_tools: boolean
  structured_output: string | null
  prompt_cache: string | null
  web_search: boolean
  usage_reporting?: boolean
  degraded?: string[]
}

export type WorkspacePackageFile = { path: string; size: number; kind: "entry" | "text" | "binary" | string; omitted?: boolean }

export type WorkspaceResource = {
  id: string
  status: string
  version: number
  created_at: string
  updated_at: string
  resource_type: "skill" | "expert"
  name: string
  description: string
  category: string
  instructions: string
  references: Record<string, string>
  package_files?: WorkspacePackageFile[]
  package_path?: string
  builtin: boolean
  platform?: boolean
  manageable?: boolean
  favorite?: boolean
  version_id: string
}

export type WorkspaceKnowledgeDocument = {
  id: string
  status: string
  version: number
  created_at: string
  updated_at: string
  filename: string
  error?: string | null
  chunk_count?: number
}

export type WorkspaceKnowledgeLibrary = {
  id: string
  status: string
  version: number
  created_at: string
  updated_at: string
  name: string
  description: string
  builtin: boolean
  documents: WorkspaceKnowledgeDocument[]
}

export type WorkspaceCatalog = {
  enabled: boolean
  available: boolean
  unavailable_reason?: string | null
  resources: WorkspaceResource[]
  knowledge: WorkspaceKnowledgeLibrary[]
  models: { id: string; label: string; capabilities?: WorkspaceModelCapabilities }[]
  can_manage_platform?: boolean
}

export type WorkspaceQuestion = {
  id: string
  title: string
  type: "single" | "multiple" | "text"
  allow_custom: boolean
  options: { label: string; value: string; description?: string; recommended?: boolean }[]
}

export type WorkspaceCitation = { id: string; filename: string; section: string; page: string; text: string }
export type WorkspaceUsage = {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cached_tokens?: number
  cache_creation_tokens?: number
  requests?: number
  cost_cny?: number
  cost_basis?: string
  unit_credits?: number
  model?: string
}
export type WorkspaceWebResult = { title: string; url: string; site?: string }
export type WorkspaceAttachment = {
  id: string
  name: string
  size: number
  kind: "text" | "image" | "file" | string
  preview?: string
  url: string
}

export type WorkspaceMessagePart =
  | { type: "markdown"; text: string }
  | { type: "attachment"; attachment: WorkspaceAttachment; text?: string }
  | { type: "image"; url: string; prompt?: string; model?: string; model_label?: string; aspect_ratio?: string; job_id?: string }
  | { type: "question"; question: WorkspaceQuestion }
  | { type: "tool"; name: string; label: string; status: string; detail?: string }
  | { type: "citations"; items: WorkspaceCitation[] }
  | { type: "usage"; usage: WorkspaceUsage }
  | { type: "web_search"; results: WorkspaceWebResult[] }

export type WorkspaceSession = {
  id: string
  status: string
  version: number
  created_at: string
  updated_at: string
  title: string
  selections: WorkspaceSelections
  active_run_id: string | null
  resource_snapshot: { skill?: WorkspaceResource; expert?: WorkspaceResource }
  pending_question: WorkspaceQuestion | null
  message_sequence?: number
}

export type WorkspaceMessage = {
  id: string
  status: string
  version: number
  created_at: string
  updated_at: string
  role: "user" | "assistant"
  parts: WorkspaceMessagePart[]
  run_id: string
  answer_to?: string | null
  error?: string | null
  feedback?: "up" | "down" | null
  resource_names?: { expert?: string; skill?: string }
  selections: WorkspaceSelections
}

export type WorkspaceSearchResult = {
  session_id: string
  title: string
  snippet: string
  updated_at: string
}

export type WorkspaceRun = {
  id: string
  status: string
  version: number
  created_at: string
  updated_at: string
  session_id: string
  message_id: string
  cancel_requested: boolean
  error?: string | null
  phase?: string
  error_code?: string | null
  retryable?: boolean
}

export type WorkspaceTraceEvent = {
  seq: number
  run_id: string
  kind: string
  payload: Record<string, any>
  created_at: string
}

export type WorkspaceCheckpoint = {
  summary: string
  covered_sequence: number
  covered_message_ids?: string[]
  tokens_before?: number
  tokens_after?: number
  method?: string
  created_at?: string
  event_seq?: number
}

export type WorkspaceTrajectory = {
  session: WorkspaceSession
  events: WorkspaceTraceEvent[]
  checkpoint: WorkspaceCheckpoint | null
  event_count: number
}

export type WorkspaceForkResult = {
  session: WorkspaceSession
  run: WorkspaceRun | null
}

export function forkWorkspaceSession(csrfToken: string, sessionId: string, value: {
  message_id?: string
  mode: "branch" | "replay" | "edit"
  title?: string
  text?: string
}) {
  return workspaceMutate<WorkspaceForkResult>(csrfToken, `/sessions/${encodeURIComponent(sessionId)}/fork`, value)
}

export function editWorkspaceSession(csrfToken: string, sessionId: string, messageId: string, text: string) {
  return forkWorkspaceSession(csrfToken, sessionId, { message_id: messageId, mode: "edit", text })
}

export function feedbackWorkspaceMessage(csrfToken: string, sessionId: string, messageId: string, value: "up" | "down" | "") {
  return workspaceMutate<WorkspaceMessage>(
    csrfToken,
    `/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/feedback`,
    { value },
  )
}

export function searchWorkspaceSessions(query: string) {
  return workspaceGet<WorkspaceSearchResult[]>(`/search?q=${encodeURIComponent(query)}`)
}

export function uploadWorkspaceAttachment(csrfToken: string, file: File) {
  return workspaceUpload<WorkspaceAttachment>(csrfToken, "/attachments", file)
}

export type WorkspaceDetail = {
  session: WorkspaceSession
  messages: WorkspaceMessage[]
  run: WorkspaceRun | null
}

export const emptyWorkspaceSelections = (): WorkspaceSelections => ({
  skill_id: null,
  expert_id: null,
  knowledge_ids: [],
  model_id: "",
  web_search: false,
})

export function workspaceGet<T>(path: string, init?: RequestInit) {
  return requestJson<T>(WORKSPACE_API + path, init)
}

export function loadWorkspaceTrajectory(sessionId: string, since = 0, limit = 500) {
  const query = new URLSearchParams({ since: String(since), limit: String(limit) })
  return workspaceGet<WorkspaceTrajectory>(`/sessions/${encodeURIComponent(sessionId)}/trajectory?${query.toString()}`)
}

export function workspaceMutate<T>(csrfToken: string, path: string, value?: unknown, method = "POST") {
  return requestJson<T>(WORKSPACE_API + path, jsonMutation(csrfToken, value, method))
}

export function workspaceUpload<T>(csrfToken: string, path: string, file: File | File[], paths?: string[]) {
  const body = new FormData()
  if (Array.isArray(file)) {
    file.forEach((item) => body.append("files", item))
    body.append("paths", JSON.stringify(paths ?? file.map((item) => item.name)))
  } else {
    body.append("file", file)
  }
  return requestJson<T>(WORKSPACE_API + path, {
    method: "POST",
    headers: { "X-CSRF-Token": csrfToken },
    body,
  })
}

export function isWorkspaceRunning(run: WorkspaceRun | null | undefined) {
  return !!run && ["queued", "running"].includes(run.status)
}

const markdownPart = (text: string): WorkspaceMessagePart => ({ type: "markdown", text })

export function mergeWorkspaceEvent(
  detail: WorkspaceDetail,
  event: ChatMergeEvent<WorkspaceMessagePart>,
  messageId: string,
): WorkspaceDetail {
  return mergeChatEvent(detail, event, messageId, markdownPart)
}

export function workspaceErrorDetail(error: unknown, fallback: string): string {
  if (error instanceof ApiRequestError) {
    const detail = (error.body as any)?.detail
    if (typeof detail === "string" && detail.trim()) return detail
    if (Array.isArray(detail) && detail.length) {
      const first = detail[0] as any
      if (first?.msg) return String(first.msg)
    }
  }
  if (error instanceof Error && error.message) return error.message
  return fallback
}

export function assistantMarkdown(messages: WorkspaceMessage[]): string {
  return messages.map((message) => {
    const parts = message.parts || []
    const text = parts
      .filter((part): part is { type: "markdown"; text: string } => part?.type === "markdown")
      .map((part) => part.text)
      .join("\n\n")
      .trim()
    const attachments = parts
      .filter((part): part is { type: "attachment"; attachment: WorkspaceAttachment; text?: string } => part?.type === "attachment" && !!part.attachment)
      .map((part) => `附件：${part.attachment.name}`)
    const images = parts
      .filter((part): part is { type: "image"; url: string; prompt?: string } => part?.type === "image" && !!part.url)
      .map((part) => `生成图片：${part.prompt || "（无提示词）"}`)
    if (!text && !attachments.length && !images.length) return ""
    return `${message.role === "user" ? "## 我" : "## 助手"}\n\n${[text, attachments.join("\n"), images.join("\n")].filter(Boolean).join("\n\n")}`
  }).filter(Boolean).join("\n\n---\n\n")
}

export function downloadText(filename: string, content: string) {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement("a")
  anchor.href = url
  anchor.download = filename
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
