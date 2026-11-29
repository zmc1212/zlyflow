import { useEffect, useRef, useState } from 'react'
import { Alert, AutoComplete, Button, Drawer, Dropdown, Empty, Form, Input, Modal, Radio, Select, Space, Switch, Tag, message } from 'antd'
import { Bot, Check, Chrome, Play, RefreshCw, RotateCcw, Settings, Square, UserRound } from 'lucide-react'
import { api, coverSourceOptions, errorText, isActive, loadAiSettings, needsDesktopPublication, taskLabels, type AiSettings, type AiTask, type BrowserChannel, type CoverImageSettings, type CoverModel, type CoverModelCatalog, type Detail, type Event, type PublicationHandoff } from './api'
import { invalidateCache } from './requestCache'
import { isDesktopRuntime, openPath } from '../standalone/desktop'
import { setVisibleInterval } from '../visibleInterval'
import ApprovalRequests from './ApprovalRequests'
import AiModelFields from './AiModelFields'
import { EmptySchedules, TaskScheduleControls, publishTimeText } from './PublicationSchedules'

const taskStatusLabel = (task: AiTask) => task.manualPublication ? '已发布（人工确认）' : task.sessionRecovery?.state === 'waiting' && isActive(task.status) ? '自动恢复中' : taskLabels[task.status] || '状态已更新'
// A few internal stage codes are still written by the runner; never show them raw.
const stageLabels: Record<string, string> = {
  browser_account: '发布账号需要核对',
  browser_connection: '发布浏览器连接待恢复',
}
const stageText = (stage?: string) => {
  if (!stage) return '执行状态'
  if (stageLabels[stage]) return stageLabels[stage]
  return /^[a-z0-9_\s-]+$/i.test(stage) ? '执行状态' : stage
}
const executorText = (value?: string) => !value || value === 'codex' ? 'Codex' : value
const preparationLabels: Record<string, string> = {
  preparing: '正在上传与填写', awaiting_publish_confirm: '等待你确认发布', publishing: '已点击，正在核验',
  published: '已核验', failed: '准备失败', unverified: '发布结果待人工核对', abandoned: '已放弃本次准备',
}

function browserChannelAlert(host?: AiSettings['browserHost']) {
  if (!host) return null
  const retry = '已排队的任务可点「在 Codex 桌面继续」，由已授权的桌面会话完成本版发布并记录真实回执。'
  if (host.scope === 'user') return <Alert type="success" showIcon title="抖音发布通道已就绪" description={`后台发布可直接使用本机 Chrome 完成上传与真实核验。${host.outageAt ? '此前记录到一次通道中断，重启管理器后会重新检查。' : ''}`} />
  if (host.scope === 'native_plugin') return <Alert type="warning" showIcon title="抖音发布通道尚未放行" description={`Codex 桌面还没有允许管理器使用本机浏览器；未接通前${retry}`} />
  return <Alert type="warning" showIcon title="抖音发布通道未连接" description={`当前管理器没有可用的浏览器授权，发布任务会在连接 Chrome 处暂停。未接通前${retry}`} />
}

