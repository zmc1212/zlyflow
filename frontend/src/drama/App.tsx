import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { Alert, Button, Input, Modal, Spin, Tabs, Tag, message } from 'antd'
import { ArrowLeft, BookOpen, Bot, CalendarClock, Clapperboard, Download, FileText, Film, Folder, FolderOpen, Library, PenLine, Plus, Search } from 'lucide-react'
import { setVisibleInterval } from '../visibleInterval'
import { isDesktopRuntime, pickDirectory, revealPath } from '../standalone/desktop'
import { api, errorText, isActive, loadEpisode, loadProject, loadTasks, loadWorkspace, loadWorkspaceStorage, statusText, type AiTask, type BatchEpisodeDeletion, type BrowserAccount, type BrowserAccountEnrollment, type BrowserAccountsResponse, type Detail, type EpisodeDeletion, type FileRef, type FinalSelectionTarget, type Project, type ProjectDeletion, type ProjectDetail, type ProjectFinalDeletionResult, type ProjectRename, type Selection } from './api'
import Documents from './Documents'
import Finals, { finalSelectionTarget, reconcileDeletedFinalTargets, reconcileSelectedFinalTargets, toggleFinalSelectionTarget } from './Finals'
import FinalBatchDelete from './FinalBatchDelete'
import Images from './Images'
import PhotoPost from './PhotoPost'
import ProjectGrid, { type LibraryStorage } from './ProjectGrid'
import Topbar from './Topbar'
import ProjectCoverModal from './ProjectCoverModal'
import ProjectDeleteModal from './ProjectDeleteModal'
import ProjectRenameModal from './ProjectRenameModal'
import CollectionCopyModal from './CollectionCopyModal'
import CopyTextButton from './CopyTextButton'
import Shots from './Shots'
import { AiSettingsModal, Tasks, WorkflowDrawer } from './Automation'
import ShotRevisionModal from './ShotRevisionModal'
import DownloadVideosModal from './DownloadVideosModal'
import { PublishScheduleDrawer } from './PublicationSchedules'
import EpisodeList, { neighborEpisode } from './EpisodeList'
import ManagerAccounts from './ManagerAccounts'
import { invalidateCache } from './requestCache'
import { useAsyncAction } from './useAsyncAction'

// The local editor and the edit-project list are their own heavy module tree (smart-edit);
// load them only when their route or view is actually opened.
const EditorPage = lazy(() => import('../standalone/EditorPage'))
const ProjectListPage = lazy(() => import('../standalone/ProjectListPage'))

// Survive editor route unmounts; each workspace, project and search keeps its own position.
const episodeListScrollPositions = new Map<string, number>()

