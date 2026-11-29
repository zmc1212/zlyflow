import { useEffect, useState } from 'react'
import { Alert, AutoComplete, Button, Checkbox, Empty, Form, Input, Modal, Popconfirm, Segmented, Select, Tag, message } from 'antd'
import { Bot, Check, CheckCheck, Chrome, FolderOpen, Trash2, Tv } from 'lucide-react'
import { isDesktopRuntime, revealPath } from '../standalone/desktop'
import { setVisibleInterval } from '../visibleInterval'
import LazyVideo from './LazyVideo'
import { api, coverSourceOptions, errorText, formatBytes, isActive, loadAiSettings, loadPublishOptions, loadTasks, type AiTask, type BrowserAccount, type BrowserChannel, type CoverSource, type Detail, type FileRef, type FinalSelectionTarget, type ManagerPublication, type ProjectFinalDeletionResult, type TencentChannelStatus } from './api'
import { invalidateCache } from './requestCache'

export const managerAccountKey = (account: string) => account.normalize('NFKC').trim().toLocaleLowerCase()
const managerPublicationStatusKey = (status: string) => status.normalize('NFKC').trim().toLocaleLowerCase().replace(/[\s-]+/g, '_')
const managerPublicationNonBlockingStatuses = new Set(['not_submitted', 'cancelled'])
export const managerPublicationBlocksAccount = (publications: ManagerPublication[] | undefined, account: string, profiles: BrowserAccount[] = []) => {
  const target = managerAccountKey(account)
  if (!target) return false
  const targetProfile = profiles.find(profile => managerAccountKey(String(profile.account || '')) === target)
  const targetIdentity = targetProfile ? managerAccountIdentityKey(targetProfile) : ''
  return (publications || []).some(publication => {
    const publicationAccount = managerAccountKey(String(publication.account || ''))
    const terminal = !managerPublicationNonBlockingStatuses.has(managerPublicationStatusKey(String(publication.status || '')))
    if (!terminal) return false
    if (publicationAccount === target) return true
    const publicationProfile = profiles.find(profile => managerAccountKey(String(profile.account || '')) === publicationAccount)
    return Boolean(targetIdentity && publicationProfile && managerAccountIdentityKey(publicationProfile) === targetIdentity)
  })
}
export const managerPublicationAwaitingReview = (status: string) =>
  ['submitted', 'needs_check', 'reviewing'].includes(managerPublicationStatusKey(status))
export const managerPublicationStatusLabel = (status: string) => ({
  published: '已发布', reviewing: '审核中', submitted: '已提交', needs_check: '待核对',
  publishing: '发布中', queued: '排队中', queued_for_publish: '排队中', running: '执行中', waiting: '等待中',
  completed: '已结束', failed: '失败', cancelled: '已作废', not_submitted: '未提交', unknown: '未知',
} as Record<string, string>)[managerPublicationStatusKey(status)] || '状态已更新'

export const managerAccountIdentityKey = (profile: BrowserAccount) => {
  const douyinId = managerAccountKey(String(profile.douyinId || ''))
  return douyinId ? `douyin:${douyinId}` : `account:${managerAccountKey(String(profile.account || ''))}`
}

/** De-duplicate aliases exposed by account enrollment before rendering a picker. */
export const dedupeManagerAccounts = (profiles: BrowserAccount[]) => {
  const seen = new Set<string>()
  return profiles.filter(profile => {
    const key = managerAccountIdentityKey(profile)
    if (!managerAccountKey(String(profile.account || '')) || seen.has(key)) return false
    seen.add(key)
    return true
  })
}

export const managerAccountLabel = (profile: BrowserAccount) => {
  const account = String(profile.account || '').trim()
  const nickname = String(profile.nickname || '').trim()
  const douyinId = String(profile.douyinId || '').trim()
  const handle = douyinId && managerAccountKey(douyinId) !== managerAccountKey(account)
    && managerAccountKey(douyinId) !== managerAccountKey(nickname) ? douyinId : ''
  if (nickname) return handle ? `${nickname} · 抖音号：${handle}` : nickname
  const primary = account || (handle ? `抖音号：${handle}` : '未命名账号')
  return [primary, handle ? `抖音号：${handle}` : '', '昵称未读取，请打开并核对账号后刷新'].filter(Boolean).join(' · ')
}

/** Keep a historical workflow account selectable even if it predates enrollment. */
export const managerAccountOptions = (profiles: BrowserAccount[], legacyAccount = '') => {
  const result = [...dedupeManagerAccounts(profiles)]
  const fallback = legacyAccount.trim()
  if (fallback) {
    const known = profiles.find(profile => managerAccountKey(profile.account) === managerAccountKey(fallback))
    if (known) {
      const identity = managerAccountIdentityKey(known)
      const index = result.findIndex(profile => managerAccountIdentityKey(profile) === identity)
      if (index >= 0) result[index] = { ...result[index], ...known, account: fallback }
    } else if (!result.some(profile => managerAccountKey(profile.account) === managerAccountKey(fallback))) {
      result.push({ account: fallback })
    }
  }
  return result
}

export const managerDefaultAccount = (legacyAccount: string, profiles: BrowserAccount[]) => {
  const fallback = legacyAccount.trim()
  if (fallback) {
    const registered = profiles.find(profile => managerAccountKey(profile.account) === managerAccountKey(fallback))
    return registered?.account || fallback
  }
  return dedupeManagerAccounts(profiles)[0]?.account || ''
}

