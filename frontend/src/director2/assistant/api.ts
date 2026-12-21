import { jsonMutation, requestJson } from "../../api"
import { mergeChatEvent, type ChatMergeEvent } from "../../chat/merge-event"
import type { EditingContext } from "./editing-tools"
import type { EditingAction } from "../../editing/api"

export const ASSISTANT_API = "/api/director-assistant"
export type RecordBase = { id: string; status: string; version: number; created_at: string; updated_at: string }
export type AssistantSelections = { skill_id: string | null; expert_id: string | null; knowledge_ids: string[]; model_id: string; web_search: boolean }
export type ModelCapabilities = {
  provider: string; native_tools: boolean; structured_output: string | null
  prompt_cache: string | null; web_search: boolean; usage_reporting?: boolean; degraded?: string[]
}
export type AssistantResource = RecordBase & {
  resource_type: "skill" | "expert"; name: string; description: string; category: string
  instructions: string; references: Record<string, string>; builtin: boolean; platform?: boolean
  manageable?: boolean; favorite?: boolean; version_id: string
}
export type KnowledgeDocument = RecordBase & { filename: string; error?: string | null; chunk_count?: number }
export type KnowledgeLibrary = RecordBase & { name: string; description: string; builtin: boolean; documents: KnowledgeDocument[] }
export type AssistantCatalog = {
  enabled: boolean; available: boolean; unavailable_reason?: string | null; resources: AssistantResource[]
  knowledge: KnowledgeLibrary[]; models: { id: string; label: string; capabilities?: ModelCapabilities }[]; can_manage_platform?: boolean
}
export type AssistantSession = RecordBase & {
  title: string; project_id: string | null; selections: AssistantSelections; active_run_id: string | null
  resource_snapshot: { skill?: AssistantResource; expert?: AssistantResource }; pending_question: AssistantQuestion | null
  context?: EditingContext | null
}
export type AssistantQuestion = { id: string; title: string; type: "single" | "multiple" | "text"; allow_custom: boolean; options: { label: string; value: string; description?: string; recommended?: boolean }[] }
export type KnowledgeCitation = { id: string; filename: string; section: string; page: string; text: string }
export type AssistantUsage = { prompt_tokens: number; completion_tokens: number; total_tokens: number; cached_tokens?: number; cache_creation_tokens?: number; requests?: number; cost_cny?: number; cost_basis?: "actual" | "estimated" | string; unit_credits?: number; model?: string }
export type WebSearchResult = { title: string; url: string; site?: string }
export type AssistantAttachment = {
  id: string
  name: string
  size: number
  kind: "text" | "image" | "file" | string
  preview?: string
  url: string
}
export type MessagePart =
  | { type: "markdown"; text: string }
  | { type: "attachment"; attachment: AssistantAttachment; text?: string }
  | { type: "question"; question: AssistantQuestion }
  | { type: "artifact"; artifact_id: string }
  | { type: "approval"; proposal_id: string }
  | { type: "edit_action"; action_id: string }
  | { type: "tool"; name: string; label: string; status: string; detail?: string }
  | { type: "citations"; items: KnowledgeCitation[] }
  | { type: "usage"; usage: AssistantUsage }
  | { type: "web_search"; results: WebSearchResult[] }
export type AssistantMessage = RecordBase & { role: "user" | "assistant"; parts: MessagePart[]; run_id: string; error?: string | null; resource_names?: { expert?: string; skill?: string }; selections: AssistantSelections }
export type AssistantArtifact = RecordBase & {
  title: string; artifact_type: "script" | "assets" | "episodes" | "storyboard" | "prompt" | "plan"
  content: string; revision: number; session_id: string; application_id?: string; applied_project_id?: string
  data: { section?: "body" | "setting"; assets?: { name: string; kind: string }[]; episodes?: { episode_num: number; title: string; episode_id?: string }[] }
}
export type AssistantRun = RecordBase & { session_id: string; message_id: string; cancel_requested: boolean; error?: string | null }
export type MediaProposal = RecordBase & {
  title: string; media_type: "asset_image" | "video" | "voice" | "compose"
  project_id: string; project_name: string; asset_id?: string; episode_id?: string; beat_id?: string
  options: Record<string, unknown>; quantity: number; execution_id?: string
  model_name?: string; target_name?: string; creation_parameters?: { label: string; value: unknown }[]
}
export type MediaExecution = RecordBase & { error?: string; result?: Record<string, unknown>; title: string }
export type AssistantDetail = { session: AssistantSession; messages: AssistantMessage[]; artifacts: AssistantArtifact[]; proposals: MediaProposal[]; executions: MediaExecution[]; edit_proposals?: EditingAction[]; run: AssistantRun | null }
export type ApplicationPreview = RecordBase & { project_id: string; project_name: string; changes: { entity: string; label: string; operation: "add" | "update"; target_id: string }[] }

export const emptySelections = (): AssistantSelections => ({ skill_id: null, expert_id: null, knowledge_ids: [], model_id: "", web_search: false })
export function assistantGet<T>(path: string) { return requestJson<T>(ASSISTANT_API + path) }

/** 会话的运行轨迹（与创作空间同一形状）。导演台在 P2 接入 append-only 轨迹后才开始有事件。 */
export function loadAssistantTrajectory(sessionId: string, since = 0, limit = 500) {
  const query = new URLSearchParams({ since: String(since), limit: String(limit) })
  return assistantGet<import("../../chat/trajectory").ChatTraceData>(`/sessions/${encodeURIComponent(sessionId)}/trajectory?${query.toString()}`)
}
export function assistantMutate<T>(csrfToken: string, path: string, value?: unknown, method = "POST") {
  return requestJson<T>(ASSISTANT_API + path, jsonMutation(csrfToken, value, method))
}
export function assistantUpload<T>(csrfToken: string, path: string, file: File) {
  const body = new FormData(); body.append("file", file)
  return requestJson<T>(ASSISTANT_API + path, { method: "POST", headers: { "X-CSRF-Token": csrfToken }, body })
}
/** 上传对话附件（文本 / DOCX / PDF / 图片）；返回可直接放进消息的引用。 */
export function uploadAssistantAttachment(csrfToken: string, file: File) {
  return assistantUpload<AssistantAttachment>(csrfToken, "/attachments", file)
}
export const mediaLabels = { asset_image: "资产生图", video: "视频生成", voice: "配音", compose: "成片合成" }
export const artifactLabels = { script: "剧本", assets: "资产设定", episodes: "分集大纲", storyboard: "分镜", prompt: "提示词", plan: "制作计划" }

export function isAssistantRunning(run: AssistantRun | null | undefined) {
  return !!run && ["queued", "running"].includes(run.status)
}

const markdownPart = (text: string): MessagePart => ({ type: "markdown", text })

export function mergeAssistantEvent(detail: AssistantDetail, event: ChatMergeEvent<MessagePart>, messageId: string): AssistantDetail {
  return mergeChatEvent(detail, event, messageId, markdownPart)
}
