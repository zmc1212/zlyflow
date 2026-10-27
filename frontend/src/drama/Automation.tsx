import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Drawer, Empty, Form, Input, Modal, Radio, Tag, message } from 'antd'
import { Bot, Play, RotateCcw, Settings, Square } from 'lucide-react'
import { api, errorText, isActive, taskLabels, type AiSettings, type AiTask, type Detail, type Event } from './api'
import { isDesktopRuntime, openPath } from '../standalone/desktop'
import ApprovalRequests from './ApprovalRequests'

export function AiSettingsModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [form] = Form.useForm()
  const [settings, setSettings] = useState<AiSettings | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!open) return
    api<AiSettings>('/ai/settings').then(value => { setSettings(value); form.setFieldsValue(value); setError('') }).catch(e => setError(errorText(e)))
  }, [open, form])
  async function save() {
    setBusy(true)
    try { setSettings(await api<AiSettings>('/ai/settings', 'PUT', await form.validateFields())); message.success('AI 设置已保存'); onClose() } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <Modal title="AI 执行器设置" open={open} onCancel={onClose} onOk={() => void save()} confirmLoading={busy} okText="保存设置" cancelText="取消" width={650}>
    <p className="dm-muted">调用本机 Codex 执行现有 skill，沿用它已配置的模型供应商和登录状态。</p>
    {error && <Alert type="error" showIcon title={error} />}
    {settings && <Alert type={settings.ready ? 'success' : 'warning'} showIcon title={settings.ready ? '已找到 Codex 与工作流技能' : '请检查下方程序和技能路径'} description="WorkRally、图片生成和日常 Chrome 能力需要在 Codex 中已连接；无法访问时任务会显示所需处理。" />}
    <Form layout="vertical" form={form} className="dm-form"><Form.Item name="codexExe" label="Codex 程序路径"><Input placeholder="自动发现本机 codex.exe" /></Form.Item><Form.Item name="skillPath" label="local-drama-workflow 的 SKILL.md"><Input /></Form.Item><Form.Item name="model" label="模型（留空沿用 Codex 配置）"><Input placeholder="使用当前已配置模型" /></Form.Item></Form>
    <p className="dm-muted">管理端不保存 API Key 或 Cookie。模型沿用 Codex 配置；本剧与工程库可写，额外权限在任务页逐项确认。</p>
  </Modal>
}