export function AiSettingsModal({ open, onClose, onOpenAccounts }: { open: boolean; onClose: () => void; onOpenAccounts?: () => void }) {
  const [form] = Form.useForm()
  const [settings, setSettings] = useState<AiSettings | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [channelBusy, setChannelBusy] = useState(false)
  const [coverForm] = Form.useForm()
  const [cover, setCover] = useState<CoverImageSettings | null>(null)
  const [coverBusy, setCoverBusy] = useState(false)
  const [coverModels, setCoverModels] = useState<CoverModel[]>([])
  const [coverModelsBusy, setCoverModelsBusy] = useState(false)
  const [coverModelSearch, setCoverModelSearch] = useState('')
  const [coverModelNote, setCoverModelNote] = useState('')
  const [coverModelError, setCoverModelError] = useState('')
  const coverProvider = Form.useWatch('provider', coverForm) || cover?.provider || 'openai_images'
  const coverModelValue = (Form.useWatch('model', coverForm) || '').trim()
  const coverModelMissing = coverModels.length > 0 && !!coverModelValue && !coverModels.some(item => item.id === coverModelValue)
  const agentId = Form.useWatch('agentId', form) || 'codex'
  useEffect(() => {
    if (!open) return
    let active = true
    setSettings(null)
    loadAiSettings().then(value => {
      if (active) { setSettings(value); form.setFieldsValue({ ...value, agentId: value.agentId || 'codex' }); setError('') }
    }).catch(e => { if (active) setError(errorText(e)) })
    api<CoverImageSettings>('/ai/cover-image').then(value => {
      if (active) { setCover(value); coverForm.setFieldsValue({ enabled: value.enabled, provider: value.provider, baseUrl: value.baseUrl, model: value.model, skillScript: value.skillScript, apiKey: '' }) }
    }).catch(() => {})
    setCoverModels([]); setCoverModelSearch(''); setCoverModelNote(''); setCoverModelError('')
    return () => { active = false }
  }, [open, form, coverForm])
  async function saveCoverValues(revision?: string) {
    const values = coverForm.getFieldsValue(true)
    const saved = await api<CoverImageSettings>('/ai/cover-image', 'PUT', { ...values, expectedRevision: revision ?? cover?.revision })
    // 封面设置会连同 AI 设置的能力开关一起变化，写入成功后让设置缓存失效。
    invalidateCache('settings')
    setCover(saved)
    return saved
  }
  async function save() {
    setBusy(true); setError('')
    const coverSupported = settings?.coverGenerationSupported === true
    try {
      await form.validateFields()
      if (coverSupported) await coverForm.validateFields()
      // The settings save itself bumps the config revision; the cover save must carry the
      // post-save revision or the two-step combined save would always conflict.
      const savedSettings = await api<AiSettings>('/ai/settings', 'PUT', { ...form.getFieldsValue(true), expectedRevision: settings?.revision })
      invalidateCache('settings')
      setSettings(savedSettings)
      if (coverSupported) {
        try { await saveCoverValues(savedSettings.revision) } catch (e) {
          const detail = errorText(e)
          setError(`AI 设置已保存，但封面生图设置未保存：${detail}`)
          message.error('封面生图设置未保存，请检查后重试')
          return
        }
      }
      message.success(coverSupported ? 'AI 设置和封面生图设置已保存' : 'AI 设置已保存'); onClose()
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  async function launchChannel() {
    setChannelBusy(true); setError('')
    try {
      const channel = await api<BrowserChannel>('/ai/browser-channel/launch', 'POST')
      setSettings(current => current ? { ...current, browserChannel: channel } : current)
      message.success(settings?.managerAccountProfilesSupported ? '已打开原有发布 Chrome' : '已打开管理器专用 Chrome，请在该窗口扫码登录抖音创作者中心')
    } catch (e) { setError(errorText(e)) } finally { setChannelBusy(false) }
  }
  async function saveCover() {
    setCoverBusy(true); setError('')
    try {
      await saveCoverValues()
      message.success('封面生图设置已保存')
    } catch (e) { setError(errorText(e)) } finally { setCoverBusy(false) }
  }
  async function fetchCoverModels() {
    setCoverModelsBusy(true); setCoverModelError(''); setCoverModelNote('')
    try {
      const values = coverForm.getFieldsValue(true)
      const result = await api<CoverModelCatalog>('/ai/cover-models', 'POST', {
        provider: values.provider, baseUrl: values.baseUrl, apiKey: values.apiKey,
      })
      setCoverModels(result.models)
      setCoverModelSearch('')
      setCoverModelNote(`${result.message}${result.models.length ? ' 点击模型输入框查看全部，输入内容会筛选。' : ''}`)
      if (!coverForm.getFieldValue('model') && result.models[0]) coverForm.setFieldValue('model', result.models[0].id)
      if (result.models.length) message.success(`已拉取 ${result.models.length} 个模型`)
      else message.warning(result.message || '未拉取到模型')
    } catch (e) { setCoverModelError(errorText(e)) } finally { setCoverModelsBusy(false) }
  }
  return <Modal title="AI 执行器设置" open={open} onCancel={onClose} onOk={() => void save()} confirmLoading={busy} okButtonProps={{ disabled: !settings }} okText="保存设置" cancelText="取消" width={650}
    style={{ top: 24 }} styles={{ body: { maxHeight: 'calc(100vh - 160px)', overflowY: 'auto' } }}>
    <p className="dm-muted">选择本机 AI 执行器；登录状态、模型和工具连接分别沿用各自的配置。</p>
    {error && <Alert type="error" showIcon title={error} />}
    {settings && <Alert type="info" showIcon title="每个执行器独立连接" description="请先在对应工具中完成登录，并连接制作所需的 WorkRally、图片生成和 Chrome 工具。路径存在不代表工具已就绪；可用下方刷新按钮重新检查连接。" />}
    {agentId === 'codex' && browserChannelAlert(settings?.browserHost)}
    {(settings?.managerPublishSupported || settings?.managerAccountSettingsSupported) && <Alert
      type={!settings.managerAccountProfilesSupported && settings.browserChannel?.loginRequired ? 'warning' : 'info'}
      showIcon title="管理器 Chrome 发布通道（不依赖 Codex 浏览器授权）"
      description={settings.managerAccountProfilesSupported
        ? '视频发布按任务账号打开对应的 Chrome。请在成片或定时发布页打开账号登录。这里可以打开原有发布 Chrome。'
        : '管理器使用专用 Chrome 上传成片并填写发布页。首次使用请在该窗口扫码登录。'}
      action={<Space size="small">{settings.managerAccountSettingsSupported && onOpenAccounts && <Button size="small" icon={<UserRound size={14} />} onClick={onOpenAccounts}>管理器账号</Button>}<Button size="small" loading={channelBusy} onClick={() => void launchChannel()}>{settings.managerAccountProfilesSupported ? '打开原有 Chrome' : '打开专用 Chrome'}</Button></Space>} />}
    <Form layout="vertical" form={form} className="dm-form">
      <AiModelFields form={form} enabled={open && !!settings} agents={settings?.agents} onAgentChange={next => {
        if (settings?.multiAgentSupported) {
          form.setFieldValue(['agentConfigs', agentId, 'model'], form.getFieldValue('model') || '')
          form.setFieldValue('model', form.getFieldValue(['agentConfigs', next, 'model']) || '')
        } else form.setFieldValue('model', '')
      }} />
      {settings?.multiAgentSupported ? <>
        <Form.Item name={['agentConfigs', agentId, 'executable']} label="Agent 程序路径" extra="填写已安装的程序完整路径（Windows 为 .exe/.cmd，macOS 为可执行文件）；各执行器分别保存。"><Input placeholder={agentId === 'codex' ? '自动发现本机 codex' : '选择对应 CLI 的可执行文件'} /></Form.Item>
        {agentId !== 'codex' && <Form.Item name={['agentConfigs', agentId, 'args']} label="启动参数" extra="每个参数输入后按回车；Qoder 和 CodeBuddy 默认使用 --acp。"><Select mode="tags" open={false} placeholder="输入参数后按回车" /></Form.Item>}
      </> : <Form.Item name="codexExe" label="Codex 程序路径"><Input placeholder="自动发现本机 codex" /></Form.Item>}
      <Form.Item name="skillPath" label="local-drama-workflow 的 SKILL.md"><Input /></Form.Item>
      <Form.Item name="fullAccess" label="完全访问" valuePropName="checked" extra="默认开启，自动处理 Agent 的操作许可。关闭后授权请求在任务内处理；ACP 的沙箱与网络限制由对应 Agent 管理。新任务或继续原会话时生效。"><Switch checkedChildren="已开启" unCheckedChildren="逐项确认" /></Form.Item>
    </Form>
    {settings?.coverGenerationSupported && <>
      <Alert style={{ marginTop: 12 }} type={cover?.available ? 'success' : 'info'} showIcon
        title="剧本封面生图（含抖音推荐超时回退）"
        description={`“图片与封面”页可按本集剧本生成 4:3 横版和 3:4 竖版抖音封面；抖音 AI 推荐首图超时时，也会用同一渠道自动回退生成封面。当前渠道：${cover?.providerLabel || 'OpenAI Images API（直连）'}。${cover && !cover.available && cover.unavailableReason ? `（当前不可用：${cover.unavailableReason}）` : ''}`} />
      <Form layout="vertical" form={coverForm} className="dm-form" style={{ marginTop: 12 }}>
        <Form.Item name="enabled" label="启用封面生图" valuePropName="checked" extra="供手动生成封面及抖音推荐超时后的回退生图使用。"><Switch checkedChildren="已开启" unCheckedChildren="关闭" /></Form.Item>
        <Form.Item name="provider" label="生图方式" extra="直连模式调用兼容 OpenAI Images API 的服务；技能模式调用本机 openai-api-image 脚本。">
          <Select onChange={value => {
            setCoverModels([]); setCoverModelSearch(''); setCoverModelNote(''); setCoverModelError('')
            const current = coverForm.getFieldValue('model')
            if (!current || current === 'gpt-image-1' || current === 'gpt-image-2.5-flare') {
              coverForm.setFieldValue('model', value === 'openai_api_skill' ? 'gpt-image-2.5-flare' : 'gpt-image-1')
            }
          }} options={[{ value: 'openai_images', label: 'OpenAI Images API（直连）' }, { value: 'openai_api_skill', label: 'openai-api-image 技能（本机）' }]} />
        </Form.Item>
        {coverProvider === 'openai_api_skill'
          ? <Form.Item name="skillScript" label="openai_image.py 路径" extra={`留空自动发现。当前：${cover?.resolvedSkillScript || '未找到'}；技能不存在时请先安装或填写实际路径。`}><Input placeholder={cover?.defaultSkillScript || '.../openai-api-image/scripts/openai_image.py'} /></Form.Item>
          : <Form.Item name="baseUrl" label="OpenAI 生图地址" extra="默认官方地址；如需中转或兼容服务可改为对应 /v1 地址。"><Input placeholder="https://api.openai.com/v1" /></Form.Item>}
        {coverProvider === 'openai_images' && (coverModelError || coverModelNote)
          && <Alert style={{ marginBottom: 12 }} type={coverModelError ? 'error' : 'info'} showIcon title={coverModelError ? '模型目录读取失败' : '模型目录'}
            description={<>{coverModelError || coverModelNote}{coverModelMissing ? ` 当前填写的 ${coverModelValue} 不在本次图片模型目录中，仍可手动保存；建议从下拉选择可用模型。` : ''}</>} />}
        <Form.Item label="生图模型" extra={coverProvider === 'openai_api_skill' ? '技能默认 gpt-image-2.5-flare；权限和价格以 OpenAI 为准。' : '可直接填写，或先拉取服务端 /models 目录；拉取只读取模型列表，不会生成图片。点击输入框查看全部，输入内容会筛选。'}>
          {coverProvider === 'openai_api_skill' ? <Form.Item name="model" noStyle><Input placeholder="gpt-image-2.5-flare" /></Form.Item>
            : <div className="dm-inline"><Form.Item name="model" noStyle><AutoComplete style={{ flex: 1 }} listHeight={320}
              popupClassName="dm-cover-model-popup" getPopupContainer={trigger => trigger.ownerDocument.body}
              options={coverModels.map(item => ({ value: item.id, label: `${item.id}${item.image ? '（图片）' : ''}` }))
                .filter(option => option.label.toLowerCase().includes(coverModelSearch.toLowerCase()))}
              allowClear filterOption={false}
              onFocus={() => setCoverModelSearch('')} onSearch={setCoverModelSearch}
              onSelect={() => setCoverModelSearch('')} onClear={() => setCoverModelSearch('')}
              notFoundContent="可输入自定义模型 ID"
              placeholder="选择或输入模型，点击查看全部" /></Form.Item>
              <Button size="small" loading={coverModelsBusy} icon={<RefreshCw size={13} />} onClick={() => void fetchCoverModels()}>拉取模型</Button></div>}
        </Form.Item>
        <Form.Item name="apiKey" label="API Key" extra={coverProvider === 'openai_api_skill'
          ? `留空时使用 openai-api-image 技能自己的凭据（Windows 凭据 Codex/OpenAI-Image-API）；在此填写则仅为本管理器加密保存，不写入技能目录。${cover?.hasApiKey ? ` 已保存：${cover.apiKeyMasked || ''}` : ''}`
          : (cover?.hasApiKey ? `已保存：${cover.apiKeyMasked || ''}；留空表示不修改` : '仅在本机加密保存，不会上传或写入技能目录')}><Input.Password placeholder="sk-...（留空表示不修改）" autoComplete="off" /></Form.Item>
      </Form>
      <Button size="small" loading={coverBusy} onClick={() => void saveCover()}>保存封面生图设置</Button>
      <p className="dm-muted" style={{ marginTop: 8 }}>也可以直接点底部“保存设置”，会同时保存上面的执行器配置和这里的封面生图配置。</p>
    </>}
    {agentId !== 'codex' && <Alert type="info" showIcon title="ACP 通用接入" description="支持 ACP v1 的工具可通过程序路径和参数连接。腾讯入口为 CodeBuddy Code CLI；WorkBuddy 桌面版尚未核实可供外部控制的兼容接口。原会话续跑和模型切换以 Agent 实际提供的能力为准。" />}
    <p className="dm-muted">管理端不保存 API Key 或 Cookie。登录、验证码及需要填写的信息仍由你处理；完全访问不会改变本次任务的制作或发布终点。</p>
  </Modal>
}

export function WorkflowDrawer({ detail, open, settingsOpen, onClose, onStarted, onSettings }: { detail: Detail; open: boolean; settingsOpen: boolean; onClose: () => void; onStarted: () => void; onSettings: () => void }) {
  const [form] = Form.useForm()
  const [busy, setBusy] = useState(false)
  const [ready, setReady] = useState(false)
  const [settings, setSettings] = useState<AiSettings | null>(null)
  const [error, setError] = useState('')
  const target = Form.useWatch('target', form)
  const coverSource = Form.useWatch('coverSource', form)
  const selectedAgent = Form.useWatch('agentId', form) || 'codex'
  const selectedReady = settings?.agents?.find(agent => agent.id === selectedAgent)?.ready ?? settings?.ready ?? false
  useEffect(() => {
    if (open) {
      const latest = detail.workflows.at(-1)?.version || 'v001'
      form.setFieldsValue({ version: latest, target: 'review', instruction: '', coverSource: 'local' })
    }
  }, [open, detail.episode, form])
  useEffect(() => {
    if (!open || settingsOpen) return
    let active = true
    setReady(false); setSettings(null)
    loadAiSettings().then(s => {
      if (!active) return
      setSettings(s); setReady(s.modelSelectionSupported === true)
      form.setFieldsValue({ agentId: s.agentId || 'codex', model: s.model, codexExe: s.codexExe, agentConfigs: s.agentConfigs, coverSource: s.coverSourceSelectionSupported === true ? 'douyin_recommended' : 'local' })
      setError(s.modelSelectionSupported ? '' : '当前版本尚未支持模型选择，请等活动任务结束后更新再开始。')
    }).catch(e => { if (active) setError(errorText(e)) })
    return () => { active = false }
  }, [open, settingsOpen, form])
  async function start() {
    setBusy(true); setError('')
    try {
      const value = await form.validateFields()
      const { agentId, model, version, target: endpoint, instruction, coverSource: source } = value
      if (source === 'douyin_recommended' && !settings?.coverSourceSelectionSupported) throw new Error('当前版本尚未支持抖音推荐封面，请更新后再开始。')
      await api('/ai/tasks', 'POST', { projectId: detail.projectId, episode: detail.episode, version, target: endpoint, instruction, agentId, model: model || '', coverSource: source })
      onStarted(); onClose()
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <Drawer title="运行本集工作流" open={open} onClose={onClose} size={500} extra={<Button icon={<Settings size={14} />} onClick={onSettings}>AI 设置</Button>}>
    <div className="dm-run-context"><Bot size={28} /><div><h3>{detail.projectName}</h3><p>{detail.episode} · 已选 {detail.selection.items.length} 条原片</p></div></div>
    <p className="dm-muted">从真实工作流的下一步继续，衔接原片、转写、字幕、音量、剪辑、封面和发布核验。</p>
    <p className="dm-muted">不同剧目、不同集数可并行制作；同一集同时只运行一个任务。制作完成后，发布按账号自动排队。</p>
    {settings && !selectedReady && <Alert type="warning" showIcon title="AI 执行器尚未配置" action={<Button size="small" onClick={onSettings}>配置</Button>} />}
    {error && <Alert type="error" showIcon title={error} />}
    <Form layout="vertical" form={form} className="dm-form"><Form.Item label="后期版本" name="version" rules={[{ required: true, pattern: /^v\d{3,}$/, message: '请填写 v001 这样的明确版本' }]} extra="已有版本从下一步继续；修改素材或剪辑方案须使用新版本。"><Input /></Form.Item>
      <AiModelFields form={form} enabled={open && !settingsOpen && !!settings?.modelSelectionSupported} agents={settings?.agents} />
      <Form.Item label="执行到哪一步" name="target"><Radio.Group options={[{ value: 'review', label: '完成制作，停在待发布' }, { value: 'publish', label: '完成制作并发布到抖音' }]} /></Form.Item>
      <Form.Item label="发布封面" name="coverSource" extra={coverSource === 'douyin_recommended' ? '发布时选推荐第一张图，分别应用为横、竖封面；制作阶段跳过本地封面生成。' : '复用本地横、竖封面，缺失时 AI 自动补齐。'}>
        <Select aria-label="工作流封面来源" options={coverSourceOptions.map(option => ({ ...option, disabled: option.value === 'douyin_recommended' && !settings?.coverSourceSelectionSupported }))} />
      </Form.Item>
      <Form.Item name="instruction" label="本次制作要求"><Input.TextArea rows={5} placeholder="例如：沿用本剧音量标准，保留完整对白，使用已选原片。" maxLength={12000} showCount /></Form.Item>
    </Form>
    {target === 'publish' && <Alert type="info" showIcon title="制作完成后自动排队发布" description="沿用本剧账号、合集与封面配置，轮到后自动继续原会话。Agent 必须支持会话续跑；Chrome 发布依次执行，验证码需要你在 Chrome 中完成。结果以创作者中心核验为准；Codex 核验已发布后自动清理其会话，其他 Agent 保留会话。" />}
    <Button className="dm-run-button" type="primary" size="large" icon={<Play size={16} />} loading={busy} disabled={!ready || !selectedReady} onClick={() => void start()}>{target === 'publish' ? '制作并发布到抖音' : '制作到待发布'}</Button>
  </Drawer>
}

export function Tasks({ tasks, reload, initialTaskId = '', onOpenShots, onPublicationConfirmed, schedulesOnly = false }: { tasks: AiTask[]; reload: () => void; initialTaskId?: string; onOpenShots: (task: AiTask) => void; onPublicationConfirmed?: () => void; schedulesOnly?: boolean }) {
  const [selected, setSelected] = useState(initialTaskId)
  const current = tasks.find(x => x.id === selected) || tasks[0]
  const unsubmittedPause = current?.publishQueue?.state === 'paused' && current.publishQueue.releaseReason === 'not_submitted'
  const [events, setEvents] = useState<Event[]>([])
  const [instruction, setInstruction] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [resumeForm] = Form.useForm()
  const [publicationForm] = Form.useForm()
  const [markTask, setMarkTask] = useState<AiTask | null>(null)
  const [markError, setMarkError] = useState('')
  const [handoff, setHandoff] = useState<PublicationHandoff | null>(null)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [managerActionError, setManagerActionError] = useState<{ taskId: string; detail: string } | null>(null)
  const desktopPublication = !!current && needsDesktopPublication(current)
  const managerTask = current?.publishChannel === 'manager'
  const preparation = current?.browserPreparation
  const managerAccount = current?.publishQueue?.account || current?.schedule?.snapshot.account || preparation?.account
  const managerAccountBlocked = managerTask && current?.stage === 'browser_account'
  const selectedTopics = preparation?.topicSelection?.selected ?? []
  const topicsText = selectedTopics.length
    ? selectedTopics.map(({ name, count }) => `#${name}（${count}）`).join('、')
    : preparation?.tags?.map(tag => `#${tag}`).join('、')
  const managerClicked = !!preparation && (!!preparation.clickAttemptedAt || (preparation.publishClickCount || 0) > 0 || preparation.state === 'publishing' || preparation.state === 'unverified')
  const managerConfirmed = managerTask && current?.stage === '已确认，正在发布'
  const manualPublished = !!current?.manualPublication
  const managerPreparing = managerTask && !managerConfirmed && ['starting', 'queued_for_publish'].includes(current?.status || '')
  const managerAwaiting = managerTask && current?.status === 'needs_user' && preparation?.state === 'awaiting_publish_confirm' && !managerClicked
  const managerCanRetry = managerTask && !managerClicked && !managerPreparing && ['blocked', 'interrupted', 'failed'].includes(current?.status || '')
  const managerCanAbandon = managerTask && !managerClicked && !managerPreparing && !!preparation
    && ['needs_user', 'blocked', 'interrupted', 'failed'].includes(current?.status || '')
    && !['published', 'abandoned'].includes(preparation.state)
  const managerCopyFilling = managerTask && current?.copyFill?.state === 'running' && isActive(current.status)
  const managerAfterPrepare = current?.autoPublish ? '准备完成后按原授权自动点击发布一次并核验。' : '准备完成后等待你确认发布。'
  // A non-codex executor stalled at browser_connection never opened Chrome, so nothing was submitted;
  // it can switch onto the manager Chrome even though the schedule dispatch already set `attempted`.
  const managerRescuable = !!current && !managerTask && current.target === 'publish' && !current.manualPublication && !current.sessionCleanup
    && !isActive(current.status) && current.status !== 'completed' && current.status !== 'scheduled_for_publish'
    && current.status !== 'schedule_cancelled' && current.stage === 'browser_connection'
  // A non-codex executor stalled at browser_connection can never open Chrome through its own connection,
  // so retrying the same session only re-fails; in that case the manager rescue replaces the resume action.
  // Codex browser stalls (login, permission, transient host loss) keep their resume/handoff path untouched.
  const executorIsCodex = (current?.agentId || current?.settings?.agentId || 'codex') === 'codex'
  const managerOnlyRescue = managerRescuable && !executorIsCodex && !desktopPublication && current?.stage === 'browser_connection'
  const [coverSourceSupported, setCoverSourceSupported] = useState(false)
  const canChooseCoverSource = !!current && ['review', 'publish'].includes(current.target) && !current.schedule && !current.publishQueue?.attempted
    && current.publishQueue?.state !== 'held' && current.publishQueue?.state !== 'done'
  // A manager task that failed before clicking still needs a way to record a publication the user
  // finished by hand in the creator center; the backend already accepts that confirmation.
  const canMarkPublished = current?.target === 'publish' && !isActive(current.status) && !current.manualPublication && !current.sessionCleanup
    && (current.publishQueue ? current.publishQueue.state !== 'done' : current.phase === 'publication' && current.status !== 'completed')
  const canResumePublication = !!current && !managerTask && current.target === 'publish' && current.phase === 'publication'
    && !isActive(current.status) && !!current.sessionId && !current.manualPublication && !current.sessionCleanup
    && current.status !== 'completed' && current.publishQueue?.state !== 'done'
    && current.agentCapabilities?.resume !== false
    && !(current.schedule && ['scheduled_for_publish', 'schedule_missed', 'schedule_cancelled'].includes(current.status))
  const cursor = useRef(0)
  useEffect(() => { setSelected(initialTaskId) }, [initialTaskId])
  useEffect(() => {
    if (!current || isActive(current.status) || !current.sessionId) return
    resumeForm.setFieldsValue({ agentId: current?.agentId || current?.settings?.agentId || 'codex',
      model: current?.model || current?.settings?.model || '', codexExe: current?.settings?.codexExe,
      agentExe: current?.settings?.agentExe, agentArgs: current?.settings?.agentArgs, coverSource: current.coverSource || 'local' })
  }, [current?.id, current?.model, current?.status, current?.coverSource, resumeForm])
  useEffect(() => {
    let active = true
    setCoverSourceSupported(false)
    if (canChooseCoverSource && current && !isActive(current.status)) {
      loadAiSettings().then(settings => { if (active) setCoverSourceSupported(settings.coverSourceSelectionSupported === true) }).catch(() => {})
    }
    return () => { active = false }
  }, [current?.id, current?.status, canChooseCoverSource])
  useEffect(() => {
    let active = true, pending = false
    cursor.current = 0; setEvents([]); setError('')
    async function poll() {
      if (!current || pending) return
      pending = true
      try {
        const result = await api<{ events: Event[]; cursor: number }>(`/ai/tasks/${current.id}/events?after=${cursor.current}`)
        if (active) { cursor.current = result.cursor; setEvents(old => [...old, ...result.events].slice(-500)); setError('') }
      } catch (e) { if (active) setError(errorText(e)) } finally { pending = false }
    }
    void poll()
    const stop = setVisibleInterval(() => void poll(), 2500)
    return () => { active = false; stop() }
  }, [current?.id, current?.sessionCleanup?.state])
  async function action(kind: 'resume' | 'stop' | 'cleanup-session') {
    if (!current) return
    setBusy(true)
    try {
      const settings = kind === 'resume' ? await loadAiSettings() : null
      if (kind === 'resume' && !settings?.modelSelectionSupported) {
        throw new Error('当前版本尚未支持模型选择，请更新后再继续原会话。')
      }
      const values = kind === 'resume' ? await resumeForm.validateFields() : null
      const source = canChooseCoverSource && coverSourceSupported ? values?.coverSource : undefined
      if (source === 'douyin_recommended' && !settings?.coverSourceSelectionSupported) throw new Error('当前版本尚未支持抖音推荐封面，请更新后再继续。')
      const result = await api<AiTask>(`/ai/tasks/${current.id}/${kind}`, 'POST', kind === 'resume' ? { instruction, model: values.model || null, coverSource: source } : undefined)
      if (kind === 'cleanup-session' && result.sessionCleanup?.state === 'failed') message.warning('清理尚未完成，请查看任务中的原因。')
      setInstruction(''); reload()
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  async function managerAction(kind: 'prepare' | 'confirm' | 'abandon') {
    if (!current) return
    setManagerActionError(null)
    setBusy(true)
    try {
      const expectedUpdatedAt = current.updatedAt || current.createdAt
      const result = await api<AiTask>(`/ai/tasks/${current.id}/browser-${kind}`, 'POST',
        kind === 'abandon' ? { expectedUpdatedAt, reason: '用户放弃本次管理器发布准备' } : { expectedUpdatedAt })
      if (kind === 'confirm') message.success('已确认发布，正在点击一次并读取创作者中心结果；请勿重复操作')
      else if (kind === 'abandon') message.success('已放弃本次准备，尚未点击发布；发布队列占用已释放')
      else message.success(result.message)
      setConfirmOpen(false); reload()
    } catch (e) {
      setManagerActionError({ taskId: current.id, detail: errorText(e) })
      setConfirmOpen(false); reload()
    } finally { setBusy(false) }
  }
  async function managerRescue() {
    if (!current) return
    setBusy(true)
    try {
      await api<AiTask>(`/ai/tasks/${current.id}/manager-publish`, 'POST',
        { expectedUpdatedAt: current.updatedAt || current.createdAt })
      message.success('已切换到管理器专用 Chrome 发布通道，正在准备发布页')
      reload()
    } catch (e) { message.error(errorText(e)); reload() } finally { setBusy(false) }
  }
  async function launchManagerChannel() {
    setBusy(true)
    try {
      // A submission made by the earlier shared-browser channel can only be reviewed in that browser.
      const account = managerClicked && !preparation?.accountProfile ? undefined : managerAccount
      const channel = await api<BrowserChannel>('/ai/browser-channel/launch', 'POST', account ? { account } : undefined)
      if (channel.identityStatus === 'mismatch' || channel.identityStatus === 'unverified') {
        message.warning(channel.message || '请在打开的 Chrome 中核对抖音账号')
      } else {
        message.success(account ? `已打开「${account}」的发布 Chrome` : '已打开管理器发布 Chrome')
      }
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  function openManualPublication() {
    if (!current) return
    publicationForm.resetFields(); setMarkError(''); setMarkTask(current)
  }
  async function markPublished() {
    if (!markTask) return
    setBusy(true); setMarkError('')
    try {
      const values = await publicationForm.validateFields()
      await api<AiTask>(`/ai/tasks/${markTask.id}/mark-published`, 'POST', {
        version: markTask.version, expectedUpdatedAt: markTask.updatedAt || markTask.createdAt,
        url: values.url || '', note: values.note || '',
      })
      setMarkTask(null); reload(); onPublicationConfirmed?.()
      message.success('已标记为已发布，后续发布任务可继续')
    } catch (e) { setMarkError(errorText(e)) } finally { setBusy(false) }
  }
  async function prepareHandoff() {
    if (!current) return
    setBusy(true)
    try { setHandoff(await api<PublicationHandoff>(`/ai/tasks/${current.id}/publication-handoff`)) }
    catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  async function openHandoff() {
    if (!handoff) return
    setBusy(true)
    try {
      await navigator.clipboard.writeText(handoff.prompt)
      await api(`/ai/tasks/${handoff.taskId}/publication-handoff`, 'POST', { expectedUpdatedAt: handoff.expectedUpdatedAt, sessionId: handoff.threadId })
      message.success('已复制指令并打开原聊天；发送指令后由 Codex 桌面继续核对和发布')
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  if (!tasks.length) return schedulesOnly ? <EmptySchedules /> : <div className="dm-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有 AI 制作任务" /><p className="dm-muted">打开一集，点击“AI 制作”即可开始。</p></div>
  return <div className="dm-task-layout"><aside className="dm-task-list">{tasks.map(task => <button key={task.id} className={`dm-task-row ${current?.id === task.id ? 'active' : ''}`} onClick={() => setSelected(task.id)}><strong>{task.projectName}</strong><span>{task.episode} · {task.shot ? `${task.shot.unit} · ` : ''}{task.version === 'all' ? '全部原片版本' : task.version}</span>{task.shot && <span>单镜头返修</span>}{task.target === 'download' && <span>下载原片到本地</span>}{task.publishChannel === 'manager' && <span>{task.schedule ? '定时 · 管理器发布' : '管理器发布'}</span>}{task.schedule && <span>定时发布 · {publishTimeText(task.schedule.publishAt)}</span>}<Tag color={isActive(task.status) ? 'processing' : undefined}>{taskStatusLabel(task)}</Tag><small>{new Date(task.createdAt).toLocaleString('zh-CN')}</small></button>)}</aside>{current && <main className="dm-task-body"><div className="dm-task-header"><div><h2 title={`${current.projectName} · ${current.episode}${current.shot ? ` · ${current.shot.unit}` : ''}`}>{current.projectName} · {current.episode}{current.shot ? ` · ${current.shot.unit}` : ''}</h2><p className="dm-muted">{current.version === 'all' ? '全部原片版本' : current.version} · {current.target === 'download' ? '下载原片到本地' : current.target === 'shot_revision' ? '单镜头返修' : current.publishChannel === 'manager' ? '管理器 Chrome 发布' : current.schedule ? '定时发布已有成片' : current.target === 'publish' ? '制作并发布' : '制作到待发布'}</p></div><Tag>{taskStatusLabel(current)}</Tag></div>
    <p className="dm-muted">{managerTask ? '执行器：管理器专用 Chrome · 只用于发布页 · 封面：抖音 AI 智能推荐首图' : `执行器：${executorText(current.agentId || current.settings?.agentId)} · 模型：${current.model || current.settings?.model || '沿用执行器配置'}`}</p>
    {current.coverSource && <Tag>{coverSourceOptions.find(option => option.value === current.coverSource)?.label}</Tag>}
    {!!current.versionTransitions?.length && <Alert showIcon type="info" title="已衔接当前采用成片" description={`原任务 ${current.versionTransitions[0].fromVersion} 已衔接至 ${current.version}，继续使用原会话；旧版本及其质检记录保留。`} />}
    <TaskScheduleControls task={current} reload={reload} />
    {current.shot && <div className="dm-revision-context"><div className="dm-inline"><strong>{current.shot.unit} · {current.shot.version} → {current.version}</strong><Button size="small" onClick={() => onOpenShots(current)}>返回分镜选片</Button></div><p>{current.instruction}</p></div>}
    {current.download && <div className="dm-revision-context"><div className="dm-inline"><strong>{current.download.scope === 'file' ? `${current.download.items[0]?.unit} · ${current.version}` : '本集已有原片'}</strong><Button size="small" onClick={() => onOpenShots(current)}>返回分镜选片</Button></div><p className="dm-muted">仅补下载和校验已有视频，保留原版本与 take；部分失败时可继续原下载会话。</p></div>}
    <Alert showIcon type={current.status === 'failed' ? 'error' : ['needs_user', 'blocked', 'waiting_for_input'].includes(current.status) ? 'warning' : 'info'} title={current.status === 'waiting_for_input' ? '请处理下方请求' : stageText(current.stage)} description={current.message}
      action={<Space>
        {canResumePublication && !managerOnlyRescue && <Button type="primary" icon={<Play size={14} />} loading={busy} onClick={() => void (desktopPublication ? prepareHandoff() : action('resume'))}>{desktopPublication ? '在 Codex 桌面继续' : '继续发布'}</Button>}
        {managerRescuable && <Button type={(canResumePublication && !managerOnlyRescue) ? 'default' : 'primary'} icon={<Chrome size={14} />} loading={busy} onClick={() => void managerRescue()}>改用管理器发布</Button>}
      </Space>} />
    {managerTask && <Alert showIcon
      type={manualPublished || preparation?.state === 'published' ? 'success' : managerCopyFilling ? 'info' : managerClicked ? 'warning' : managerAwaiting ? 'info' : preparation?.state === 'failed' || current.status === 'blocked' ? 'error' : 'info'}
      title={manualPublished ? '已发布（人工确认）' : managerAccountBlocked ? '抖音账号待核对' : managerCopyFilling ? 'AI 正在补齐发布文案'
        : managerAwaiting ? '发布页已准备完成，等待你确认' : managerConfirmed || preparation?.state === 'publishing' ? '已确认，正在点击发布并核验' : preparation?.state === 'published' ? '已点击发布并完成核验' : preparation?.state === 'unverified' ? '发布结果待人工核对' : preparation?.state === 'failed' ? '管理器发布准备失败' : preparation?.state === 'abandoned' ? '已放弃本次准备' : managerPreparing ? (current.status === 'queued_for_publish' ? '已排队等待发布' : '正在准备管理器发布页') : '管理器 Chrome 发布'}
      description={<>
        {managerCopyFilling && <p>AI 正在登记本版发布标题、简介与话题。补齐后自动准备发布页。</p>}
        {managerAccount && <p>计划发布账号：{managerAccount}{preparation?.title ? ` · 标题：${preparation.title}` : ''}</p>}
        {preparation?.topicSelection && (selectedTopics.length
          ? <div className="dm-task-topics"><span>抖音话题及热度</span>{selectedTopics.map(topic => <Tag key={topic.name}>#{topic.name}（{topic.count}）</Tag>)}</div>
          : <p>{topicsText ? `沿用原话题：${topicsText}` : '发布页没有找到可采用的话题。'}</p>)}
        {preparation?.collection && !preparation.collectionWarning && <p>合集：已选择「{preparation.collection}」。</p>}
        {preparation?.collectionWarning && <p>{preparation.collectionWarning}</p>}
        {preparation?.coverSelection && <p>封面：{preparation.coverSelection.method === 'douyin_ai_recommendation' ? '已用抖音 AI 智能推荐第一张图设置横、竖封面' : '已设置横、竖封面'}。</p>}
        {preparation?.coverSelection?.warning && <p>封面编辑器未确认完成，但发布页已显示横、竖封面；本次继续准备，提示已记录。</p>}
        {preparation?.draft?.state === 'saved' && <p>受阻前的填写已存入抖音草稿；点“重新准备”会优先续用该草稿，不再重传成片。</p>}
        {(preparation?.draft?.state === 'unverified' || preparation?.draft?.state === 'failed') && <p>未能确认抖音草稿已保存；点“重新准备”会先尝试续用当前页面，不行再重新上传。</p>}
        {preparation?.resumedFrom && <p>本次准备已续用上次的发布草稿。</p>}
        {managerAwaiting && <p>成片、文案与封面已填写，尚未点击发布。请核对 Chrome 页面与截图后确认；确认后只会点击一次发布按钮。</p>}
        {managerAccountBlocked && <p>{current.message}</p>}
        {!preparation?.state && !managerAccountBlocked && <p>{current.status === 'queued_for_publish'
          ? `本集还在发布队列中等待，尚未开始准备。轮到后会打开任务账号的 Chrome。${managerAfterPrepare}`
          : `管理器会打开任务账号的 Chrome，核对身份并准备发布页。${managerAfterPrepare}`}</p>}
        {manualPublished && <p>你已人工核对创作者中心并登记发布结果，发布队列已释放。</p>}
        {managerClicked && !preparation?.verification && !manualPublished && <p>已有发布点击记录，请先在 Chrome 的作品管理中核对结果，不要重复点击发布。</p>}
        {preparation?.verification?.url && <p><a href={preparation.verification.url} target="_blank" rel="noreferrer">打开创作者中心作品管理</a></p>}
        {preparation?.lastError && !managerCopyFilling && !managerAccountBlocked && <p>{preparation.lastError}</p>}
      </>}
      action={<Space>
        {managerAwaiting && <Button type="primary" icon={<Chrome size={14} />} loading={busy} onClick={() => setConfirmOpen(true)}>确认发布</Button>}
        {managerCanRetry && <Button type="primary" icon={<RotateCcw size={14} />} loading={busy} onClick={() => void managerAction('prepare')}>重新准备</Button>}
        {managerAccountBlocked && managerAccount && <Button loading={busy} onClick={() => void launchManagerChannel()}>打开此账号的 Chrome</Button>}
        {managerCanAbandon && <Button loading={busy} onClick={() => void managerAction('abandon')}>放弃本次准备</Button>}
        {managerClicked && !preparation?.verification && !manualPublished && <Button loading={busy} onClick={() => void launchManagerChannel()}>打开发布 Chrome</Button>}
        {canMarkPublished && <Button icon={<Check size={14} />} disabled={busy} onClick={openManualPublication}>手动标记已发布</Button>}
      </Space>} />}
    {managerActionError?.taskId === current.id && <Alert type="error" showIcon title="操作未完成" description={managerActionError.detail} />}
    {desktopPublication && !managerTask && <Alert type="warning" showIcon title="后台发布通道未连接浏览器"
      description="当前外部执行器没有浏览器访问宿主，重新运行同一连接不能接通 Chrome。可打开本任务的原 Codex 桌面聊天并发送接管指令，沿用原成片、账号、封面选择和发布记录。管理器保留发布队列，只有真实回执核验后才更新结果。"
      action={<Button size="small" loading={busy} onClick={() => void action('resume')}>通道恢复后重试后台</Button>} />}
    <Modal title="在 Codex 桌面继续本集发布" open={!!handoff} onCancel={() => { if (!busy) setHandoff(null) }}
      onOk={() => void openHandoff()} okText="复制指令并打开原聊天" cancelText="关闭" confirmLoading={busy} width={720}>
      <p>在打开的原聊天中粘贴并发送下方指令。打开聊天不会自动提交任务或发布作品；本页保留队列，返回后刷新读取真实发布回执。</p>
      <Input.TextArea aria-label="Codex 桌面发布接管指令" value={handoff?.prompt || ''} readOnly rows={10} />
    </Modal>
    <Modal title="确认点击发布" open={confirmOpen} onCancel={() => { if (!busy) setConfirmOpen(false) }}
      onOk={() => void managerAction('confirm')} okText="确认并点击发布" cancelText="取消" confirmLoading={busy} okButtonProps={{ danger: true }}>
      {current && <p><strong>{current.projectName} · {current.episode} · {current.version}</strong>{preparation?.account && ` · 账号：${preparation.account}`}</p>}
      <Alert type="warning" showIcon title="将真实点击一次发布按钮" description="点击后作品会提交到抖音，无法在管理器内撤回。如出现登录、验证码或安全验证，管理器会停在现场等待人工处理；无论结果如何都不要重复点击发布。" />
      {preparation?.title && <p>标题：{preparation.title}</p>}
      {topicsText && <p>话题：{topicsText}</p>}
      <p className="dm-muted">封面：抖音 AI 智能推荐第一张图（横、竖）。</p>
    </Modal>
    {current.manualPublication && <Alert showIcon type="success" title="已手动标记为已发布"
      description={<>{`确认时间：${new Date(current.manualPublication.confirmedAt).toLocaleString('zh-CN')}。账号：${current.manualPublication.account}。原会话与发布记录已保留。`}{current.manualPublication.url && <p><a href={current.manualPublication.url} target="_blank" rel="noreferrer">查看已发布作品</a></p>}{current.manualPublication.note && <p>{current.manualPublication.note}</p>}</>} />}
    {current.sessionCleanup && <Alert showIcon type={current.sessionCleanup.state === 'completed' ? 'success' : current.sessionCleanup.state === 'failed' ? 'warning' : 'info'}
      title={current.sessionCleanup.state === 'completed' ? '发布完成，Codex 会话与缓存已清理' : current.sessionCleanup.state === 'failed' ? '发布完成，会话清理需要处理' : '发布完成，正在清理 Codex 会话'}
      description={current.sessionCleanup.state === 'completed' ? '发布会话已归档并永久删除，执行日志缓存已清理；本页任务摘要与该集发布回执保留。' : current.sessionCleanup.state === 'failed' ? current.sessionCleanup.lastError : '正在归档、删除本次发布会话并清理执行缓存。'}
      action={current.sessionCleanup.state === 'failed' && <Button loading={busy} onClick={() => void action('cleanup-session')}>重试清理</Button>} />}
    {(current.agentId || current.settings?.agentId || 'codex') === 'codex' && !current.manualPublication && !current.sessionCleanup && current.target === 'publish' && current.status === 'completed' && current.sessionId && (!current.publishQueue || current.publishQueue.state === 'done') && <Button loading={busy} onClick={() => void action('cleanup-session')}>清理已发布的 Codex 会话</Button>}
    {managerTask && current.publishQueue && <Alert showIcon type={current.publishQueue.state === 'done' ? 'success' : 'info'}
      title={`管理器发布队列 · ${current.publishQueue.account}`}
      description={current.status === 'queued_for_publish'
        ? (current.publishQueue.waitingFor ? `正在等待 ${current.publishQueue.waitingFor} 完成发布或核对。轮到后自动准备本集。${managerAfterPrepare}` : `轮到后自动准备本集发布页。${managerAfterPrepare}`)
        : current.publishQueue.state === 'done' ? '发布队列已释放，后续任务可继续。'
          : current.publishQueue.state === 'held' ? (current.publishQueue.holdsChannel === false ? '本任务当前未占用发布队列。'
            : `本任务占用发布队列，其他发布任务会等待。${managerAfterPrepare}`)
            : current.publishQueue.state === 'paused'
              ? (managerAccountBlocked ? '已暂停本任务并释放发布队列。' : '已放弃本次准备，发布队列占用已释放；成片与工作流保留。')
              : '发布队列状态已更新。'} />}
    {current.publishQueue && !managerTask && <Alert showIcon type={current.publishQueue.state === 'held' || unsubmittedPause ? 'warning' : 'info'}
      title={current.status === 'queued_for_publish' ? `发布队列${current.publishQueue.position ? ` · 第 ${current.publishQueue.position} 位` : ''}` : current.publishQueue.state === 'held' ? '发布现场已保留' : unsubmittedPause ? '发布前暂停，已让出队列' : '发布账号'}
      description={<>{`账号：${current.publishQueue.account}。`}{current.status === 'queued_for_publish' && (current.publishQueue.notBefore ? ` 原工作流冷却至 ${new Date(current.publishQueue.notBefore).toLocaleString('zh-CN')}，到时自动继续。` : current.publishQueue.waitingFor ? ` 正在等待 ${current.publishQueue.waitingFor} 完成发布或核对，轮到后自动继续。` : ' 轮到后自动继续原会话，无需再次点击发布。')}{current.publishQueue.state === 'held' && ' 请继续原会话处理验证或核对提交结果；后续发布会等待，其他集数仍可制作。'}{unsubmittedPause && ' 本任务尚未点击发布，暂停原因见上方；后续排队任务可自动继续。本任务的原会话与草稿保留，处理后可继续原会话。'}</>} />}
    {current.transport !== 'app-server' && current.transport !== 'acp' && /只读|read.only|授权/.test(current.message) && <Alert type="warning" showIcon title="这条记录来自旧版非交互执行器" description="旧版无法在管理端展示授权请求，可能直接返回未获批准；这不证明你点过拒绝。更新后点击“继续原会话”，新的授权请求会显示在本页，历史记录保留。" />}
    {current.execution && <p className="dm-muted">{current.transport === 'acp' ? 'ACP 权限与沙箱由当前 Agent 管理；完全访问开启时自动处理工具许可，关闭时在本任务内处理授权请求。' : current.execution.fullAccess ? '完全访问已开启：文件和命令访问已授权；登录、验证码及需要补充的信息仍会提示。' : '权限范围：本剧目录可写；其他目录和网站访问会单独确认。'}</p>}
    {current.permissionIssue && <Alert type="warning" showIcon title="浏览器访问权限未获批准" description={`${current.permissionIssue.message} ${current.permissionIssue.origins.join('、')}`} />}
    <ApprovalRequests taskId={current.id} active={isActive(current.status)} onAnswered={reload} />
    <div className="dm-inline"><p className="dm-muted">{managerTask ? '这里记录管理器发布过程；发布结果以创作者中心回执与工作流记录为准。' : '这里记录 AI 执行过程；作品发布状态请查看该集的工作流与真实发布回执。'}</p>{isDesktopRuntime() && current.logPath && <Button size="small" onClick={() => void openPath(current.logPath!)}>任务日志</Button>}</div>
    {error && <Alert type="error" title={error} />}
    <div className="dm-task-events">{events.length ? events.map((event, index) => <div className={`dm-task-event ${event.kind}`} key={index}><time>{new Date(event.at).toLocaleTimeString('zh-CN')}</time><div>{event.text}</div></div>) : <p className="dm-muted">{current.status === 'queued_for_publish' ? managerTask ? '正在等待发布队列，轮到后自动准备发布页。' : '制作已完成，正在等待发布队列。' : isActive(current.status) ? managerTask ? '等待管理器 Chrome 返回进度…' : '等待 Agent 返回执行进度…' : '本轮没有可显示的执行消息，请查看上方结果或任务日志。'}</p>}</div>
    {!current.manualPublication && !current.sessionCleanup && !managerTask && !isActive(current.status) && current.sessionId && !(current.schedule && ['scheduled_for_publish', 'schedule_missed', 'schedule_cancelled'].includes(current.status)) && <Form layout="vertical" form={resumeForm} className="dm-form"><AiModelFields form={resumeForm} enabled lockedAgent resume agents={[{ id: current.agentId || current.settings?.agentId || 'codex', name: executorText(current.agentId || current.settings?.agentId) }]} />
      {canChooseCoverSource && <Form.Item name="coverSource" label="发布封面"><Select aria-label="续跑封面来源" disabled={busy || !coverSourceSupported} options={coverSourceOptions} /></Form.Item>}
    </Form>}
    {managerTask && !current.manualPublication && !current.sessionCleanup && (managerPreparing || (managerCopyFilling && ['running', 'waiting_for_input'].includes(current.status))) && <div className="dm-task-controls"><Button danger icon={<Square size={14} />} loading={busy} onClick={() => void action('stop')}>{managerCopyFilling ? '停止 AI 补齐文案' : current.status === 'queued_for_publish' ? '取消管理器发布排队' : '停止管理器发布准备（尚未点击发布）'}</Button></div>}
    {!current.manualPublication && !current.sessionCleanup && !managerTask && <div className="dm-task-controls">{current.schedule && (!current.sessionId || ['scheduled_for_publish', 'schedule_missed', 'schedule_cancelled'].includes(current.status)) && !isActive(current.status) ? null : isActive(current.status) ? <Button danger icon={<Square size={14} />} loading={busy} onClick={() => void action('stop')}>{current.sessionRecovery?.state === 'waiting' ? '停止自动恢复' : current.schedule && current.phase === 'cover_preparation' ? '取消预约并停止补封面' : current.status === 'queued_for_publish' ? '取消发布排队' : '停止 AI 执行'}</Button> : <><Input.TextArea aria-label="续跑补充说明" value={instruction} onChange={e => setInstruction(e.target.value)} rows={2} placeholder={current.schedule ? current.phase === 'cover_preparation' ? '可选：补充封面要求；完成后仍等待预约时间' : '可选：补充发布或核验要求，保留原会话与已提交记录' : current.target === 'publish' ? '可选：补充要求；留空即可继续制作、自动排队发布与核验' : '补充说明，或在完成登录 / 验证后继续原会话'} maxLength={12000} />{!canResumePublication && <Button type="primary" icon={<RotateCcw size={14} />} loading={busy} disabled={!current.sessionId || current.agentCapabilities?.resume === false} onClick={() => void action('resume')}>{current.schedule ? current.phase === 'cover_preparation' ? '继续补齐封面' : '继续发布与核验' : current.target === 'publish' ? '继续制作并发布' : '继续原会话'}</Button>}</>}</div>}
    {canMarkPublished && !managerTask && <Dropdown menu={{ items: [{ key: 'manual', icon: <Check size={14} />, label: '手动标记已发布' }],
      onClick: openManualPublication }}><Button type="text" size="small" disabled={busy}>其他处理</Button></Dropdown>}
    <Modal title="手动标记已发布" open={!!markTask} onCancel={() => { if (!busy) setMarkTask(null) }}
      onOk={() => void markPublished()} okText="确认已发布" cancelText="取消" confirmLoading={busy}>
      {markTask && <p><strong>{markTask.projectName} · {markTask.episode} · {markTask.version}</strong>{markTask.publishQueue?.account && ` · 账号：${markTask.publishQueue.account}`}</p>}
      <p>确认这集已在浏览器发布完成后，将同步本集状态、结束当前任务并放行后续发布。</p>
      {markTask?.publishChannel === 'manager' && !(markTask.browserPreparation?.clickAttemptedAt || (markTask.browserPreparation?.publishClickCount || 0) > 0)
        && <Alert type="warning" showIcon title="管理器还没有发布点击记录"
          description="只有你已在抖音创作者中心（包括手动打开的发布页）确认本集作品真实发布后，才登记已发布。登记后任务结束并释放发布队列，管理器不会再自动点击发布。" />}
      <Form form={publicationForm} layout="vertical">
        <Form.Item name="url" label="作品链接（可选）"><Input placeholder="可粘贴已发布作品的链接，也可留空" maxLength={2048} /></Form.Item>
        <Form.Item name="note" label="备注（可选）"><Input.TextArea placeholder="例如：已在抖音创作者中心确认发布成功" maxLength={2000} rows={2} /></Form.Item>
      </Form>
      {markError && <Alert showIcon type="error" title={markError} />}
    </Modal>
  </main>}</div>
}
