export type FileRef = {
  id: string; name: string; path: string; absolutePath: string; kind: string; version: string; unit: string;
  take: number | null; exists: boolean; availability: 'local' | 'missing' | 'cleaned'; size: number;
  url: string | null; assetId: string; sha256: string; duration: number; promptFile: string; sourceRecord: string;
}
export type Project = { id: string; name: string; path: string; episodeCount: number; cover: string | null }
export type Episode = { id: string; title: string; scriptCount: number; status: string; version: string; publishedCleaned: boolean }
export type ProjectDetail = { id: string; name: string; path: string; episodes: Episode[]; documents: FileRef[] }
export type SelectionItem = { fileId: string; unit: string; note: string; path?: string; sha256?: string }
export type Selection = { revision: number; items: SelectionItem[]; updatedAt?: string; edits: Record<string, string> }
export type Workflow = { version: string; status: string; fileId: string; qualityHold?: { active: boolean; reason: string }; publishedRetention?: { status: string }; sourceRetention?: { status: string }; finalRetention?: { status: string } }
export type Detail = { projectId: string; projectName: string; episode: string; path: string; documents: FileRef[]; videos: FileRef[]; images: FileRef[]; workflows: Workflow[]; selection: Selection; warnings: string[] }
export type AiSettings = { codexExe: string; skillPath: string; model: string; ready: boolean; provider: string }
export type AiTask = { id: string; projectId: string; projectName: string; episode: string; version: string; target: string; status: string; message: string; sessionId: string; createdAt: string; stage?: string; logPath?: string; transport?: string; pendingRequestCount?: number; execution?: { sandbox: string; approvalPolicy: string; writableRoots: string[] }; permissionIssue?: { message: string; origins: string[] } }
export type Event = { at: string; kind: string; text: string }

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(`/api/drama${path}`, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) })
  const result = await response.json()
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '操作失败，请检查输入并重试')
  return result as T
}
export const loadWorkspace = () => api<{ workspace: string; projects: Project[]; warning?: string }>('/workspace')
export const loadProject = (id: string) => api<ProjectDetail>(`/projects/${id}`)
export const loadEpisode = (id: string, ep: string) => api<Detail>(`/projects/${id}/episodes/${ep}`)
export const loadText = (id: string) => api<{ content: string; format: string }>(`/files/${id}/text`)
export const loadTasks = () => api<AiTask[]>('/ai/tasks')
export const taskLabels: Record<string, string> = { starting: '启动中', running: '执行中', waiting_for_input: '等待你处理', stopping: '停止中', completed: '本轮结束', needs_user: '需要处理', blocked: '暂时受阻', failed: '执行失败', interrupted: '已中断' }
export const isActive = (status: string) => ['starting', 'running', 'waiting_for_input', 'stopping'].includes(status)
export const statusText = (value: string) => ({ draft: '草稿', needs_revision: '待修订', ready_for_review: '待审看', published: '已发布', reviewing: '审核中', publishing: '发布处理中', editing: '剪辑中', completed: '已完成', superseded: '已替代' }[value] || value)
export const errorText = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试'
