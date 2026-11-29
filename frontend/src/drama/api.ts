import { cachedGet } from './requestCache'

export type FileRef = {
  id: string; name: string; path: string; absolutePath: string; kind: string; version: string; unit: string;
  take: number | null; exists: boolean; availability: 'local' | 'missing' | 'cleaned'; size: number;
  url: string | null; assetId: string; sha256: string; duration: number; promptFile: string; sourceRecord: string;
}
export type Project = { id: string; name: string; path: string; episodeCount: number; cover: string | null; coverPath?: string }
export type ProjectStorage = { projectId: string; files: number; bytes: number; scannedAt: string }
export type WorkspaceStorage = { workspace: string; projects: ProjectStorage[]; failures: { projectId: string; message: string }[]; scannedAt: string }
export type Episode = { id: string; title: string; scriptCount: number; status: string; version: string; douyinPublication?: string; publishedCleaned: boolean }
export type ProjectDetail = { id: string; name: string; path: string; episodes: Episode[]; documents: FileRef[] }
export type SelectionItem = { fileId: string; unit: string; note: string; path?: string; sha256?: string }
export type Selection = { revision: number; items: SelectionItem[]; updatedAt?: string; edits: Record<string, string> }
export type TencentPublishState = { status: 'publishing' | 'published' | 'draft_saved' | 'failed'; mode?: 'publish' | 'draft'; account?: string; startedAt?: string; finishedAt?: string; receipt?: string; lastError?: string; coverWarning?: string; title?: string; copyAutoFilled?: string[] }
export type TencentChannelStatus = { sauRoot: string; sauReady: boolean; sauError?: string; account: string; suggestedAccount: string; loginRunning?: boolean; record?: TencentPublishState; cookieValid?: boolean | null; cookieCheckError?: string }
export type ManagerPublication = { account: string; status: string; confirmedAt?: string; taskId?: string }
export type Workflow = { version: string; status: string; fileId: string; workflowSha256?: string; finalFileId?: string; publishingAccount?: string; managerPublishAvailable?: boolean; managerPublications?: ManagerPublication[]; reviewState?: 'approved' | 'pending' | 'stale'; reviewReason?: string; humanReview?: { reviewedAt: string; version: string; path: string; sha256: string }; qualityHold?: { active: boolean; reason: string }; publication?: { status?: string; method?: string; publishClickedAt?: string; confirmedAt?: string; url?: string; note?: string }; publishedRetention?: { status: string }; sourceRetention?: { status: string }; finalRetention?: { status: string }; channels?: { tencent?: TencentPublishState } }
export type DeletionReceipt = { deletedAt: string; file: Pick<FileRef, 'name' | 'path' | 'kind' | 'unit' | 'version' | 'take' | 'assetId' | 'sha256'> & { sizeBytes: number }; removed: { generationOutputs: string[]; workflows: string[]; selectionItem: boolean; retentionLedger: boolean }; cleanupError?: string; receiptError?: string }
export type EpisodeDeletion = { deleted: string; project: ProjectDetail; warning?: string; deletion: { deletedAt: string; episode: string; path: string; delivery: string; temporary: string[]; summary: { files: number; bytes: number }; workflowVersions: string[]; updatedLedgers: string[] } }
export type BatchEpisodeDeletion = { deleted: string[]; failures: { episode: string; message: string }[]; project: ProjectDetail }
export type ProjectDeletion = { deleted: string; projectId: string; path: string; episodes: string[]; summary: { files: number; bytes: number }; tasksRemoved?: number; warning?: string }
export type ProjectRename = { oldName: string; name: string; path: string; projectId: string; recordsUpdated?: string[]; tasksUpdated?: string[]; warning?: string }
export type FinalDeletion = { fileId: string; name: string; sizeBytes: number; deletion: DeletionReceipt }
export type FinalDeletionFailure = { fileId: string; name: string; message: string }
export type FinalSelectionTarget = { projectId: string; episode: string; fileId: string; name: string; version: string; size: number }
export type ProjectFinalDeletion = FinalDeletion & { episode: string }
export type ProjectFinalDeletionFailure = FinalDeletionFailure & { episode: string }
export type ProjectFinalDeletionResult = { projectId: string; deletions: ProjectFinalDeletion[]; failures: ProjectFinalDeletionFailure[] }
export type Detail = { projectId: string; projectName: string; episode: string; path: string; documents: FileRef[]; videos: FileRef[]; images: FileRef[]; workflows: Workflow[]; selection: Selection; warnings: string[]; deletion?: DeletionReceipt; deletions?: FinalDeletion[]; failures?: FinalDeletionFailure[] }
export type PhotoScriptPage = { index: number; heading: string; caption: string; visual: string; prompt: string; text: string }
export type PhotoImage = { path: string; name: string; url: string | null; size: number; width: number; height: number; sha256: string; exists: boolean; folder: string }
export type PhotoDraftImage = { path: string; caption: string; sha256?: string; width?: number; height?: number; size?: number; name?: string; url?: string; exists?: boolean }
export type PhotoPreparation = {
  id?: string; state?: 'preparing' | 'awaiting_publish_confirm' | 'publishing' | 'published' | 'reviewing' | 'unverified' | 'failed' | 'abandoned';
  revision?: number; title?: string; description?: string; tags?: string[]; imageCount?: number; account?: string;
  collection?: string; declaration?: string; preparedAt?: string; publishClicked?: boolean; publishClickCount?: number;
  clickAttemptedAt?: string; publishClickedAt?: string; lastError?: string; preparationPath?: string; url?: string;
  evidence?: { path: string; sha256: string }[]; verification?: { url?: string; observedAt?: string; visibleStatus?: string };
}
export type PhotoPublication = { status?: string; method?: string; receipt?: string; publishClickedAt?: string; publishClickCount?: number; verification?: { visibleStatus?: string; url?: string; observedAt?: string } }
export type PhotoDraft = {
  project: string; episode: string; kind: 'photo'; scriptId: string; scriptPath: string; scriptType: string;
  title: string; description: string; tags: string[]; collection: { name: string }; declaration: string; account: string;
  images: PhotoDraftImage[]; revision: number; status: string; updatedAt: string; publication: PhotoPublication;
  preparation?: PhotoPreparation;
}
export type PhotoPostContext = {
  projectId: string; projectName: string; episode: string; draftPath: string; imageFolder: string; imageFolderPath: string;
  scripts: { id: string; name: string; version: string; path: string }[];
  script: { id: string; name: string; version: string; path: string } | null;
  scriptType: 'photo' | 'video'; isPhoto: boolean; pages: PhotoScriptPage[]; scriptTitle: string;
  suggested: { title: string; description: string; tags: string[]; collection: string };
  images: PhotoImage[]; draft: PhotoDraft;
  limits: { images: number; imageBytes: number; title: number; description: number; caption: number; tags: number; tagLength: number };
  knownAccounts: string[];
  channel: { chrome: string; chromeReady: boolean; running: boolean; loginRequired: boolean; port?: number | null; profileReady: boolean };
  preparation: PhotoPreparation; publishReady: boolean; reasons: string[];
}
export type PhotoUploadResult = { image: PhotoImage; context: PhotoPostContext }
export type AiAgent = { id: string; name: string; transport?: string; ready?: boolean }
export type AgentConnection = { executable: string; args: string[]; model: string }
export type CoverSource = 'local' | 'douyin_recommended'
export const coverSourceOptions: { value: CoverSource; label: string }[] = [
  { value: 'local', label: '本地封面（缺失时 AI 生成）' },
  { value: 'douyin_recommended', label: '抖音 AI 智能推荐首图（横、竖封面）' },
]
export type AiModelCatalog = { agentId: string; models: { id: string; name: string; description: string; isDefault: boolean }[]; notice?: string; connectionVerified?: boolean }
export type BrowserIdentityStatus = 'verified' | 'mismatch' | 'unverified'
export type BrowserChannel = { chrome: string; chromeReady: boolean; profile: string; profileReady: boolean; loginRequired: boolean; port: number | null; running: boolean; browser: string; account?: string; observedAccount?: string; identityStatus?: BrowserIdentityStatus; message?: string }
export type BrowserAccount = { account: string; nickname?: string; douyinId?: string }
export type BrowserAccountEnrollment = { id: string; status?: string; account?: string; nickname?: string; douyinId?: string; message?: string; browserRunning?: boolean }
export type BrowserAccountsResponse = { accounts: BrowserAccount[]; pending: BrowserAccountEnrollment | null; addedAccount?: BrowserAccount | string; message?: string; legacyAvailable?: boolean; browserRunning?: boolean }
// The account directory is shared by the manager finals and scheduling flows.  Keep the
// aliases explicit so callers do not have to depend on the browser-channel naming.
export type ManagerAccountProfile = BrowserAccount
export type ManagerAccountDirectory = BrowserAccountsResponse
export type BrowserPreparation = { id: string; state: 'preparing' | 'awaiting_publish_confirm' | 'publishing' | 'published' | 'failed' | 'unverified' | 'abandoned'; account?: string; accountProfile?: string; title?: string; description?: string; tags?: string[]; topicSelection?: { checkedAt: string; input: 'native' | 'text' | 'existing'; selected: { name: string; count: string }[] }; collection?: string; collectionWarning?: string; declaration?: string; targetId?: string; url?: string; preparedAt?: string; publishClicked?: boolean; publishClickCount?: number; clickAttemptedAt?: string; publishClickedAt?: string; lastError?: string; preparationPath?: string; verification?: { url?: string; observedAt?: string; visibleStatus?: string }; coverSelection?: { method?: string; recommendationIndex?: number; status?: string; sameRecommendationForBoth?: boolean; warning?: string }; evidence?: { path: string; sha256: string }[]; draft?: { state: 'saved' | 'unverified' | 'failed' | 'unavailable' | 'skipped' | 'unknown'; savedAt?: string; clickedAt?: string; url?: string; targetId?: string; title?: string; description?: string; tags?: string[]; videoSha256?: string; reason?: string; lastError?: string; preparationId?: string }; resumedFrom?: 'saved_tab' | 'auto_draft' | 'continue_editing' | 'draft_box' | '' }
export type AiSettings = { codexExe: string; skillPath: string; model: string; fullAccess: boolean; ready: boolean; revision?: string; provider: string; agentId?: string; agents?: AiAgent[]; multiAgentSupported?: boolean; agentExe?: string; agentArgs?: string[]; agentConfigs?: Record<string, AgentConnection>; modelSelectionSupported?: boolean; publishSchedulingSupported?: boolean; publishCoverPreparationSupported?: boolean; coverSourceSelectionSupported?: boolean; coverImageFallbackSupported?: boolean; coverGenerationSupported?: boolean; coverImage?: CoverImageSettings; publicationSessionRecoverySupported?: boolean; managerPublishSupported?: boolean; managerAccountProfilesSupported?: boolean; managerAccountSettingsSupported?: boolean; managerMultiAccountSameFinalSupported?: boolean; photoPostSupported?: boolean; scheduledManagerPublishSupported?: boolean; browserChannel?: BrowserChannel; shotSkillPath?: string; shotReady?: boolean; downloadSupported?: boolean; browserHost?: { available: boolean; scope?: 'absent' | 'native_plugin' | 'user' | 'other'; missingKeys?: string[]; outageAt?: string } }
export type CoverImageProvider = 'openai_images' | 'openai_api_skill'
export type CoverImageSettings = { enabled: boolean; revision?: string; provider: CoverImageProvider; providerLabel: string; baseUrl: string; model: string; skillScript: string; resolvedSkillScript: string; skillScriptExists: boolean; defaultSkillScript: string; apiKeyMasked?: string | null; hasApiKey: boolean; available: boolean; unavailableReason?: string | null; defaultPrompt?: string }
export type CoverModel = { id: string; label: string; image: boolean }
export type CoverModelCatalog = { models: CoverModel[]; total: number; filtered: boolean; message: string }
export type CoverArtwork = { path: string; sha256: string; url: string }
export type CoverVersion = { version: string; registerable: boolean; blocked: boolean; reason: string; covers: Partial<Record<'landscape' | 'portrait', CoverArtwork>> }
export type CoverInputSource = 'script' | 'video' | 'manual'
export type CoverVideo = { id: string; name: string; url: string; version: string; registered: boolean; blocked: boolean; reason: string }
export type CoverContext = { episode: string; scripts: { id: string; name: string; version: string }[]; scriptId: string; scriptName: string; scriptPath: string; scriptError?: string; videos?: CoverVideo[]; title: string; prompt: string; version: string; versions: CoverVersion[]; provider: CoverImageProvider; providerLabel: string; model: string; available: boolean; unavailableReason?: string; activeTask: string; existing: Partial<Record<'landscape' | 'portrait', CoverArtwork>> }
export type CoverGeneration = { detail: Detail; version: string; title: string; prompt: string; script: string; provider: CoverImageProvider; model: string; covers: { kind: 'landscape' | 'portrait'; path: string; url: string; sha256: string }[]; registered: boolean; registrationError: string }
export type ProjectCoverScript = { id: string; episode: string; name: string; version: string; path: string }
export type ProjectCoverContext = { projectId: string; projectName: string; scripts: ProjectCoverScript[]; scriptId: string; episode: string; scriptName: string; title: string; prompt: string; provider: CoverImageProvider; providerLabel: string; model: string; available: boolean; unavailableReason?: string; existing: CoverArtwork | null }
export type ProjectCoverResult = { project: Project; version: string; title: string; prompt: string; script: string; episode: string; provider: CoverImageProvider; model: string; cover: { kind: 'project'; path: string; url: string; sha256: string; ratio: string }; promptPath: string; recordPath: string; warning?: string }
export type CollectionCopyHook = { episode: string; text: string }
export type CollectionCopy = { projectId: string; projectName: string; projectPath: string; collectionName: string; collectionNameSource: 'workflow' | 'project' | 'manual'; genre: string; characters: string[]; tags: string[]; hooks: CollectionCopyHook[]; episodes: { total: number; withCopy: number; latest: string }; workflowCount: number; description: string; generatedAt: string }
export type PublishOption = { episode: string; title: string; versions: { version: string; ready: boolean; account: string; reason: string; needsCoverPreparation?: boolean; missingCovers?: string[]; needsAccount?: boolean; needsRegistration?: boolean }[] }
export type PublishOptions = { episodes: PublishOption[]; knownAccounts: string[] }
export type PublishSchedule = { publishAt: string; dispatchedAt?: string; attemptedAt?: string; autoCovers?: boolean; needsCoverPreparation?: boolean; preparedAt?: string; publishChannel?: 'agent' | 'manager'; autoPublish?: boolean; snapshot: { coverSource?: CoverSource; account: string; files: { path: string; size: number; sha256: string }[]; workflowSha256: string; needsCoverPreparation?: boolean; missingCovers?: string[] } }
export type SessionCleanup = { state: 'running' | 'failed' | 'completed'; sessionId: string; startedAt: string; archivedAt?: string; deleteRequestedAt?: string; deletedAt?: string; completedAt?: string; lastError?: string }
export type SessionRecovery = { state: 'waiting' | 'recovered' | 'exhausted' | 'cancelled' | 'interrupted'; attempts: number; maxAttempts: number; startedAt: string; nextRetryAt?: string; completedAt?: string; lastError?: string; unarchive?: { sessionId: string; state: 'running' | 'restored' | 'failed' | 'cancelled' | 'interrupted'; startedAt: string; completedAt?: string; lastError?: string } }
export type ManualPublication = { source: 'manager_user'; confirmedAt: string; account: string; version: string; receipt: string; url: string; note: string }
export type PublicationSessionRecovery = { state: 'checking' | 'creating' | 'ready' | 'failed' | 'cancelled' | 'interrupted'; sourceSessionId: string; startedAt: string; sourceTurnId?: string; requestedAt?: string; sessionId?: string; completedAt?: string; lastError?: string }
export type AiTask = { publicationSessionRecovery?: PublicationSessionRecovery; publishChannel?: 'manager'; managerTargetAccount?: string; autoPublish?: boolean; browserPreparation?: BrowserPreparation; coverSource?: CoverSource; updatedAt?: string; manualPublication?: ManualPublication; versionTransitions?: { fromVersion: string; toVersion: string; at: string; reason: string; finalVideoPath?: string; finalVideoSha256?: string }[]; agentCapabilities?: { resume?: boolean }; sessionRecovery?: SessionRecovery; sessionCleanup?: SessionCleanup; schedule?: PublishSchedule; agentId?: string; model?: string; settings?: Pick<AiSettings, 'agentId' | 'model' | 'codexExe' | 'agentExe' | 'agentArgs'>; id: string; projectId: string; projectName: string; episode: string; version: string; target: string; status: string; message: string; sessionId: string; createdAt: string; instruction?: string; shot?: Pick<FileRef, 'id' | 'unit' | 'version' | 'take' | 'path' | 'assetId' | 'sha256' | 'promptFile' | 'sourceRecord' | 'availability'>; download?: { scope: 'episode' | 'file'; items: Pick<FileRef, 'id' | 'unit' | 'version' | 'take' | 'path' | 'assetId' | 'sha256' | 'promptFile' | 'sourceRecord' | 'availability'>[] }; stage?: string; phase?: 'production' | 'publication' | 'cover_preparation'; publishQueue?: { account: string; state: 'queued' | 'running' | 'held' | 'done' | 'cancelled' | 'paused'; attempted?: boolean; holdsChannel?: boolean; position?: number; waitingFor?: string; notBefore?: string; releaseReason?: 'not_submitted' | 'account_unverified'; releasedAt?: string }; logPath?: string; transport?: string; pendingRequestCount?: number; execution?: { fullAccess?: boolean; sandbox: string; approvalPolicy: string | { granular: Record<string, boolean> }; writableRoots: string[] }; permissionIssue?: { message: string; origins: string[] }; copyFill?: { state: string; startedAt?: string; completedAt?: string; lastError?: string }; copyFillAvailable?: boolean }
export type Event = { at: string; kind: string; text: string }
export type PublicationHandoff = { taskId: string; threadId: string; expectedUpdatedAt: string; url: string; prompt: string }
// Codex answers in the session language, so both the English and Chinese denial wordings count.
export const browserChannelBlocked = (message: string) => /browser access host is unavailable|local browser use is disabled|浏览器访问宿主仍不可用|浏览器访问宿主不可用|浏览器访问宿主缺失|未继承浏览器访问宿主|拿不到可用的 Chrome 浏览器通道/i.test(message)
export const needsDesktopPublication = (task: AiTask) => task.target === 'publish' && task.phase === 'publication'
  && ['blocked', 'needs_user', 'failed'].includes(task.status) && task.stage === 'browser_connection'
  && browserChannelBlocked(task.message)
  && (task.settings?.agentId || task.agentId || 'codex') === 'codex'
  && task.publishQueue?.state === 'held' && !task.manualPublication && !task.sessionCleanup