export function WorkflowDrawer({ detail, open, settingsOpen, onClose, onStarted, onSettings }: { detail: Detail; open: boolean; settingsOpen: boolean; onClose: () => void; onStarted: () => void; onSettings: () => void }) {
  const [form] = Form.useForm()
  const [busy, setBusy] = useState(false)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState('')
  const target = Form.useWatch('target', form)
  useEffect(() => {
    if (open) {
      const latest = detail.workflows.at(-1)?.version || 'v001'
      form.setFieldsValue({ version: latest, target: 'review', instruction: '' })
    }
  }, [open, detail.episode, form])
  useEffect(() => {
    if (open && !settingsOpen) api<AiSettings>('/ai/settings').then(s => setReady(s.ready)).catch(e => setError(errorText(e)))
  }, [open, settingsOpen])
  async function start() {
    setBusy(true); setError('')
    try {
      const value = await form.validateFields()
      await api('/ai/tasks', 'POST', { projectId: detail.projectId, episode: detail.episode, ...value })
      onStarted(); onClose()
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <Drawer title="运行本集工作流" open={open} onClose={onClose} size={500} extra={<Button icon={<Settings size={14} />} onClick={onSettings}>AI 设置</Button>}>
    <div className="dm-run-context"><Bot size={28} /><div><h3>{detail.projectName}</h3><p>{detail.episode} · 已选 {detail.selection.items.length} 条原片</p></div></div>
    <p className="dm-muted">从真实工作流的下一步继续，衔接原片、转写、字幕、音量、剪辑、封面和发布核验。</p>
    {!ready && <Alert type="warning" showIcon title="AI 执行器尚未配置" action={<Button size="small" onClick={onSettings}>配置</Button>} />}
    {error && <Alert type="error" showIcon title={error} />}
    <Form layout="vertical" form={form} className="dm-form"><Form.Item label="后期版本" name="version" rules={[{ required: true, pattern: /^v\d{3,}$/, message: '请填写 v001 这样的明确版本' }]} extra="已有版本从下一步继续；修改素材或剪辑方案须使用新版本。"><Input /></Form.Item>
      <Form.Item label="执行到哪一步" name="target"><Radio.Group options={[{ value: 'review', label: '完成制作，停在待发布' }, { value: 'publish', label: '完成制作并发布到抖音' }]} /></Form.Item>
      <Form.Item name="instruction" label="本次制作要求"><Input.TextArea rows={5} placeholder="例如：沿用本剧音量标准，保留完整对白，使用已选原片。" maxLength={12000} showCount /></Form.Item>
    </Form>
    {target === 'publish' && <Alert type="info" showIcon title="将按本次选择执行真实发布" description="沿用本剧账号、合集与封面配置。验证码需要你在日常 Chrome 中完成；提交不等于发布成功，结果以创作者中心核验为准。" />}
    <Button className="dm-run-button" type="primary" size="large" icon={<Play size={16} />} loading={busy} disabled={!ready} onClick={() => void start()}>{target === 'publish' ? '制作并发布到抖音' : '制作到待发布'}</Button>
  </Drawer>
}

export function Tasks({ tasks, reload }: { tasks: AiTask[]; reload: () => void }) {
  const [selected, setSelected] = useState('')
  const current = tasks.find(x => x.id === selected) || tasks[0]
  const [events, setEvents] = useState<Event[]>([])
  const [instruction, setInstruction] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const cursor = useRef(0)
  useEffect(() => {
    let active = true, pending = false
    cursor.current = 0; setEvents([]); setError('')
    async function poll() {
      if (!current || pending) return
      pending = true
      try {
        const result = await api<{ events: Event[]; cursor: number }>(`/ai/tasks/${current.id}/events?after=${cursor.current}`)
        if (active) { cursor.current = result.cursor; setEvents(old => [...old, ...result.events]); setError('') }
      } catch (e) { if (active) setError(errorText(e)) } finally { pending = false }
    }
    void poll()
    const timer = window.setInterval(() => void poll(), 2500)
    return () => { active = false; window.clearInterval(timer) }
  }, [current?.id])
  async function action(kind: 'resume' | 'stop') {
    if (!current) return
    setBusy(true)
    try { await api(`/ai/tasks/${current.id}/${kind}`, 'POST', kind === 'resume' ? { instruction } : undefined); setInstruction(''); reload() } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  if (!tasks.length) return <div className="dm-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有 AI 制作任务" /><p className="dm-muted">打开一集，点击“AI 制作”即可开始。</p></div>
  return <div className="dm-task-layout"><aside className="dm-task-list">{tasks.map(task => <button key={task.id} className={`dm-task-row ${current?.id === task.id ? 'active' : ''}`} onClick={() => setSelected(task.id)}><strong>{task.projectName}</strong><span>{task.episode} · {task.version}</span><Tag color={isActive(task.status) ? 'processing' : undefined}>{taskLabels[task.status] || task.status}</Tag><small>{new Date(task.createdAt).toLocaleString('zh-CN')}</small></button>)}</aside>{current && <main className="dm-task-body"><div className="dm-task-header"><div><h2>{current.projectName} · {current.episode}</h2><p className="dm-muted">{current.version} · {current.target === 'publish' ? '制作并发布' : '制作到待发布'}</p></div><Tag>{taskLabels[current.status] || current.status}</Tag></div>
    <Alert showIcon type={current.status === 'failed' ? 'error' : ['needs_user', 'blocked', 'waiting_for_input'].includes(current.status) ? 'warning' : 'info'} title={current.status === 'waiting_for_input' ? '请处理下方请求' : current.stage || '执行状态'} description={current.message} />
    {current.transport !== 'app-server' && /只读|read.only|授权/.test(current.message) && <Alert type="warning" showIcon title="这条记录来自旧版非交互执行器" description="旧版无法在管理端展示授权请求，可能直接返回未获批准；这不证明你点过拒绝。更新后点击“继续原会话”，新的授权请求会显示在本页，历史记录保留。" />}
    {current.execution && <p className="dm-muted">权限范围：本剧目录与管理端工程库可写；额外目录、网络及网站访问按请求单独确认。</p>}
    {current.permissionIssue && <Alert type="warning" showIcon title="浏览器访问权限未获批准" description={`${current.permissionIssue.message} ${current.permissionIssue.origins.join('、')}`} />}
    <ApprovalRequests taskId={current.id} active={isActive(current.status)} onAnswered={reload} />
    <div className="dm-inline"><p className="dm-muted">这里记录 AI 执行过程；作品发布状态请查看该集的工作流与真实发布回执。</p>{isDesktopRuntime() && current.logPath && <Button size="small" onClick={() => void openPath(current.logPath!)}>任务日志</Button>}</div>
    {error && <Alert type="error" title={error} />}
    <div className="dm-task-events">{events.length ? events.map((event, index) => <div className={`dm-task-event ${event.kind}`} key={index}><time>{new Date(event.at).toLocaleTimeString('zh-CN')}</time><div>{event.text}</div></div>) : <p className="dm-muted">{isActive(current.status) ? '等待 Codex 返回执行进度…' : '本轮没有可显示的执行消息，请查看上方结果或任务日志。'}</p>}</div>
    <div className="dm-task-controls">{isActive(current.status) ? <Button danger icon={<Square size={14} />} loading={busy} onClick={() => void action('stop')}>停止 AI 执行</Button> : <><Input.TextArea aria-label="续跑补充说明" value={instruction} onChange={e => setInstruction(e.target.value)} rows={2} placeholder="补充说明，或在完成登录 / 验证后继续原会话" maxLength={12000} /><Button type="primary" icon={<RotateCcw size={14} />} loading={busy} disabled={!current.sessionId} onClick={() => void action('resume')}>继续原会话</Button></>}</div>
  </main>}</div>
}
