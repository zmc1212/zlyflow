import { useCallback, useEffect, useState } from 'react'
import { Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { Alert, Button, Empty, Image, Input, Modal, Spin, Tabs, Tag, message } from 'antd'
import { ArrowLeft, ArrowRight, BookOpen, Bot, ChevronRight, Clapperboard, Film, Folder, FolderOpen, Library, Plus, RefreshCw, Search, Settings } from 'lucide-react'
import ThemeToggle from '../components/ThemeToggle'
import EditorPage from '../standalone/EditorPage'
import ProjectListPage from '../standalone/ProjectListPage'
import { isDesktopRuntime, pickDirectory, revealPath } from '../standalone/desktop'
import { api, errorText, isActive, loadEpisode, loadProject, loadTasks, loadWorkspace, statusText, type AiTask, type Detail, type Project, type ProjectDetail, type Selection } from './api'
import Documents from './Documents'
import Shots from './Shots'
import { AiSettingsModal, Tasks, WorkflowDrawer } from './Automation'

function LibraryApp() {
  const navigate = useNavigate(), location = useLocation()
  const [params, setParams] = useSearchParams()
  const projectId = params.get('project') || '', episodeId = params.get('episode') || '', view = params.get('view') || 'library'
  const [workspace, setWorkspace] = useState('')
  const [projects, setProjects] = useState<Project[]>([])
  const [project, setProject] = useState<ProjectDetail | null>(null)
  const [detail, setDetail] = useState<Detail | null>(null)
  const [tasks, setTasks] = useState<AiTask[]>([])
  const [search, setSearch] = useState('')
  const [episodeSearch, setEpisodeSearch] = useState('')
  const [tab, setTab] = useState('script')
  const [error, setError] = useState('')
  const [warning, setWarning] = useState('')
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [workspaceOpen, setWorkspaceOpen] = useState(false)
  const [workspaceInput, setWorkspaceInput] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [newName, setNewName] = useState('')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [workflowOpen, setWorkflowOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [refreshKey, setRefreshKey] = useState(0)
  const reloadTasks = useCallback(() => { loadTasks().then(setTasks).catch(() => {}) }, [])
  const reload = useCallback(async () => {
    setLoading(true); setError('')
    try { const data = await loadWorkspace(); setWorkspace(data.workspace); setWorkspaceInput(data.workspace); setProjects(data.projects); setWarning(data.warning || '') } catch (e) { setError(errorText(e)) } finally { setLoading(false) }
  }, [])
  useEffect(() => { void reload(); reloadTasks(); const timer = window.setInterval(reloadTasks, 5000); return () => window.clearInterval(timer) }, [reload, reloadTasks])
  useEffect(() => {
    let active = true
    setProject(null); setEpisodeSearch(''); setDetail(null)
    if (projectId) loadProject(projectId).then(data => { if (active) setProject(data) }).catch(e => { if (active) setError(errorText(e)) })
    return () => { active = false }
  }, [projectId, refreshKey])
  useEffect(() => {
    let active = true
    setDetail(null); setError('')
    if (projectId && episodeId) {
      setDetailLoading(true)
      loadEpisode(projectId, episodeId).then(data => { if (active) setDetail(data) }).catch(e => { if (active) setError(errorText(e)) }).finally(() => { if (active) setDetailLoading(false) })
    }
    return () => { active = false }
  }, [projectId, episodeId, refreshKey])
  function goProject(id: string) { setParams({ project: id }); setTab('script') }
  function goEpisode(id: string) { setParams({ project: projectId, episode: id }); setTab('script') }
  async function changeWorkspace() {
    setBusy(true)
    try { await api('/workspace', 'PUT', { path: workspaceInput }); setWorkspaceOpen(false); setParams({}); await reload() } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  async function chooseDirectory() {
    const path = await pickDirectory('选择本地漫剧工作区')
    if (path) setWorkspaceInput(path)
  }
  async function createDrama() {
    setBusy(true)
    try {
      const data = await api<{ projects: Project[] }>('/projects', 'POST', { name: newName })
      setProjects(data.projects); setCreateOpen(false); setNewName('')
      const created = data.projects.find(x => x.name === newName.trim())
      if (created) goProject(created.id)
      message.success('已按工作区标准模板创建剧目')
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  async function enterEdit() {
    if (!detail) return
    setBusy(true)
    try {
      const result = await api<{ projectId: string }>(`/projects/${detail.projectId}/episodes/${detail.episode}/edit`, 'POST', { revision: detail.selection.revision })
      navigate(`/projects/${result.projectId}?return=${encodeURIComponent(location.pathname + location.search)}`)
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  const filtered = projects.filter(x => x.name.toLowerCase().includes(search.toLowerCase()))
  const activeTasks = tasks.filter(x => isActive(x.status)).length
  const pendingTasks = tasks.filter(x => (x.pendingRequestCount || 0) > 0)
  const updateSelection = (selection: Selection) => setDetail(old => old ? { ...old, selection } : old)
  const title = view === 'tasks' ? 'AI 制作任务' : view === 'edits' ? '剪辑工程' : project?.name || '本地项目库'
  return <div className="dm-app"><aside className="dm-sidebar"><div className="dm-brand"><span className="dm-brand-mark"><Clapperboard size={23} /></span><div><strong>漫剧管理</strong><small>本地制作资料库</small></div></div>
    <nav className="dm-nav"><button className={view === 'library' && !projectId ? 'active' : ''} onClick={() => setParams({})}><Library size={18} /><span>项目库</span></button><button className={view === 'edits' ? 'active' : ''} onClick={() => setParams({ view: 'edits' })}><Film size={18} /><span>剪辑工程</span></button><button className={view === 'tasks' ? 'active' : ''} onClick={() => { reloadTasks(); setParams({ view: 'tasks' }) }}><Bot size={18} /><span>AI 制作任务</span>{activeTasks > 0 && <Tag color="processing">{activeTasks}</Tag>}</button></nav>
    <div className="dm-sidebar-label">我的剧目 <span>{projects.length}</span></div><div className="dm-project-nav">{projects.map(item => <button key={item.id} className={item.id === projectId ? 'active' : ''} title={item.name} onClick={() => goProject(item.id)}><Folder size={16} /><span>{item.name}</span></button>)}</div>
    <div className="dm-sidebar-bottom"><Button block icon={<FolderOpen size={15} />} onClick={() => setWorkspaceOpen(true)}>切换资料目录</Button><p title={workspace}>{workspace || '尚未选择工作区'}</p></div>
  </aside><div className="dm-main"><header className="dm-topbar"><div className="dm-breadcrumb"><button onClick={() => setParams({})}>项目库</button>{(project || view !== 'library') && <><ChevronRight size={14} /><span>{title}</span></>}{episodeId && <><ChevronRight size={14} /><strong>{episodeId}</strong></>}</div><div className="dm-inline"><span className="dm-local-indicator">本地文件</span><Button icon={<RefreshCw size={15} />} onClick={() => { void reload(); setRefreshKey(k => k + 1) }}>刷新</Button><ThemeToggle /><Button aria-label="AI 设置" icon={<Settings size={17} />} onClick={() => setSettingsOpen(true)} /></div></header>
    {error && <Alert type="error" showIcon closable title="读取资料失败" description={error} onClose={() => setError('')} />}
    {warning && <Alert type="warning" showIcon title={warning} />}
    {view !== 'tasks' && pendingTasks.length > 0 && <Alert type="warning" showIcon title={`${pendingTasks.length} 个制作任务正在等待你的授权或回答`} action={<Button onClick={() => setParams({ view: 'tasks' })}>查看待处理请求</Button>} />}
    {view === 'tasks' ? <Tasks tasks={tasks} reload={reloadTasks} /> : view === 'edits' ? <div className="dm-edit-list"><ProjectListPage /></div> : loading && !projects.length ? <div className="dm-loading"><Spin description="正在读取资料库…" /></div> : !workspace ? <div className="dm-onboarding"><Library size={48} /><h1>让本地漫剧资料，一目了然。</h1><p>连接已有工作区，集中查看剧本、分镜和各版原片。<br />选片、剪辑和 AI 制作，都从这里开始。</p><Button type="primary" size="large" icon={<FolderOpen size={18} />} onClick={() => setWorkspaceOpen(true)}>选择漫剧工作区</Button><small>直接读取现有目录，无需移动或上传文件。</small></div> : !projectId ? <section className="dm-library"><div className="dm-page-heading"><div><h1>本地项目库</h1><p>从剧本到分镜，把每一部故事放在眼前。</p></div><Input aria-label="搜索剧目" prefix={<Search size={16} />} placeholder="搜索剧名" value={search} onChange={e => setSearch(e.target.value)} allowClear /></div>
      <div className="dm-library-meta"><span>{projects.length} 部剧目</span><Button size="small" icon={<Plus size={13} />} onClick={() => setCreateOpen(true)}>新建剧目</Button><span title={workspace}>{workspace}</span></div>
      {filtered.length ? <div className="dm-project-grid">{filtered.map((item, index) => <button className="dm-project-card" key={item.id} onClick={() => goProject(item.id)}><div className={`dm-project-cover tone-${index % 4}`}>{item.cover ? <img src={item.cover} alt={item.name} loading="lazy" /> : <div className="dm-project-placeholder"><Clapperboard size={38} /><span>{item.name}</span></div>}<span className="dm-project-open"><ArrowRight size={18} /></span></div><div className="dm-project-caption"><h2>{item.name}</h2><span>{item.episodeCount} 集 <ChevronRight size={14} /></span></div></button>)}</div> : <Empty description={search ? '没有匹配的剧目' : '此目录尚未找到标准剧目'} />}
    </section> : <div className="dm-project-workspace"><aside className="dm-episodes"><div className="dm-episode-project"><button className="dm-quiet-button" onClick={() => setParams({})}><ArrowLeft size={14} /> 全部剧目</button><h2>{project?.name || '正在读取…'}</h2><span className="dm-muted">{project?.episodes.length || 0} 集本地资料</span></div><Input aria-label="搜索集数" prefix={<Search size={14} />} value={episodeSearch} onChange={e => setEpisodeSearch(e.target.value)} placeholder="搜索集号或标题" allowClear />
      <div className="dm-episode-list">{project?.episodes.filter(x => `${x.id} ${x.title}`.toLowerCase().includes(episodeSearch.toLowerCase())).map(item => <button key={item.id} className={`dm-episode-row ${episodeId === item.id ? 'active' : ''}`} onClick={() => goEpisode(item.id)}><div><strong>{item.id}</strong><small>{item.version}</small></div><span title={item.title}>{item.title || '未提取标题'}</span><small>{statusText(item.status)} · {item.scriptCount} 份剧本</small></button>)}</div></aside>
      <div className="dm-episode-content">{detailLoading ? <div className="dm-loading"><Spin description="正在整理本集版本与素材…" /></div> : detail ? <><div className="dm-episode-heading"><div><h1>{detail.episode}</h1><p>{detail.projectName} <span>· {detail.selection.items.length} 个镜头已选片</span></p></div><div className="dm-inline"><Button icon={<Bot size={16} />} onClick={() => setWorkflowOpen(true)}>AI 制作</Button><Button type="primary" loading={busy} disabled={!detail.selection.items.length} icon={<Clapperboard size={16} />} onClick={() => void enterEdit()}>用选片进入剪辑</Button></div></div>
        {detail.warnings.length > 0 && <Alert type="warning" showIcon title={`${detail.warnings.length} 条资料读取提示`} description={detail.warnings.slice(0, 3).join('；')} />}
        <Tabs className="dm-stage-tabs" activeKey={tab} onChange={setTab} destroyOnHidden items={[
          { key: 'script', label: '剧本', children: <Documents key={`${detail.episode}-script`} files={detail.documents.filter(x => x.kind === 'script')} /> },
          { key: 'shots', label: <>分镜选片 <span className="dm-count">{detail.videos.filter(x => x.kind === 'video').length}</span></>, children: <Shots key={detail.episode} detail={detail} onChange={updateSelection} /> },
          { key: 'prompts', label: '分镜与提示词', children: <Documents key={`${detail.episode}-prompt`} files={detail.documents.filter(x => x.kind === 'prompt' || x.kind === 'storyboard')} /> },
          { key: 'images', label: '图片与封面', children: <div className="dm-image-grid">{detail.images.length ? <Image.PreviewGroup>{detail.images.map(item => <div key={item.id}><Image src={item.url || ''} alt={item.name} /><strong>{item.name}</strong><small>{item.version}</small></div>)}</Image.PreviewGroup> : <Empty description="本集还没有图片和封面" />}</div> },
          { key: 'finals', label: '成片', children: <div className="dm-finals">{detail.videos.filter(x => x.kind === 'final').map(item => <div key={item.id}><h3>{item.name}</h3><video controls preload="metadata" src={item.url || ''} /></div>)}{!detail.videos.some(x => x.kind === 'final') && <Empty description="本地没有可播放的成片；已发布后清理的成片请查看工作流记录" />}</div> },
          { key: 'workflow', label: '工作流与记录', children: <><div className="dm-workflow-status">{detail.workflows.map((workflow, index) => <div key={index}><strong>{workflow.version}</strong><Tag>{statusText(workflow.status)}</Tag>{workflow.qualityHold?.active && <Tag color="error">待修订：{workflow.qualityHold.reason}</Tag>}{workflow.publishedRetention && <span>发布后本地清理：{workflow.publishedRetention.status}</span>}</div>)}</div><Documents files={detail.documents.filter(x => ['post', 'evidence', 'retention'].includes(x.kind))} /></> }
        ]} /></> : project ? <div className="dm-project-intro"><BookOpen size={36} /><h1>{project.name}</h1><p className="dm-muted">从左侧选择一集，阅读剧本或开始选片。</p>{project.documents.length > 0 && <Documents files={project.documents} />}{isDesktopRuntime() && <Button icon={<FolderOpen size={15} />} onClick={() => void revealPath(project.path)}>打开剧目目录</Button>}</div> : <div className="dm-loading"><Spin /></div>}</div>
    </div>}
  </div>
  <Modal title="选择本地资料目录" open={workspaceOpen} onCancel={() => setWorkspaceOpen(false)} onOk={() => void changeWorkspace()} confirmLoading={busy} okText="连接工作区" cancelText="取消" width={680}><p>选择包含“01_剧集项目”的多剧工作区，或某部剧的独立目录。</p><div className="dm-inline"><Input aria-label="工作区绝对路径" value={workspaceInput} onChange={e => setWorkspaceInput(e.target.value)} placeholder="G:\漫剧工作区" />{isDesktopRuntime() && <Button onClick={() => void chooseDirectory()}>浏览</Button>}</div><p className="dm-muted">扫描只读取文件。选片后才会在对应集数的“06_后期工程/选片”中保存你的选择。</p></Modal>
  <AiSettingsModal open={settingsOpen} onClose={() => setSettingsOpen(false)} />
  <Modal title="新建本地剧目" open={createOpen} onCancel={() => setCreateOpen(false)} onOk={() => void createDrama()} confirmLoading={busy} okText="创建剧目" cancelText="取消"><p>使用当前工作区的标准模板，创建独立规则、资产和分集目录。</p><Input aria-label="新剧名称" value={newName} onChange={e => setNewName(e.target.value)} placeholder="输入稳定的剧名，不包含版本号" maxLength={80} /><p className="dm-muted">同名剧目会停止创建，已有资料不会被覆盖。</p></Modal>
  {detail && <WorkflowDrawer detail={detail} open={workflowOpen} settingsOpen={settingsOpen} onClose={() => setWorkflowOpen(false)} onSettings={() => setSettingsOpen(true)} onStarted={() => { reloadTasks(); setParams({ view: 'tasks' }) }} />}
  </div>
}

export default function App() {
  return <div className="standalone-app"><Routes><Route path="/" element={<LibraryApp />} /><Route path="/projects/:projectId" element={<EditorPage />} /><Route path="*" element={<LibraryApp />} /></Routes></div>
}