export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); this.name = 'ApiError' }
}

/** Default 10-minute guard so a hung backend cannot leave a request pending forever;
 *  the dev proxy allows 900s for long endpoints and callers may pass their own budget. */
const REQUEST_TIMEOUT_MS = 600000

export async function api<T>(path: string, method = 'GET', body?: unknown, timeoutMs = REQUEST_TIMEOUT_MS): Promise<T> {
  const response = await fetch(`/api/drama${path}`, {
    method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
    signal: timeoutMs > 0 ? AbortSignal.timeout(timeoutMs) : undefined,
  }).catch((error: unknown) => {
    const timeout = (error as { name?: string } | null)?.name === 'TimeoutError'
    throw new ApiError(timeout ? '请求超时，请稍后重试' : '无法连接本地服务，请确认管理器后端正在运行', 0)
  })
  let result: unknown = {}
  try { result = await response.json() } catch { /* An empty or non-JSON body still maps to a readable message. */ }
  if (!response.ok) throw new ApiError(typeof (result as { detail?: unknown }).detail === 'string' ? (result as { detail?: string }).detail! : '操作失败，请检查输入并重试', response.status)
  return result as T
}

/** Upload one image as multipart; the browser supplies the boundary header. */
export async function uploadFile<T>(path: string, file: File): Promise<T> {
  const body = new FormData()
  body.append('file', file, file.name)
  const response = await fetch(`/api/drama${path}`, { method: 'POST', body, signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) })
  let result: unknown = {}
  try { result = await response.json() } catch { /* An empty or non-JSON error still maps to a readable message. */ }
  if (!response.ok) {
    const detail = (result as { detail?: unknown }).detail
    throw new ApiError(typeof detail === 'string' ? detail : '上传失败，请检查图片后重试', response.status)
  }
  return result as T
}
export type DownloadRuntime = { ready: boolean; supported: boolean; activeWork: boolean | null }
export async function loadDownloadRuntime(): Promise<DownloadRuntime> {
  const settings = await api<AiSettings>('/ai/settings')
  const runtime: DownloadRuntime = { ready: Boolean(settings.shotReady), supported: settings.downloadSupported === true, activeWork: null }
  if (!runtime.supported) {
    try {
      const response = await fetch('/api/health')
      if (response.ok) {
        const health = await response.json()
        runtime.activeWork = typeof health.active_work === 'boolean' ? health.active_work : null
      }
    } catch { /* Preserve the unsupported state when the old backend is restarting. */ }
  }
  return runtime
}
export const loadWorkspace = () => api<{ workspace: string; projects: Project[]; warning?: string }>('/workspace')
export const loadWorkspaceStorage = () => api<WorkspaceStorage>('/workspace/storage')
export const formatBytes = (value: number) => {
  if (!Number.isFinite(value) || value <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  const exponent = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1)
  const amount = value / 1024 ** exponent
  return `${Number(amount.toFixed(amount >= 100 ? 0 : 1))} ${units[exponent]}`
}
export const loadProject = (id: string) => api<ProjectDetail>(`/projects/${id}`)
export const renameProject = (id: string, name: string) => api<ProjectRename>(`/projects/${id}/rename`, 'POST', { name })
export const loadEpisode = (id: string, ep: string) => api<Detail>(`/projects/${id}/episodes/${ep}`)
export const loadText = (id: string) => api<{ content: string; format: string }>(`/files/${id}/text`)
export const loadTasks = () => api<AiTask[]>('/ai/tasks')
// AI 设置被设置弹层、工作流抽屉、发布检查等重复读取；缓存由设置与封面设置保存（PUT）成功后失效。
export const loadAiSettings = () => cachedGet('settings', () => api<AiSettings>('/ai/settings'))
// 发布选项目前只用于成片/图文页的账号建议列表；成片集合变化后由调用方按项目 key 失效。
export const loadPublishOptions = (projectId: string) => cachedGet(`publish-options:${projectId}`, () => api<PublishOptions>(`/projects/${projectId}/publish-options`))
export const taskLabels: Record<string, string> = { scheduled_for_publish: '等待定时发布', schedule_missed: '预约需要处理', schedule_cancelled: '预约已取消', starting: '启动中', running: '执行中', queued_for_publish: '排队待发布', waiting_for_input: '等待你处理', stopping: '停止中', completed: '本轮结束', needs_user: '需要处理', blocked: '暂时受阻', failed: '执行失败', interrupted: '已中断' }
export const isActive = (status: string) => ['starting', 'running', 'queued_for_publish', 'waiting_for_input', 'stopping'].includes(status)
export const statusText = (value: string, fallback = '状态已更新') => ({ draft: '草稿', needs_revision: '待修订', edited: '成片已完成', ready_to_publish: '待发布', ready_for_review: '待审看', reviewed: '已审看', published: '已发布', reviewing: '审核中', publishing: '发布处理中', editing: '剪辑中', completed: '已完成', superseded: '已替代', cleaned: '已清理', retained: '已保留', pending: '待处理', deferred: '暂缓', approved: '已审看', queued: '排队中', submitted: '已提交', needs_check: '待核对' }[value] || fallback)
export const errorText = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试'