type FinalsAccountProps = { managerAccounts?: BrowserAccount[]; onOpenAccounts?: () => void }
type FinalsSelectionProps = {
  selectedFinalIds: string[]
  onFinalSelectionChange: (fileId: string, checked: boolean) => void
  onSelectAllFinals: (checked: boolean) => void
}
type DouyinChannel = 'manager' | 'ai'

export const finalDeletePhrase = (count: number) => `删除${count}个成片`
export const finalSelectionTarget = (detail: Detail, item: FileRef): FinalSelectionTarget => ({
  projectId: detail.projectId, episode: detail.episode, fileId: item.id,
  name: item.name, version: item.version, size: item.size,
})
export const toggleFinalSelectionTarget = (selected: FinalSelectionTarget[], target: FinalSelectionTarget, checked: boolean) => {
  const key = JSON.stringify([target.projectId, target.episode, target.fileId])
  const kept = selected.filter(item => JSON.stringify([item.projectId, item.episode, item.fileId]) !== key)
  return checked ? [...kept, target] : kept
}
export const reconcileSelectedFinalTargets = (selected: FinalSelectionTarget[], detail: Detail) => {
  const available = new Set(detail.videos.filter(item => item.kind === 'final').map(item => item.id))
  return selected.filter(item => item.projectId !== detail.projectId || item.episode !== detail.episode || available.has(item.fileId))
}
export const reconcileDeletedFinalTargets = (selected: FinalSelectionTarget[], result: ProjectFinalDeletionResult) => {
  const deleted = new Set(result.deletions.map(item => JSON.stringify([item.episode, item.fileId])))
  return selected.filter(item => item.projectId !== result.projectId || !deleted.has(JSON.stringify([item.episode, item.fileId])))
}

/** Distinct folders that currently hold playable finals, in list order, with one sample file each. */
export const finalsFolderEntries = (detail: Detail) => {
  const folders = new Map<string, FileRef>()
  for (const item of detail.videos) {
    if (item.kind !== 'final' || !item.exists || !item.absolutePath) continue
    const folder = item.absolutePath.replace(/[\\/]+$/, '').replace(/[\\/][^\\/]+$/, '') || item.absolutePath
    if (!folders.has(folder)) folders.set(folder, item)
  }
  return [...folders].map(([folder, first]) => ({ folder, first }))
}

/** The delivery folder wins when finals live in more than one folder; otherwise the first one. */
export const preferredFinalsFolder = (entries: ReturnType<typeof finalsFolderEntries>) =>
  entries.find(entry => /[\\/]03_交付成片(?:[\\/]|$)/.test(entry.folder)) || entries[0] || null
export const releaseFinalPreviews = () => {
  if (typeof document === 'undefined') return () => {}
  const previews = Array.from(document.querySelectorAll<HTMLVideoElement>('.dm-finals-pane video'))
    .map(video => ({ video, src: video.getAttribute('src') || '' }))
  for (const { video } of previews) {
    video.pause()
    video.removeAttribute('src')
    video.load()
  }
  return () => {
    for (const { video, src } of previews) {
      if (!video.isConnected || !src) continue
      video.setAttribute('src', src)
      video.load()
    }
  }
}