function LibraryApp() {
  const navigate = useNavigate(), location = useLocation()
  const [params, setParams] = useSearchParams()
  const projectId = params.get('project') || '', episodeId = params.get('episode') || '', view = params.get('view') || 'library'
  const [workspace, setWorkspace] = useState('')
  const [projects, setProjects] = useState<Project[]>([])
  const [storage, setStorage] = useState<LibraryStorage>({ loading: false, unavailable: false, projects: [], failures: [] })
  const storageRequest = useRef(0)
  const projectRequest = useRef(0)
  const [project, setProject] = useState<ProjectDetail | null>(null)
  const [detail, setDetail] = useState<Detail | null>(null)
  const [tasks, setTasks] = useState<AiTask[]>([])
  const [search, setSearch] = useState('')
  const [episodeSearch, setEpisodeSearch] = useState('')
  const [tab, setTab] = useState(params.get('shot') ? 'shots' : 'script')
  const [error, setError] = useState('')
  const [warning, setWarning] = useState('')
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [workspaceOpen, setWorkspaceOpen] = useState(false)
  const [workspaceInput, setWorkspaceInput] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [newName, setNewName] = useState('')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [managerAccountsOpen, setManagerAccountsOpen] = useState(false)
  const [managerAccounts, setManagerAccounts] = useState<BrowserAccount[] | undefined>(undefined)
  const [managerLegacyAvailable, setManagerLegacyAvailable] = useState(false)
  const [managerAccountPending, setManagerAccountPending] = useState<BrowserAccountEnrollment | null>(null)
  const [workflowOpen, setWorkflowOpen] = useState(false)
  const [scheduleEpisodes, setScheduleEpisodes] = useState<string[] | null>(null)
  const [selectedEpisodes, setSelectedEpisodes] = useState<string[]>([])
  const [revisionFile, setRevisionFile] = useState<FileRef | null>(null)
  const [downloadScope, setDownloadScope] = useState<{ file?: FileRef } | null>(null)
  const [deleteTarget, setDeleteTarget] = useState('')
  const [deleteConfirm, setDeleteConfirm] = useState('')
  const { busy, run: runPanelAction } = useAsyncAction()
  const { busy: deleteBusy, run: runDeleteAction } = useAsyncAction()
  const [batchDeleteTargets, setBatchDeleteTargets] = useState<string[]>([])
  const [batchDeleteConfirm, setBatchDeleteConfirm] = useState('')
  const { busy: batchDeleteBusy, run: runBatchDeleteAction } = useAsyncAction()
  const [selectedFinalTargets, setSelectedFinalTargets] = useState<FinalSelectionTarget[]>([])
  const [projectCoverTarget, setProjectCoverTarget] = useState<Project | null>(null)
  const [projectRenameTarget, setProjectRenameTarget] = useState<Project | null>(null)
  const [projectDeleteTarget, setProjectDeleteTarget] = useState<Project | null>(null)
  const [collectionCopyTarget, setCollectionCopyTarget] = useState<{ id: string; name: string } | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)
  const episodeListRef = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const list = episodeListRef.current
    // Wait for the matching project's rows before restoring, so an empty list cannot clamp to zero.
    if (!list || project?.id !== projectId) return
    const key = JSON.stringify([workspace, projectId, episodeSearch])
    list.scrollTop = episodeListScrollPositions.get(key) ?? 0
    const rememberScroll = () => { episodeListScrollPositions.set(key, list.scrollTop) }
    list.addEventListener('scroll', rememberScroll, { passive: true })
    return () => { list.removeEventListener('scroll', rememberScroll) }
  }, [workspace, projectId, episodeSearch, project, view])
  // Every task mutation goes through the runner's _save, which bumps updatedAt; keeping
  // the previous array on unchanged polls avoids re-rendering the whole app tree.
  const reloadTasks = useCallback(() => {
    loadTasks().then(next => setTasks(current => (
      current.length === next.length && current.every((task, index) => task.id === next[index].id && task.updatedAt === next[index].updatedAt)
    ) ? current : next)).catch(() => {})
  }, [])
  const openManagerAccounts = useCallback(() => setManagerAccountsOpen(true), [])
  const reloadManagerAccounts = useCallback(async () => {
    try {
      const result = await api<BrowserAccountsResponse>('/ai/browser-accounts')
      setManagerAccounts(result.accounts || [])
      setManagerLegacyAvailable(result.legacyAvailable === true)
      setManagerAccountPending(result.pending || null)
    } catch { /* Older backends do not expose account settings yet. */ }
  }, [])
  const reloadStorage = useCallback(async () => {
    const request = ++storageRequest.current
    setStorage(current => ({ ...current, loading: true, unavailable: false, failures: [] }))
    try {
      const data = await loadWorkspaceStorage()
      if (request !== storageRequest.current) return
      setStorage({ loading: false, unavailable: false, projects: data.projects || [], failures: (data.failures || []).map(item => item.projectId) })
    } catch {
      if (request !== storageRequest.current) return
      setStorage({ loading: false, unavailable: true, projects: [], failures: [] })
    }
  }, [])
  // 剧目详情读取与 reloadStorage 相同的 request 序号防护：快速切换剧目或回调刷新时，
  // 只有最新一次请求允许写入 project，旧响应与旧错误一律丢弃。
  const reloadProject = useCallback(async (id: string, onError: (error: unknown) => void) => {
    const request = ++projectRequest.current
    try {
      const data = await loadProject(id)
      if (request !== projectRequest.current) return
      setProject(data)
    } catch (e) {
      if (request !== projectRequest.current) return
      onError(e)
    }
  }, [])
  const reload = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const data = await loadWorkspace()
      setWorkspace(data.workspace); setWorkspaceInput(data.workspace); setProjects(data.projects); setWarning(data.warning || '')
      void reloadStorage()
    } catch (e) { setError(errorText(e)) } finally { setLoading(false) }
  }, [reloadStorage])
  useEffect(() => { void reload(); reloadTasks(); void reloadManagerAccounts(); return setVisibleInterval(reloadTasks, 5000) }, [reload, reloadTasks, reloadManagerAccounts])
  useEffect(() => { setSelectedEpisodes([]); setScheduleEpisodes(null); setBatchDeleteTargets([]); setBatchDeleteConfirm(''); setSelectedFinalTargets([]) }, [projectId])
  useEffect(() => {
    setProject(null); setEpisodeSearch('')
  }, [projectId])
  useEffect(() => {
    if (projectId) void reloadProject(projectId, e => setError(errorText(e)))
  }, [projectId, refreshKey, reloadProject])
  useEffect(() => {
    setDetail(null); setError('')
  }, [projectId, episodeId])
  useEffect(() => {
    let active = true
    setError('')
    if (projectId && episodeId) {
      setDetailLoading(true)
      loadEpisode(projectId, episodeId).then(data => { if (active) setDetail(data) }).catch(e => { if (active) setError(errorText(e)) }).finally(() => { if (active) setDetailLoading(false) })
    }
    return () => { active = false }
  }, [projectId, episodeId, refreshKey])
  useEffect(() => {
    if (!detail) return
    setSelectedFinalTargets(current => {
      const next = reconcileSelectedFinalTargets(current, detail)
      return next.length === current.length && next.every((item, index) => item === current[index]) ? current : next
    })
  }, [detail])
  // 方向键在剧目内切换上一集/下一集；输入框、播放器、页签和各类弹层聚焦时不劫持按键。
  useEffect(() => {
    const episodes = view === 'library' && projectId && episodeId ? project?.episodes : null
    if (!episodes) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
      if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || event.defaultPrevented) return
      const target = event.target instanceof HTMLElement ? event.target : null
      if (!target || target.closest('input, textarea, select, video, audio, [contenteditable], [role="tablist"], [role="radio"], [role="slider"], [role="spinbutton"]') || target.isContentEditable) return
      if (target.closest('.ant-modal-root, .ant-drawer, .ant-popover, .ant-dropdown, .ant-select-dropdown, .ant-picker-dropdown, .ant-cascader-dropdown, .ant-image-preview-root')) return
      // 右键或点击菜单开着时焦点常留在页面上，存在可见浮层就不切换。
      if ([...document.querySelectorAll('.ant-dropdown, .ant-select-dropdown, .ant-picker-dropdown, .ant-popover')].some(el => (el as HTMLElement).offsetParent !== null)) return
      const next = neighborEpisode(episodes, episodeId, event.key === 'ArrowRight' ? 1 : -1)
      if (!next) return
      event.preventDefault()
      goEpisode(next)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [view, projectId, episodeId, project])
  // 切集后让侧栏列表里的当前集保持可见。
  useEffect(() => {
    if (view !== 'library' || !episodeId || !project) return
    episodeListRef.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: 'nearest' })
  }, [view, episodeId, project])
  function goProject(id: string) { setParams({ project: id }); setTab('script') }
  function goEpisode(id: string) { setParams({ project: projectId, episode: id }); setTab('script') }
  function changeWorkspace() {
    return runPanelAction(async () => { await api('/workspace', 'PUT', { path: workspaceInput }); setWorkspaceOpen(false); setParams({}); await reload() })
  }
  async function chooseDirectory() {
    const path = await pickDirectory('选择本地漫剧工作区')
    if (path) setWorkspaceInput(path)
  }
  function createDrama() {
    return runPanelAction(async () => {
      const data = await api<{ projects: Project[] }>('/projects', 'POST', { name: newName })
      setProjects(data.projects); setCreateOpen(false); setNewName('')
      void reloadStorage()
      const created = data.projects.find(x => x.name === newName.trim())
      if (created) goProject(created.id)
      message.success('已按工作区标准模板创建剧目')
    })
  }
  function openEpisodeDeletion(id: string) {
    setDeleteConfirm('')
    setDeleteTarget(id)
  }
  function removeEpisode() {
    if (!deleteTarget || !projectId) return
    return runDeleteAction(async () => {
      const result = await api<EpisodeDeletion>(`/projects/${projectId}/episodes/${deleteTarget}?confirm=${encodeURIComponent(deleteConfirm)}`, 'DELETE')
      setProject(result.project)
      setDeleteTarget(''); setDeleteConfirm('')
      if (episodeId === result.deleted) { setDetail(null); setParams({ project: projectId }) }
      else setRefreshKey(key => key + 1)
      void reload()
      message.success(`${result.deleted} 已整集删除`)
      if (result.warning) message.warning(result.warning)
    })
  }
  function openBatchDeletion(ids: string[]) {
    setBatchDeleteConfirm('')
    setBatchDeleteTargets([...ids])
  }
  function removeSelectedEpisodes() {
    const targets = batchDeleteTargets
    if (!targets.length || !projectId) return
    return runBatchDeleteAction(async () => {
      const result = await api<BatchEpisodeDeletion>(`/projects/${projectId}/episodes/delete`, 'POST', { episodes: targets, confirm: batchDeleteConfirm })
      setProject(result.project)
      setBatchDeleteTargets([]); setBatchDeleteConfirm('')
      setSelectedEpisodes(result.failures.map(item => item.episode))
      if (result.deleted.includes(episodeId)) { setDetail(null); setParams({ project: projectId }) }
      else setRefreshKey(key => key + 1)
      void reload()
      if (result.deleted.length) message.success(`已删除 ${result.deleted.length} 集`)
      if (result.failures.length) message.error(`${result.failures.length} 集未删除：${result.failures.map(item => item.episode).join('、')}`)
    })
  }
  function enterEdit() {
    if (!detail) return
    return runPanelAction(async () => {
      const result = await api<{ projectId: string }>(`/projects/${detail.projectId}/episodes/${detail.episode}/edit`, 'POST', { revision: detail.selection.revision })
      navigate(`/projects/${result.projectId}?return=${encodeURIComponent(location.pathname + location.search)}`)
    })
  }
  function revisionStarted(task: AiTask) {
    setRevisionFile(null)
    setTasks(old => [task, ...old.filter(item => item.id !== task.id)])
    setParams({ view: 'tasks', project: task.projectId, episode: task.episode, task: task.id })
    message.success(`${task.shot?.unit || '镜头'} 返修任务已创建`)
  }
  function downloadStarted(task: AiTask) {
    setDownloadScope(null)
    setTasks(old => [task, ...old.filter(item => item.id !== task.id)])
    setParams({ view: 'tasks', project: task.projectId, episode: task.episode, task: task.id })
    message.success('原片下载任务已创建')
  }
  function openTaskShots(task: AiTask) {
    setTab('shots'); setRefreshKey(key => key + 1)
    const source = task.shot || (task.download?.scope === 'file' ? task.download.items[0] : undefined)
    setParams({ project: task.projectId, episode: task.episode, ...(source ? { shot: source.unit, shotVersion: task.target === 'download' ? source.version : task.version } : {}) })
  }
  const filtered = projects.filter(x => x.name.toLowerCase().includes(search.toLowerCase()))
  const activeTasks = tasks.filter(x => isActive(x.status)).length
  // Occupancy comes from the backend verdict, never the raw `held` flag: a failed turn that never
  // clicked publish must not lock this episode's review and publish controls.
  const episodeBusy = tasks.some(task => task.projectId === projectId && task.episode === episodeId && (isActive(task.status) || task.status === 'scheduled_for_publish' || task.publishQueue?.holdsChannel))
  const selectedFinalEpisodes = new Set(selectedFinalTargets.map(item => item.episode))
  const selectedFinalBusy = tasks.some(task => task.projectId === projectId && selectedFinalEpisodes.has(task.episode)
    && (isActive(task.status) || task.status === 'scheduled_for_publish' || task.publishQueue?.holdsChannel))
  const batchDeletePhrase = `删除${batchDeleteTargets.length}集`
  const pendingTasks = tasks.filter(x => (x.pendingRequestCount || 0) > 0)
  const updateSelection = (selection: Selection) => setDetail(old => old ? { ...old, selection } : old)
  function changeFinalSelection(fileId: string, checked: boolean) {
    if (!detail) return
    const item = detail.videos.find(value => value.id === fileId && value.kind === 'final')
    if (!item) return
    const target = finalSelectionTarget(detail, item)
    setSelectedFinalTargets(current => toggleFinalSelectionTarget(current, target, checked))
  }
  function selectAllFinals(checked: boolean) {
    if (!detail) return
    const targets = detail.videos.filter(item => item.kind === 'final').map(item => finalSelectionTarget(detail, item))
    setSelectedFinalTargets(current => {
      const kept = current.filter(item => item.projectId !== detail.projectId || item.episode !== detail.episode)
      return checked ? [...kept, ...targets] : kept
    })
  }
  function projectFinalsDeleted(result: ProjectFinalDeletionResult) {
    setSelectedFinalTargets(current => reconcileDeletedFinalTargets(current, result))
    if (result.deletions.length) setRefreshKey(key => key + 1)
    invalidateCache(`publish-options:${result.projectId}`)
    void reloadProject(projectId, e => message.error(errorText(e)))
    void reloadStorage()
  }
  const scheduledTasks = tasks.filter(task => task.schedule)
  const scheduleCount = scheduledTasks.filter(task => task.status === 'scheduled_for_publish').length
  const storageByProject = new Map(storage.projects.map(item => [item.projectId, item]))
  const title = view === 'schedules' ? '定时发布' : view === 'tasks' ? 'AI 制作任务' : view === 'edits' ? '剪辑工程' : project?.name || '本地项目库'
  const finalProps = detail ? {
    detail, activeTask: episodeBusy, tasks,
    selectedFinalIds: selectedFinalTargets.filter(item => item.projectId === detail.projectId && item.episode === detail.episode).map(item => item.fileId),
    onFinalSelectionChange: changeFinalSelection,
    onSelectAllFinals: selectAllFinals,
    onReviewed: (updated: Detail) => { setDetail(updated); void reloadProject(updated.projectId, e => message.error(errorText(e))) },
    onDeleted: () => { void reloadStorage() },
    onStarted: (task: AiTask) => { setTasks(old => [task, ...old.filter(item => item.id !== task.id)]); setParams({ view: 'tasks', project: task.projectId, episode: task.episode, task: task.id }) },
    onPublicationConfirmed: () => { setRefreshKey(key => key + 1); reloadTasks() },
    onOpenAccounts: openManagerAccounts, managerAccounts,
  } : null
  const scheduleProps = project && scheduleEpisodes ? {
    project, episodes: project.episodes.filter(item => scheduleEpisodes.includes(item.id)), settingsOpen,
    onClose: () => setScheduleEpisodes(null), onSettings: () => setSettingsOpen(true),
    onCreated: (created: AiTask[]) => { setScheduleEpisodes(null); setSelectedEpisodes([]); reloadTasks(); setParams({ view: 'schedules', task: created[0]?.id || '' }) },
    onOpenAccounts: openManagerAccounts, managerAccounts,
  } : null
  return <div className="dm-app"><aside className="dm-sidebar"><div className="dm-brand"><span className="dm-brand-mark"><Clapperboard size={23} /></span><div><strong>漫剧管理</strong><small>本地制作资料库</small></div></div>
    <nav className="dm-nav"><button className={view === 'library' && !projectId ? 'active' : ''} onClick={() => setParams({})}><Library size={18} /><span>项目库</span></button><button className={view === 'edits' ? 'active' : ''} onClick={() => setParams({ view: 'edits' })}><Film size={18} /><span>剪辑工程</span></button><button className={view === 'tasks' ? 'active' : ''} onClick={() => { reloadTasks(); setParams({ view: 'tasks' }) }}><Bot size={18} /><span>AI 制作任务</span>{activeTasks > 0 && <Tag color="processing">{activeTasks}</Tag>}</button><button className={view === 'schedules' ? 'active' : ''} onClick={() => { reloadTasks(); setParams({ view: 'schedules' }) }}><CalendarClock size={18} /><span>定时发布</span>{scheduleCount > 0 && <Tag color="processing">{scheduleCount}</Tag>}</button></nav>
    <div className="dm-sidebar-label">我的剧目 <span>{projects.length}</span></div><div className="dm-project-nav">{projects.map(item => <button key={item.id} className={item.id === projectId ? 'active' : ''} title={item.name} onClick={() => goProject(item.id)}><Folder size={16} /><span>{item.name}</span></button>)}</div>
    <div className="dm-sidebar-bottom"><Button block icon={<FolderOpen size={15} />} onClick={() => setWorkspaceOpen(true)}>切换资料目录</Button><p title={workspace}>{workspace || '尚未选择工作区'}</p></div>
  </aside><div className="dm-main"><Topbar title={title} inLibrary={view === 'library'} hasProject={!!project} projectId={projectId} episodeId={episodeId} onGoLibrary={() => setParams({})} onGoProject={() => setParams({ project: projectId })} onRefresh={() => { void reload(); setRefreshKey(k => k + 1) }} onOpenManagerAccounts={openManagerAccounts} onOpenSettings={() => setSettingsOpen(true)} />
    {error && <Alert type="error" showIcon closable title="读取资料失败" description={error} onClose={() => setError('')} />}
    {warning && <Alert type="warning" showIcon title={warning} />}
    {view !== 'tasks' && pendingTasks.length > 0 && <Alert type="warning" showIcon title={`${pendingTasks.length} 个制作任务正在等待你的授权或回答`} action={<Button onClick={() => setParams({ view: 'tasks' })}>查看待处理请求</Button>} />}
    {view === 'schedules' ? <Tasks schedulesOnly tasks={scheduledTasks} reload={reloadTasks} initialTaskId={params.get('task') || ''} onOpenShots={openTaskShots} onPublicationConfirmed={() => setRefreshKey(key => key + 1)} /> : view === 'tasks' ? <Tasks tasks={tasks} reload={reloadTasks} initialTaskId={params.get('task') || ''} onOpenShots={openTaskShots} onPublicationConfirmed={() => setRefreshKey(key => key + 1)} /> : view === 'edits' ? <Suspense fallback={<div className="dm-loading"><Spin description="正在读取剪辑项目…" /></div>}><div className="dm-edit-list"><ProjectListPage /></div></Suspense>: loading && !projects.length ? <div className="dm-loading"><Spin description="正在读取资料库…" /></div> : !workspace ? <div className="dm-onboarding"><Library size={48} /><h1>让本地漫剧资料，一目了然。</h1><p>连接已有工作区，集中查看剧本、分镜和各版原片。<br />选片、剪辑和 AI 制作，都从这里开始。</p><Button type="primary" size="large" icon={<FolderOpen size={18} />} onClick={() => setWorkspaceOpen(true)}>选择漫剧工作区</Button><small>直接读取现有目录，无需移动或上传文件。</small></div> : !projectId ? <section className="dm-library"><div className="dm-page-heading"><div><h1>本地项目库</h1><p>从剧本到分镜，把每一部故事放在眼前。</p></div><Input aria-label="搜索剧目" prefix={<Search size={16} />} placeholder="搜索剧名" value={search} onChange={e => setSearch(e.target.value)} allowClear /></div>
      <div className="dm-library-meta"><span>{projects.length} 部剧目</span><Button size="small" icon={<Plus size={13} />} onClick={() => setCreateOpen(true)}>新建剧目</Button><span title={workspace}>{workspace}</span></div>
      <ProjectGrid projects={filtered} search={search} storage={storage} storageByProject={storageByProject} onOpen={goProject} onGenerate={setProjectCoverTarget} onCollectionCopy={setCollectionCopyTarget} onRename={setProjectRenameTarget} onDelete={setProjectDeleteTarget} />
    </section> : <div className="dm-project-workspace"><aside className="dm-episodes"><div className="dm-episode-project"><button className="dm-quiet-button" onClick={() => setParams({})}><ArrowLeft size={14} /> 全部剧目</button><h2 title={project?.name}>{project?.name || '正在读取…'}</h2></div>
      <EpisodeList key={projectId} episodes={project?.episodes || []} activeEpisode={episodeId} search={episodeSearch} onSearch={setEpisodeSearch}
        selected={selectedEpisodes} onSelect={setSelectedEpisodes} onOpen={goEpisode} onSchedule={setScheduleEpisodes} onDelete={openEpisodeDeletion} onDeleteSelected={openBatchDeletion} listRef={episodeListRef} /></aside>
      <div className="dm-episode-content">{detailLoading && !detail ? <div className="dm-loading"><Spin description="正在整理本集版本与素材…" /></div> : detail ? <><div className="dm-episode-heading"><div><h1>{detail.episode}</h1><p>{detail.projectName} <span>· {detail.selection.items.length} 个镜头已选片</span></p></div><div className="dm-inline"><Button icon={<CalendarClock size={16} />} onClick={() => setScheduleEpisodes([detail.episode])}>定时发布</Button><Button icon={<Download size={16} />} onClick={() => setDownloadScope({})}>下载片子到本地</Button><Button icon={<Bot size={16} />} onClick={() => setWorkflowOpen(true)}>AI 制作</Button><Button type="primary" loading={busy} disabled={!detail.selection.items.length} icon={<Clapperboard size={16} />} onClick={() => void enterEdit()}>用选片进入剪辑</Button></div></div>
        <FinalBatchDelete key={`${projectId}-${episodeId}`} projectId={projectId} targets={selectedFinalTargets} disabled={selectedFinalBusy}
          onDeleted={projectFinalsDeleted} onClear={() => setSelectedFinalTargets([])} />
        {detail.warnings.length > 0 && <Alert type="warning" showIcon title={`${detail.warnings.length} 条资料读取提示`}
          description={<details className="dm-alert-details"><summary>查看提示详情</summary><ul>{detail.warnings.map((item, index) => <li key={index}>{item}</li>)}</ul></details>} />}
        <Tabs className="dm-stage-tabs" activeKey={tab} onChange={setTab} destroyOnHidden items={[
          { key: 'script', label: '剧本', children: <Documents key={`${detail.episode}-script`} files={detail.documents.filter(x => x.kind === 'script')} /> },
          { key: 'shots', label: <>分镜选片 <span className="dm-count">{detail.videos.filter(x => x.kind === 'video').length}</span></>, children: <Shots key={detail.episode} detail={detail} onChange={updateSelection} onRevise={setRevisionFile} onDownload={file => setDownloadScope({ file })} onDeleted={updated => {
            setDetail(updated)
            void reloadProject(updated.projectId, e => message.error(errorText(e)))
          }} focusUnit={params.get('shot') || ''} focusVersion={params.get('shotVersion') || ''} /> },
          { key: 'prompts', label: '分镜与提示词', children: <Documents key={`${detail.episode}-prompt`} files={detail.documents.filter(x => x.kind === 'prompt' || x.kind === 'storyboard')} /> },
          { key: 'images', label: '图片与封面', children: <Images images={detail.images} detail={detail} onGenerated={updated => {
            setDetail(updated)
            void reloadProject(updated.projectId, e => message.error(errorText(e)))
          }} /> },
          { key: 'photo', label: '图文作品', children: <PhotoPost key={`${detail.projectId}-${detail.episode}`} detail={detail} activeTask={episodeBusy} /> },
          { key: 'finals', label: '成片', children: finalProps && <Finals key={`${detail.projectId}-${detail.episode}`} {...finalProps} /> },
          { key: 'workflow', label: '工作流与记录', children: <><div className="dm-workflow-status">{detail.workflows.map((workflow, index) => <div key={index}><strong>{workflow.version}</strong><Tag>{statusText(workflow.reviewState === 'approved' && ['edited', 'ready_for_review', 'ready_to_publish', 'deferred', 'needs_revision'].includes(workflow.status) ? 'reviewed' : workflow.status)}</Tag>{workflow.qualityHold?.active && <Tag color="warning">{workflow.reviewState === 'approved' ? '人工已放行，保留质检意见' : '质检提示，可人工放行'}：{workflow.qualityHold.reason}</Tag>}{workflow.publishedRetention && <span>发布后本地清理：{statusText(workflow.publishedRetention.status)}</span>}</div>)}</div><Documents files={detail.documents.filter(x => ['post', 'evidence', 'retention'].includes(x.kind))} /></> }
        ]} /></> : project ? <div className="dm-project-intro"><BookOpen size={36} /><div className="dm-project-intro-title"><h1 title={project.name}>{project.name}</h1><CopyTextButton text={project.name} label="剧名" success="已复制剧名" /></div><p className="dm-muted">从左侧选择一集，阅读剧本或开始选片。</p>{project.documents.length > 0 && <Documents files={project.documents} />}<div className="dm-inline"><Button icon={<FileText size={15} />} onClick={() => setCollectionCopyTarget({ id: project.id, name: project.name })}>生成合集描述</Button><Button icon={<PenLine size={15} />} onClick={() => setProjectRenameTarget({ id: project.id, name: project.name, path: project.path, episodeCount: project.episodes.length, cover: null })}>重命名剧目</Button>{isDesktopRuntime() && <Button icon={<FolderOpen size={15} />} onClick={() => void revealPath(project.path)}>打开剧目目录</Button>}</div></div> : <div className="dm-loading"><Spin description="正在读取剧目信息…" /></div>}</div>
    </div>}
  </div>
  <Modal title="选择本地资料目录" open={workspaceOpen} onCancel={() => setWorkspaceOpen(false)} onOk={() => void changeWorkspace()} confirmLoading={busy} okText="连接工作区" cancelText="取消" width={680}><p>选择包含“01_剧集项目”的多剧工作区，或某部剧的独立目录。</p><div className="dm-inline"><Input aria-label="工作区绝对路径" value={workspaceInput} onChange={e => setWorkspaceInput(e.target.value)} placeholder="G:\漫剧工作区" />{isDesktopRuntime() && <Button onClick={() => void chooseDirectory()}>浏览</Button>}</div><p className="dm-muted">扫描只读取文件。选片后才会在对应集数的“06_后期工程/选片”中保存你的选择。</p></Modal>
  {scheduleProps && <PublishScheduleDrawer {...scheduleProps} />}
  <AiSettingsModal open={settingsOpen} onClose={() => setSettingsOpen(false)} onOpenAccounts={openManagerAccounts} />
  <ManagerAccounts open={managerAccountsOpen} onClose={() => setManagerAccountsOpen(false)} accounts={managerAccounts} pending={managerAccountPending}
    legacyAvailable={managerLegacyAvailable} onAccountsChanged={setManagerAccounts} onLegacyAvailableChanged={setManagerLegacyAvailable} onPendingChanged={setManagerAccountPending} />
  <ProjectCoverModal project={projectCoverTarget} open={!!projectCoverTarget}
    onClose={() => setProjectCoverTarget(null)}
    onGenerated={updated => { setProjects(current => current.map(item => item.id === updated.id ? updated : item)); void reloadStorage() }} />
  <ProjectDeleteModal project={projectDeleteTarget} open={!!projectDeleteTarget}
    onClose={() => setProjectDeleteTarget(null)}
    onDeleted={(result: ProjectDeletion) => {
      setProjects(current => current.filter(item => item.id !== result.projectId))
      setProjectDeleteTarget(null)
      if (projectId === result.projectId) { setProject(null); setDetail(null); setParams({}) }
      void reload(); reloadTasks()
    }} />
  <ProjectRenameModal project={projectRenameTarget} open={!!projectRenameTarget}
    onClose={() => setProjectRenameTarget(null)}
    onRenamed={(result: ProjectRename) => {
      const renamedId = projectRenameTarget?.id
      setProjectRenameTarget(null)
      if (projectId && projectId === renamedId && result.projectId) setParams({ project: result.projectId })
      void reload(); reloadTasks()
    }} />
  <CollectionCopyModal project={collectionCopyTarget} open={!!collectionCopyTarget}
    onClose={() => setCollectionCopyTarget(null)} />
  {detail && downloadScope && <DownloadVideosModal key={`${detail.projectId}-${detail.episode}-${downloadScope.file?.id || 'all'}`} detail={detail} file={downloadScope.file} settingsOpen={settingsOpen} activeTask={episodeBusy} onClose={() => setDownloadScope(null)} onSettings={() => setSettingsOpen(true)} onStarted={downloadStarted} />}
  {detail && revisionFile && <ShotRevisionModal key={revisionFile.id} detail={detail} file={revisionFile} settingsOpen={settingsOpen} activeTask={activeTasks > 0} onClose={() => setRevisionFile(null)} onSettings={() => setSettingsOpen(true)} onStarted={revisionStarted} />}
  <Modal title="新建本地剧目" open={createOpen} onCancel={() => setCreateOpen(false)} onOk={() => void createDrama()} confirmLoading={busy} okText="创建剧目" cancelText="取消"><p>使用当前工作区的标准模板，创建独立规则、资产和分集目录。</p><Input aria-label="新剧名称" value={newName} onChange={e => setNewName(e.target.value)} placeholder="输入稳定的剧名，不包含版本号" maxLength={80} /><p className="dm-muted">同名剧目会停止创建，已有资料不会被覆盖。</p></Modal>
  <Modal title={deleteTarget ? `删除 ${deleteTarget} 整集？` : '删除整集'} open={!!deleteTarget}
    onCancel={() => { setDeleteTarget(''); setDeleteConfirm('') }} onOk={() => void removeEpisode()}
    confirmLoading={deleteBusy} okText="永久删除整集" cancelText="取消"
    okButtonProps={{ danger: true, disabled: !deleteTarget || deleteConfirm.trim().toUpperCase() !== deleteTarget.toUpperCase() }} width={560}>
    <Alert type="warning" showIcon title="本集所有本地制作内容将被清除"
      description="包括剧本、分镜、生成方案、生成记录、原片、图片、成片、质检、工作流、选片和本集临时文件；项目级保留记录中的本集条目也会移除。抖音上已发布的作品不受影响。删除前请先停止播放本集视频。此操作不可恢复。" />
    <p className="dm-muted">由本集选片创建的剪辑工程不会自动删除，可在“剪辑工程”中单独处理。</p>
    <p>请输入集号 <strong>{deleteTarget}</strong> 确认：</p>
    <Input aria-label="确认删除集号" value={deleteConfirm} onChange={event => setDeleteConfirm(event.target.value)} placeholder={deleteTarget} autoComplete="off" />
  </Modal>
  <Modal title={batchDeleteTargets.length ? `删除已选 ${batchDeleteTargets.length} 集？` : '批量删除整集'} open={!!batchDeleteTargets.length}
    onCancel={() => { setBatchDeleteTargets([]); setBatchDeleteConfirm('') }} onOk={() => void removeSelectedEpisodes()}
    confirmLoading={batchDeleteBusy} okText={`永久删除 ${batchDeleteTargets.length} 集`} cancelText="取消"
    okButtonProps={{ danger: true, disabled: !batchDeleteTargets.length || batchDeleteConfirm.replace(/\s+/g, '') !== batchDeletePhrase }} width={620}>
    <Alert type="warning" showIcon title="所选集的本地制作内容将被全部清除"
      description="每集的 02_分集制作、03_交付成片、专属临时目录和项目级保留记录条目都会删除，其他集数与公共资产不受影响。抖音上已发布的作品不受影响。删除前请先停止播放这些集的视频。此操作不可恢复。" />
    <p className="dm-muted">将删除：{batchDeleteTargets.slice(0, 12).join('、')}{batchDeleteTargets.length > 12 ? ` 等 ${batchDeleteTargets.length} 集` : ''}</p>
    <p className="dm-muted">已完成的 AI 任务历史与独立剪辑工程不会自动删除。</p>
    <p>请输入 <strong>{batchDeletePhrase}</strong> 确认：</p>
    <Input aria-label="确认批量删除" value={batchDeleteConfirm} onChange={event => setBatchDeleteConfirm(event.target.value)} placeholder={batchDeletePhrase} autoComplete="off" />
  </Modal>
  {detail && <WorkflowDrawer detail={detail} open={workflowOpen} settingsOpen={settingsOpen} onClose={() => setWorkflowOpen(false)} onSettings={() => setSettingsOpen(true)} onStarted={() => { reloadTasks(); setParams({ view: 'tasks' }) }} />}
  </div>
}

export default function App() {
  return <div className="standalone-app"><Suspense fallback={<div className="dm-loading"><Spin description="正在读取资料库…" /></div>}><Routes><Route path="/" element={<LibraryApp />} /><Route path="/projects/:projectId" element={<EditorPage />} /><Route path="*" element={<LibraryApp />} /></Routes></Suspense></div>
}