export default function Finals({ detail, activeTask, tasks, onReviewed, onStarted, onPublicationConfirmed,
  managerAccounts: registeredAccountsProp, onOpenAccounts, onDeleted,
  selectedFinalIds, onFinalSelectionChange, onSelectAllFinals,
}: {
  detail: Detail; activeTask: boolean; tasks: AiTask[]; onReviewed: (detail: Detail) => void; onStarted: (task: AiTask) => void;
  onPublicationConfirmed?: () => void;
  onDeleted?: () => void;
} & FinalsAccountProps & FinalsSelectionProps) {
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [coverSource, setCoverSource] = useState<CoverSource>('local')
  const [coverSourceSupported, setCoverSourceSupported] = useState(false)
  const [managerSupported, setManagerSupported] = useState(false)
  const [managerIdentitySupported, setManagerIdentitySupported] = useState(false)
  const [managerAccountSettingsSupported, setManagerAccountSettingsSupported] = useState(false)
  const [managerMultiAccountSupported, setManagerMultiAccountSupported] = useState(false)
  const [channel, setChannel] = useState<BrowserChannel | null>(null)
  const [channelsByAccount, setChannelsByAccount] = useState<Record<string, BrowserChannel>>({})
  const [channelBusy, setChannelBusy] = useState('')
  const [knownAccounts, setKnownAccounts] = useState<string[]>([])
  const [publishAccounts, setPublishAccounts] = useState<Record<string, string>>({})
  const [managerTargetAccounts, setManagerTargetAccounts] = useState<Record<string, string>>({})
  const [douyinChannels, setDouyinChannels] = useState<Record<string, DouyinChannel>>({})
  const [tencentStatus, setTencentStatus] = useState<TencentChannelStatus | null>(null)
  const [markTarget, setMarkTarget] = useState<{ task: AiTask; item: FileRef } | null>(null)
  const [markError, setMarkError] = useState('')
  const [markForm] = Form.useForm()
  const [tencentAccountDraft, setTencentAccountDraft] = useState('')
  const [tencentDraft, setTencentDraft] = useState(false)
  const [tencentHeaded, setTencentHeaded] = useState(true)
  useEffect(() => {
    let active = true
    loadPublishOptions(detail.projectId).then(options => {
      if (active) setKnownAccounts(options.knownAccounts || [])
    }).catch(() => {})
    loadAiSettings().then(settings => {
      if (!active) return
      setCoverSourceSupported(settings.coverSourceSelectionSupported === true)
      if (settings.coverSourceSelectionSupported === true) setCoverSource('douyin_recommended')
      setManagerSupported(settings.managerPublishSupported === true)
      setManagerIdentitySupported(settings.managerAccountProfilesSupported === true)
      setManagerAccountSettingsSupported(settings.managerAccountSettingsSupported === true)
      setManagerMultiAccountSupported(settings.managerMultiAccountSameFinalSupported === true)
      setChannel(settings.browserChannel || null)
    }).catch(() => {})
    return () => { active = false }
  }, [])
  // 发布选项缓存的 key 按项目；审看、发布、删除成片或登记发布记录都会改变它，成功后立即失效。
  const invalidatePublishOptions = () => invalidateCache(`publish-options:${detail.projectId}`)
  const finals = detail.videos.filter(item => item.kind === 'final')
  const selectedFinals = finals.filter(item => selectedFinalIds.includes(item.id))
  const allFinalsSelected = finals.length > 0 && selectedFinals.length === finals.length
  const someFinalsSelected = selectedFinals.length > 0 && !allFinalsSelected
  const desktop = isDesktopRuntime()
  const finalsFolder = preferredFinalsFolder(finalsFolderEntries(detail))
  const selectionDisabled = activeTask || !!busy
  const registeredManagerProfiles = registeredAccountsProp || []
  const managerAccounts = dedupeManagerAccounts(registeredManagerProfiles)
  const managerAccountSettingsAction = onOpenAccounts
  // The registered directory is an App-owned snapshot.  If the capability is absent,
  // retain the old knownAccounts AutoComplete and never pretend enrollment succeeded.
  const managerDirectoryEnabled = managerAccountSettingsSupported
  // Manager Chrome is the default Douyin channel; the choice is kept per final card.
  const douyinChannel = (item: FileRef): DouyinChannel => !managerSupported ? 'ai' : douyinChannels[item.id] === 'ai' ? 'ai' : 'manager'
  const backendPending = detail.workflows.length > 0 && detail.workflows.every(workflow => !workflow.workflowSha256)
  const managerAccount = (item: FileRef, account = '') => {
    const workflow = detail.workflows.find(value => value.finalFileId === item.id)
    return (workflow?.publishingAccount || account || '').trim()
  }
  const managerTargetAccount = (item: FileRef, account = '') => {
    const override = managerTargetAccounts[item.id]
    return override === undefined ? managerDefaultAccount(managerAccount(item, account), registeredManagerProfiles) : override.trim()
  }
  const channelForAccount = (account: string) => channelsByAccount[managerAccountKey(account)]
  async function launchChannel(account: string) {
    const target = account.trim()
    if (!target) {
      setError('请先填写本版发布账号，再打开对应账号的管理器 Chrome')
      return
    }
    setChannelBusy(managerAccountKey(target)); setError('')
    try {
      const result = await api<BrowserChannel>('/ai/browser-channel/launch', 'POST', { account: target })
      setChannel(result)
      setChannelsByAccount(current => ({ ...current, [managerAccountKey(target)]: result }))
      if (result.identityStatus === 'verified') message.success(result.message || `已确认管理器 Chrome 登录账号「${result.observedAccount || target}」`)
      else if (result.identityStatus === 'mismatch') message.warning(result.message || `当前 Chrome 账号为「${result.observedAccount || '未知'}」，需要「${target}」`)
      else message.info(result.message || `已打开管理器 Chrome，请登录账号「${target}」后再核对`)
    } catch (e) { setError(errorText(e)) } finally { setChannelBusy('') }
  }
  function tencentAccount() {
    return (tencentAccountDraft || tencentStatus?.suggestedAccount || 'wechat_channels').trim() || 'wechat_channels'
  }
  async function refreshTencent(check = false) {
    const item = detail.videos.find(value => value.kind === 'final')
    if (!item) return
    try {
      setTencentStatus(await api<TencentChannelStatus>(
        `/projects/${detail.projectId}/episodes/${detail.episode}/finals/${item.id}/tencent-status${check ? '?check=true' : ''}`))
    } catch { /* 状态获取失败不阻塞发布，后端会再次校验 */ }
  }
  useEffect(() => { void refreshTencent() }, [detail.projectId, detail.episode])
  const tencentRecord = detail.workflows.map(value => value.channels?.tencent).find(Boolean)
  const publishingTencent = tencentRecord?.status === 'publishing'
  useEffect(() => {
    if (!publishingTencent) return
    const stop = setVisibleInterval(() => void (async () => {
      const item = detail.videos.find(value => value.kind === 'final')
      if (!item) return
      try {
        const status = await api<TencentChannelStatus>(
          `/projects/${detail.projectId}/episodes/${detail.episode}/finals/${item.id}/tencent-status`)
        setTencentStatus(status)
        if (status.record && status.record.status !== 'publishing') {
          onReviewed(await api<Detail>(`/projects/${detail.projectId}/episodes/${detail.episode}`))
          if (status.record.status === 'published') message.success('视频号发布成功，可在视频号后台核对作品')
          else if (status.record.status === 'draft_saved') message.success('视频号草稿已保存，可在视频号后台继续编辑或发表')
          else message.error(`视频号发布失败：${status.record.lastError || '请查看发布回执'}`)
          if (status.record.coverWarning) message.warning(status.record.coverWarning)
        }
      } catch { /* 下一轮继续轮询 */ }
    })(), 4000)
    return stop
  }, [publishingTencent, detail.projectId, detail.episode])
  async function startTencentLogin() {
    const item = detail.videos.find(value => value.kind === 'final')
    if (!item) throw new Error('本集没有成片，无法打开视频号登录')
    setBusy('tencent-login'); setError('')
    try {
      const result = await api<{ running: boolean; message: string }>(
        `/projects/${detail.projectId}/episodes/${detail.episode}/finals/${item.id}/tencent-login`, 'POST',
        { account: tencentAccount() })
      message.info(result.message)
      setTencentStatus(current => (current ? { ...current, loginRunning: true } : current))
      setTimeout(() => { void refreshTencent(true) }, 60000)
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }
  async function actTencent(item: FileRef) {
    const workflow = detail.workflows.find(value => value.finalFileId === item.id)
    if (!workflow?.workflowSha256 || !item.sha256) return
    setBusy(`${item.id}-tencent`); setError('')
    try {
      const updated = await api<Detail>(
        `/projects/${detail.projectId}/episodes/${detail.episode}/finals/${item.id}/publish-tencent`, 'POST',
        { sha256: item.sha256, account: tencentAccount(), draft: tencentDraft, headed: tencentHeaded })
      onReviewed(updated)
      const record = updated.workflows.find(value => value.finalFileId === item.id)?.channels?.tencent
      const autoCopy = record?.copyAutoFilled || []
      if (autoCopy.length) {
        const labels = autoCopy.map(field => field === 'title' ? '标题' : field === 'description' ? '简介' : field).join('、')
        message.info(`本版未填写${labels}，已按合集与剧本自动生成并写入工作流${record?.title ? `：${record.title}` : ''}`)
      }
      message.success(tencentDraft ? '视频号发布已开始（存草稿），完成后自动刷新结果'
        : '视频号发布已开始，完成后自动刷新结果；请勿关闭管理器')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }
  async function act(item: FileRef, action: 'review' | 'publish' | 'publish-manager') {
    const workflow = detail.workflows.find(value => value.finalFileId === item.id)
    if (busy) return
    if (action !== 'review' && (!workflow?.workflowSha256 || !item.sha256)) return
    if (action === 'review' && workflow && (!workflow.workflowSha256 || !item.sha256)) return
    setBusy(`${item.id}-${action}`); setError('')
    try {
      const path = `/projects/${detail.projectId}/episodes/${detail.episode}/finals/${item.id}`
      if (action === 'review') {
        onReviewed(await api<Detail>(`${path}/review`, 'POST', { workflowSha256: workflow?.workflowSha256 || '', sha256: item.sha256 || '' }))
        invalidatePublishOptions()
        message.success(workflow ? `${item.version} 已标记已审，可以点击“AI 发布”或“管理器发布”`
          : `${item.name} 已登记工作流并标记已审，可以点击“AI 发布”或“管理器发布”`)
      } else if (action === 'publish-manager') {
        if (!managerSupported) throw new Error('当前版本尚未支持管理器浏览器发布，请更新后再试。')
        const targetAccount = managerTargetAccount(item, publishAccounts[item.id] || '')
        if (!targetAccount) throw new Error('请先填写本版发布账号')
        // The backend verifies the target account immediately before upload and submit. A prior
        // Chrome launch result is only a convenience for logging in and must not become a stale gate.
        onStarted(await api<AiTask>(`${path}/publish-manager`, 'POST', { sha256: item.sha256, account: targetAccount }))
        invalidatePublishOptions()
        message.success(`${item.version} 管理器发布已开始：缺文案会自动补齐，随后自动准备并自动点击发布一次`)
      } else {
        if (coverSource === 'douyin_recommended' && !(await loadAiSettings()).coverSourceSelectionSupported) {
          throw new Error('当前版本尚未支持抖音推荐封面，请更新后再发布。')
        }
        onStarted(await api<AiTask>(`${path}/publish`, 'POST', { sha256: item.sha256, coverSource, account: publishAccounts[item.id] || '' }))
        invalidatePublishOptions()
        message.success(`${item.version} AI 发布任务已启动`)
      }
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }
  async function remove(item: FileRef) {
    const restorePreviews = releaseFinalPreviews()
    setBusy(`${item.id}-delete`); setError('')
    try {
      const updated = await api<Detail>(`/projects/${detail.projectId}/episodes/${detail.episode}/videos/${item.id}`, 'DELETE')
      onReviewed(updated)
      invalidatePublishOptions()
      onFinalSelectionChange(item.id, false)
      onDeleted?.()
      if (updated.deletion?.cleanupError || updated.deletion?.receiptError) {
        message.warning(`${item.name} 已删除，但关联记录或回执写入不完整，请查看删除结果`)
      } else {
        message.success(`${item.name} 已删除，相关记录已同步清理`)
      }
    } catch (e) { restorePreviews(); setError(`${item.name}：${errorText(e)}`) } finally { setBusy('') }
  }
  function latestPublishTask(version: string, account = '') {
    const target = managerAccountKey(account)
    return tasks
      .filter(task => task.target === 'publish' && task.projectId === detail.projectId
        && task.episode === detail.episode && task.version === version
        && (target ? managerAccountKey(task.managerTargetAccount || task.publishQueue?.account || '') === target
          : !task.managerTargetAccount))
      .sort((left, right) => String(right.createdAt || '').localeCompare(String(left.createdAt || '')))[0]
  }
  async function openManualPublication(item: FileRef, task: AiTask) {
    setMarkError('')
    markForm.resetFields()
    setMarkTarget({ task, item })
    try {
      // The endpoint pins task.updatedAt; refresh once so a finished verification is not stale.
      const latest = (await loadTasks()).find(value => value.id === task.id)
      if (latest) setMarkTarget({ task: latest, item })
    } catch { /* Keep the snapshot; the backend still validates freshness. */ }
  }
  async function markPublished() {
    if (!markTarget) return
    setBusy(`${markTarget.item.id}-mark`); setMarkError('')
    try {
      const values = await markForm.validateFields()
      await api<AiTask>(`/ai/tasks/${markTarget.task.id}/mark-published`, 'POST', {
        version: markTarget.task.version,
        expectedUpdatedAt: markTarget.task.updatedAt || markTarget.task.createdAt,
        url: values.url || '', note: values.note || '',
      })
      invalidatePublishOptions()
      setMarkTarget(null)
      onPublicationConfirmed?.()
      message.success('已登记为已发布，后续发布任务可继续')
    } catch (e) { setMarkError(errorText(e)) } finally { setBusy('') }
  }
  /** Void a pending publication record after the user deleted the work on the platform; frees the account for a fresh publish. */
  async function discardPublication(item: FileRef, taskId: string) {
    if (!taskId) { message.error('这条记录缺少关联任务，无法作废'); return }
    setBusy(`${item.id}-discard-${taskId}`)
    try {
      // The endpoint pins task.updatedAt; refresh once so a finished verification is not stale.
      const latest = (await loadTasks()).find(value => value.id === taskId)
      const task = latest || tasks.find(value => value.id === taskId)
      if (!task) { message.error('未找到记录关联的发布任务，请刷新后重试'); return }
      await api<AiTask>(`/ai/tasks/${task.id}/discard-publication`, 'POST', {
        version: task.version,
        expectedUpdatedAt: task.updatedAt || task.createdAt, note: '',
      })
      invalidatePublishOptions()
      onPublicationConfirmed?.()
      message.success('已作废发布记录，该账号现在可以重新发布本版成片')
    } catch (e) { message.error(errorText(e)) } finally { setBusy('') }
  }
  async function openFinalsFolder() {
    if (!finalsFolder) return
    const opened = await revealPath(finalsFolder.first.absolutePath)
    if (!opened) message.error(`无法打开成片文件夹，请确认目录仍在本地：${finalsFolder.folder}`)
  }
  if (!finals.length) return <Empty className="dm-finals-empty" description="本地没有可播放的成片；已发布后清理的成片请查看工作流记录" />
  return <div className="dm-finals-pane">
    {backendPending && <Alert type="warning" showIcon title="成片审看暂不可用" description="管理器尚未启用成片审看功能。请更新到最新版本，等活动任务结束后点击右上角“刷新”即可使用。" />}
    <Alert type="info" showIcon title="人工审看后即可发布" description="看完成片后点击“标记已审”，选择发布封面，再一键“AI 发布”。人工审看可放行 AI 质检阻断，无需再次确认；质检意见仍会保留。重新导出或更换成片后需要重新审看。外部导入、没有工作流的成片也可以直接标记已审，管理器会自动登记本版工作流记录后发布。" />
    <div className="dm-inline"><strong>发布封面</strong><Select aria-label="发布封面来源" value={coverSource} onChange={setCoverSource} disabled={activeTask || !!busy} style={{ width: 340 }}
      options={coverSourceOptions.map(option => ({ ...option, disabled: option.value === 'douyin_recommended' && !coverSourceSupported }))} /></div>
    <p className="dm-muted">{coverSource === 'douyin_recommended' ? '发布时选择抖音 AI 智能推荐的第一张图，分别保存为横版和竖版封面；无需生成本地封面。推荐不可用时保留现场并提示。' : '复用本地横、竖封面，缺失时由 AI 自动补齐。'}{!coverSourceSupported && ' 抖音推荐首图选项将在更新到最新版本后可用。'}</p>
    <div className="dm-inline"><strong>视频号发布</strong>
      <AutoComplete aria-label="视频号账号" style={{ width: 240 }} value={tencentAccountDraft}
        options={[...new Set([tencentStatus?.suggestedAccount || 'wechat_channels', tencentRecord?.account || ''].filter(Boolean))]
          .map(value => ({ value }))}
        onChange={setTencentAccountDraft} placeholder="视频号账号名" maxLength={80}
        disabled={activeTask || !!busy || publishingTencent} filterOption />
      <Checkbox checked={tencentDraft} disabled={activeTask || !!busy || publishingTencent}
        onChange={event => setTencentDraft(event.target.checked)}>存草稿（不自动发表）</Checkbox>
      <Checkbox checked={tencentHeaded} disabled={activeTask || !!busy || publishingTencent}
        onChange={event => setTencentHeaded(event.target.checked)}>显示浏览器窗口</Checkbox>
    </div>
    <p className="dm-muted">工作流未填写标题或简介时，发布时按合集/剧名、本集标题和剧本自动生成并写入工作流，不再阻塞发布；已有文案不会被覆盖。</p>
    {managerSupported && <Alert type="info" showIcon title="管理器发布通道"
      description={`使用管理器专用 Chrome 上传成片、填写文案，并固定采用抖音 AI 智能推荐的第一张图设置横、竖封面；缺文案时会自动补齐，准备完成后自动点击发布一次并核验。${managerIdentitySupported ? ' 可先按目标账号打开专用 Chrome；发布前会再次核对当前账号，登录失效或账号不一致会在上传前保留任务现场。' : channel?.running ? ' 专用 Chrome 已在运行，请在发布前人工核对当前账号。' : ' 首次准备时会自动打开专用 Chrome。'}`} />}
    {tencentStatus && !tencentStatus.sauReady && <Alert type="warning" showIcon title="视频号发布通道未就绪"
      description="未找到视频号发布工具，请先在 AI 设置中完成发布工具配置。" />}
    {tencentStatus?.sauReady && tencentStatus.cookieValid === false && <Alert type="error" showIcon title="视频号登录已失效"
      description="请打开视频号登录并用手机微信扫码；登录成功后即可发布，发布页将自动检测登录状态。"
      action={<Button size="small" loading={busy === 'tencent-login'} onClick={() => void startTencentLogin()}>打开视频号登录</Button>} />}
    {tencentStatus?.loginRunning && <Alert type="info" showIcon title="等待视频号扫码登录"
      description="已在浏览器打开视频号登录页，扫码成功后本页会自动检测；若窗口被关闭请重新点击登录。" />}
    {publishingTencent && <Alert type="info" showIcon title="正在发布到视频号"
      description={`视频号发布工具正在上传并提交（账号 ${tencentRecord?.account || tencentAccount()}，${tencentHeaded ? '可见浏览器窗口操作中' : '无头模式后台运行'}），完成后自动刷新结果；请勿关闭管理器。`} />}
    {tencentRecord?.status === 'draft_saved' && <Alert type="success" showIcon title="已保存视频号草稿"
      description={`账号 ${tencentRecord.account || ''}；请在视频号后台（内容管理 → 草稿箱）核对后手动发表，或取消勾选存草稿后重新发布。`} />}
    {tencentRecord?.status === 'failed' && <Alert type="error" showIcon title="视频号发布失败"
      description={tencentRecord.lastError || '请查看视频号发布回执与日志。'} closable />}
    {error && <Alert type="error" showIcon closable title="操作未完成" description={error} onClose={() => setError('')} />}
    <div className="dm-inline dm-final-select-all">
      <Checkbox checked={allFinalsSelected} indeterminate={someFinalsSelected} disabled={selectionDisabled}
        onChange={event => onSelectAllFinals(event.target.checked)}>全选本集成片</Checkbox>
      <span className="dm-final-batch-count">本集已选 {selectedFinals.length} / {finals.length} 个</span>
      {desktop && finalsFolder && <Button className="dm-final-open-folder" size="small" icon={<FolderOpen size={15} />}
        title={`在文件管理器中打开 ${finalsFolder.folder}`} aria-label="打开成片文件夹"
        onClick={() => void openFinalsFolder()}>打开成片文件夹</Button>}
    </div>
    <div className="dm-finals">{finals.map(item => {
      const workflow = detail.workflows.find(value => value.finalFileId === item.id)
      const reviewed = workflow?.reviewState === 'approved'
      const imported = !workflow
      const versionTaken = imported && detail.workflows.some(value => value.version === item.version)
      const needsAccount = !imported && reviewed && !workflow?.publishingAccount
      const douyinMode = douyinChannel(item)
      const reason = backendPending ? '更新到最新版本后可标记已审。' : versionTaken ? '本版已有工作流记录，但未登记本成片；请核对文件版本后重试。' : workflow?.reviewReason || ''
      const managerPublishAvailable = workflow?.managerPublishAvailable ?? !reason
      const targetAccount = managerTargetAccount(item, publishAccounts[item.id] || '')
      const managerChannel = channelForAccount(targetAccount)
      const managerIdentity = managerChannel?.identityStatus
      const managerAccountBlocked = managerMultiAccountSupported
        && managerPublicationBlocksAccount(workflow?.managerPublications, targetAccount, registeredManagerProfiles)
      const managerBlocked = !targetAccount || !managerPublishAvailable || managerAccountBlocked
      const qualityReason = workflow?.qualityHold?.active ? workflow.qualityHold.reason || '请查看质检记录' : workflow?.status === 'needs_revision' ? 'AI 建议修订本版成片' : ''
      const disabled = activeTask || !!busy || !!reason || (!imported && (!workflow?.workflowSha256 || !item.sha256))
      const managerDisabled = managerMultiAccountSupported
        ? activeTask || !!busy || backendPending || !reviewed || !workflow?.workflowSha256 || !item.sha256 || managerBlocked
        : disabled || !reviewed || managerBlocked
      const managerAccountEditable = managerMultiAccountSupported && managerSupported && !!workflow && reviewed && managerPublishAvailable && !backendPending
      const publication = workflow?.publication
      // A submitted edition stays in review on the platform after the publish task ends; the
      // manual confirmation is the only way to record the real final result for that version.
      const awaitingReview = ['submitted', 'needs_check', 'reviewing'].includes(publication?.status || '')
      const markTask = awaitingReview ? latestPublishTask(item.version) : undefined
      const canMarkPublished = !!markTask && !isActive(markTask.status) && !markTask.manualPublication
        && !markTask.sessionCleanup && !activeTask && !busy
      const secondaryManagerTasks = (workflow?.managerPublications || []).map(record => ({ record,
        task: record.taskId ? tasks.find(value => value.id === record.taskId) : latestPublishTask(item.version, record.account) }))
        .filter(value => managerPublicationAwaitingReview(value.record.status) && !!value.task && value.task.id !== markTask?.id)
      return <div className="dm-final-card" key={item.id}>
        <Checkbox className="dm-final-select" aria-label={`选择成片 ${item.name}`} checked={selectedFinalIds.includes(item.id)}
          disabled={selectionDisabled} onChange={event => onFinalSelectionChange(item.id, event.target.checked)}>
          {item.version} · {formatBytes(item.size)}
        </Checkbox>
        <h3 title={item.name}>{item.name}</h3>
        <div className="dm-final-status"><Tag>{item.version}</Tag><Tag color={reviewed ? 'success' : 'default'}>{reviewed ? '已审看' : workflow?.reviewState === 'stale' ? '成片已变化，待重新审看' : '待审看'}</Tag></div>
        {qualityReason && <Alert type="warning" showIcon title={reviewed ? '人工已放行，质检意见已保留' : '质检提示，可人工审看后放行'} description={qualityReason} />}
        {managerSupported && <div className="dm-final-channel"><strong>抖音发布渠道</strong>
          <Segmented size="small" value={douyinMode} disabled={activeTask || !!busy}
            options={[{ label: '管理器', value: 'manager' }, { label: 'AI 执行器', value: 'ai' }]}
            onChange={value => setDouyinChannels(current => ({ ...current, [item.id]: value as DouyinChannel }))} />
        </div>}
        <div className="dm-final-actions">
          <Button size="small" icon={<CheckCheck size={15} />} disabled={disabled || reviewed} loading={busy === `${item.id}-review`} onClick={() => void act(item, 'review')}>{reviewed ? '已标记已审' : '标记已审'}</Button>
          {douyinMode === 'manager'
            ? <Button size="small" type="primary" icon={<Chrome size={15} />} disabled={managerDisabled} loading={busy === `${item.id}-publish-manager`} onClick={() => void act(item, 'publish-manager')}>管理器发布</Button>
            : <Button size="small" type="primary" icon={<Bot size={15} />} disabled={disabled || !reviewed} loading={busy === `${item.id}-publish`} onClick={() => void act(item, 'publish')}>AI 发布</Button>}
          {(() => {
            const cardTencent = workflow?.channels?.tencent
            const tencentDisabled = backendPending || activeTask || !!busy || workflow?.reviewState !== 'approved'
              || cardTencent?.status === 'publishing' || cardTencent?.status === 'published'
            return <Button size="small" icon={<Tv size={15} />} disabled={tencentDisabled}
              loading={busy === `${item.id}-tencent` || cardTencent?.status === 'publishing'}
              onClick={() => void actTencent(item)}>视频号发布</Button>
          })()}
          {markTask && canMarkPublished && <Button size="small" icon={<Check size={15} />} disabled={!!busy || activeTask}
            loading={busy === `${item.id}-mark`} onClick={() => void openManualPublication(item, markTask)}>标记已发布</Button>}
          {markTask && awaitingReview && !isActive(markTask.status) && !markTask.sessionCleanup && !markTask.manualPublication &&
            <Popconfirm title="作废这条发布记录？" description="仅当这版作品已在平台删除、或确认未实际发布成功时使用；作废后可对同一账号重新发布本版成片。原发布回执会保留。"
              okText="作废记录" cancelText="取消" okButtonProps={{ danger: true }}
              disabled={!!busy || activeTask} onConfirm={() => void discardPublication(item, markTask.id)}>
              <Button size="small" danger disabled={!!busy || activeTask}
                loading={busy === `${item.id}-discard-${markTask.id}`}>作废记录</Button>
            </Popconfirm>}
          <Popconfirm title="强制删除这版成片？" description="将永久删除成片文件及其工作流记录；已审核、已发布、待核对或已替代版本也会删除，平台已发布作品不受影响。" okText="强制删除" cancelText="取消" okButtonProps={{ danger: true }} disabled={activeTask || !!busy} onConfirm={() => void remove(item)}>
            <Button size="small" danger icon={<Trash2 size={15} />} disabled={activeTask || !!busy} loading={busy === `${item.id}-delete`}>删除成片</Button>
          </Popconfirm>
        </div>
        {douyinMode === 'ai' && needsAccount && <div className="dm-final-field">
          <strong>发布账号</strong>
          <div className="dm-inline"><AutoComplete aria-label={`${item.version} 发布账号`} style={{ width: 340 }}
          value={publishAccounts[item.id] || ''} options={knownAccounts.map(account => ({ value: account }))} maxLength={80}
          placeholder="发布账号（工作流尚未确定，必填）" filterOption
          onChange={value => setPublishAccounts(current => ({ ...current, [item.id]: value }))} /></div>
        </div>}
        {douyinMode === 'ai' && !needsAccount && workflow?.publishingAccount && <p className="dm-muted">发布账号：{workflow.publishingAccount}</p>}
        {douyinMode === 'manager' && managerSupported && reviewed && <div className="dm-final-field">
          <strong>管理器目标账号</strong>
          <div className="dm-inline">{managerAccountEditable
            ? managerDirectoryEnabled
              ? <Select aria-label={`${item.version} 管理器发布账号`} style={{ width: 340 }} showSearch optionFilterProp="label"
                value={targetAccount || undefined} placeholder="选择已登记的管理器账号"
                options={managerAccountOptions(registeredManagerProfiles, managerAccount(item, publishAccounts[item.id] || '')).map(profile => ({
                  value: profile.account, label: managerAccountLabel(profile), title: profile.account,
                  disabled: managerPublicationBlocksAccount(workflow?.managerPublications, profile.account, registeredManagerProfiles),
                }))}
                onChange={value => setManagerTargetAccounts(current => ({ ...current, [item.id]: value }))} />
              : <AutoComplete aria-label={`${item.version} 管理器发布账号`} style={{ width: 340 }}
                value={managerTargetAccounts[item.id] ?? targetAccount}
                options={knownAccounts.map(account => ({ value: account }))} maxLength={80}
                placeholder="管理器发布账号（可与工作流账号不同）" filterOption
                onChange={value => setManagerTargetAccounts(current => ({ ...current, [item.id]: value }))} />
            : <span>{targetAccount || '请选择管理器发布账号'}</span>}
          {managerDirectoryEnabled && managerAccountSettingsAction && <Button size="small" onClick={managerAccountSettingsAction}>管理器账号</Button>}
          {managerIdentitySupported && <Button size="small" icon={<Chrome size={14} />} disabled={!targetAccount || !!busy}
            loading={channelBusy === managerAccountKey(targetAccount)} onClick={() => void launchChannel(targetAccount)}>
            {managerIdentity === 'verified' ? '重新核对账号' : '打开并核对账号'}
          </Button>}
          {managerIdentitySupported && managerIdentity === 'verified' && <Tag color="success">已核对：{managerChannel?.observedAccount || targetAccount}</Tag>}
          {managerIdentitySupported && managerIdentity === 'mismatch' && <Tag color="error">当前：{managerChannel?.observedAccount || '未知'}，需要：{targetAccount}</Tag>}
          {managerIdentitySupported && managerIdentity === 'unverified' && <Tag color="warning">未确认当前登录账号</Tag>}
          {managerIdentitySupported && managerChannel?.message && <span className="dm-muted">{managerChannel.message}</span>}
          {managerAccountBlocked && <Tag color="error">这个账号已有发布或待核对记录，请选择其他账号</Tag>}
          {managerMultiAccountSupported && workflow?.managerPublishAvailable === false && <Tag color="warning">本版成片暂不可使用管理器发布</Tag>}
          {!managerIdentitySupported && <span className="dm-muted">发布前请在专用 Chrome 中人工核对当前账号</span>}
          </div>
        </div>}
        {douyinMode === 'manager' && managerSupported && managerMultiAccountSupported && workflow?.managerPublications?.length ? <div className="dm-final-field">
          <strong>管理器发布记录</strong>
          <div className="dm-inline">{workflow.managerPublications.map((record, index) => {
            const discardable = ['publishing', 'submitted', 'needs_check', 'reviewing'].includes(managerPublicationStatusKey(record.status))
            return <span className="dm-inline" key={`${record.account}-${record.status}-${record.taskId || index}`}>
              <Tag>{record.account || '未知账号'} · {managerPublicationStatusLabel(record.status)}</Tag>
              {discardable && record.taskId && <Popconfirm title={`作废「${record.account || '未知账号'}」的发布记录？`}
                description="仅当这条作品已在平台删除、或确认未实际发布成功时使用；作废后该账号可重新发布本版成片。原发布回执会保留。"
                okText="作废记录" cancelText="取消" okButtonProps={{ danger: true }}
                disabled={!!busy || activeTask} onConfirm={() => void discardPublication(item, record.taskId as string)}>
                <Button size="small" danger type="text" disabled={!!busy || activeTask}
                  loading={busy === `${item.id}-discard-${record.taskId}`}>作废记录</Button>
              </Popconfirm>}
            </span>
          })}</div>
        </div> : null}
        {douyinMode === 'manager' && managerSupported && managerMultiAccountSupported && secondaryManagerTasks.map(({ record, task }) => task && <Button key={`${item.id}-${record.account}-${task.id}`} size="small" icon={<Check size={14} />}
          disabled={!!busy || activeTask || isActive(task.status) || !!task.manualPublication || !!task.sessionCleanup}
          onClick={() => void openManualPublication(item, task)}>标记已发布（{record.account || '未知账号'}）</Button>)}
        {reviewed && workflow.humanReview?.reviewedAt && <p className="dm-muted">审看时间：{new Date(workflow.humanReview.reviewedAt).toLocaleString('zh-CN')}</p>}
        {publication?.confirmedAt && <p className="dm-muted">人工确认发布时间：{new Date(publication.confirmedAt).toLocaleString('zh-CN')}{publication.url && <> · <a href={publication.url} target="_blank" rel="noreferrer">查看作品</a></>}</p>}
        {reason && !(managerMultiAccountSupported && managerPublishAvailable && workflow?.managerPublications?.length)
          && <p className="dm-muted">{reason}</p>}
        {imported && !backendPending && <p className="dm-muted">外部导入的成片：点击“标记已审”后，管理器会登记本版工作流记录{item.version.startsWith('v') ? '' : '并自动分配版本'}，审看后即可发布。</p>}
        <LazyVideo controls preload="metadata" src={item.url || undefined} />
        {activeTask && <p className="dm-muted">本集有任务运行或待核对，请先处理原任务。</p>}
      </div>
    })}</div>
    <Modal title="标记已发布" open={!!markTarget} onCancel={() => { if (!busy) setMarkTarget(null) }}
      onOk={() => void markPublished()} okText="确认已发布" cancelText="取消" confirmLoading={!!busy}>
      {markTarget && <p><strong>{detail.projectName} · {detail.episode} · {markTarget.task.version}</strong>{(markTarget.task.managerTargetAccount || markTarget.task.publishQueue?.account) && ` · 账号：${markTarget.task.managerTargetAccount || markTarget.task.publishQueue?.account}`}</p>}
      <p>仅在你已到抖音创作者中心确认这版作品真实发布后登记；平台仍在审核中时请不要提前标记。登记后本版工作流变为已发布，发布队列释放。</p>
      <Form form={markForm} layout="vertical">
        <Form.Item name="url" label="作品链接（可选）"><Input placeholder="可粘贴已发布作品的链接，也可留空" maxLength={2048} /></Form.Item>
        <Form.Item name="note" label="备注（可选）"><Input.TextArea placeholder="例如：已在抖音创作者中心确认发布成功" maxLength={2000} rows={2} /></Form.Item>
      </Form>
      {markError && <Alert showIcon type="error" title={markError} />}
    </Modal>
  </div>
}
