import { useEffect, useState } from 'react'
import { Alert, Button, Image, Input, Modal, Select, Spin, message } from 'antd'
import { ImagePlus } from 'lucide-react'
import { api, errorText, type Project, type ProjectCoverContext, type ProjectCoverResult } from './api'

const projectPath = (project: Project) => `/projects/${project.id}`

export default function ProjectCoverModal({ project, open, onClose, onGenerated }: {
  project: Project | null
  open: boolean
  onClose: () => void
  onGenerated: (project: Project) => void
}) {
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [context, setContext] = useState<ProjectCoverContext | null>(null)
  const [scriptId, setScriptId] = useState('')
  const [title, setTitle] = useState('')
  const [prompt, setPrompt] = useState('')

  async function fetchContext(nextScript = '', applyEditor = true) {
    if (!project) return
    setLoading(true); setError('')
    try {
      const query = nextScript ? `?scriptId=${encodeURIComponent(nextScript)}` : ''
      const value = await api<ProjectCoverContext>(`${projectPath(project)}/cover-context${query}`)
      setContext(value)
      if (applyEditor) {
        setScriptId(value.scriptId)
        setTitle(value.title)
        setPrompt(value.prompt)
      }
    } catch (e) {
      setError(errorText(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!open || !project) return
    setContext(null); setError(''); setScriptId(''); setTitle(''); setPrompt('')
    void fetchContext('', true)
    // Reload from disk each time the dialog opens.
  }, [open, project?.id])

  const canGenerate = !!context?.available && prompt.trim().length >= 20 && !busy

  async function generate() {
    if (!project || !context) return
    setBusy(true); setError('')
    try {
      const result = await api<ProjectCoverResult>(`${projectPath(project)}/cover`, 'POST',
        { scriptId, title, prompt })
      if (result.warning) message.warning(result.warning)
      else message.success(`已生成 ${result.version} 项目合集封面，项目卡已更新`)
      onGenerated(result.project)
      onClose()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return <Modal title={project ? `生成《${project.name}》项目封面` : '生成项目封面'}
    open={open} onCancel={() => !busy && onClose()} width={760} style={{ top: 24 }}
    styles={{ body: { maxHeight: 'calc(100vh - 190px)', overflowY: 'auto' } }}
    footer={[
      <Button key="cancel" disabled={busy} onClick={onClose}>取消</Button>,
      <Button key="generate" type="primary" loading={busy} disabled={!canGenerate}
        icon={<ImagePlus size={15} />} onClick={() => void generate()}>生成项目合集封面</Button>,
    ]}>
    {loading && !context ? <div className="dm-loading"><Spin description="正在读取本剧剧本并生成提示词…" /></div> : <>
      {error && <Alert type="error" showIcon closable title="无法生成项目封面" description={error}
        onClose={() => setError('')} />}
      {context && <>
        <Alert type={context.available ? 'info' : 'warning'} showIcon
          title="封面生图渠道"
          description={context.available
            ? `当前渠道：${context.providerLabel}。生成会调用云端生图服务，可能产生费用；将生成一张 1080×1080 的 1:1 方形抖音合集封面，作为项目库卡片封面。`
            : (context.unavailableReason || '当前生图渠道不可用，请先在 AI 设置中启用并填写凭据。')} />
        {!context.scripts.length && <Alert type="warning" showIcon title="本剧还没有可用剧本"
          description="请先在任意一集的 01_剧本 中放入 Markdown 或 TXT 剧本，再生成项目封面。" />}
        {context.existing && <div className="dm-project-cover-existing">
          <span>当前项目封面</span>
          {context.existing.url ? <Image src={context.existing.url} alt="当前项目封面" width={180} /> : null}
          <small>当前封面为最近一次生成的版本</small>
        </div>}
        <div className="dm-cover-form">
          <label>取材剧本</label>
          <Select value={scriptId} disabled={loading || busy || !context.scripts.length}
            onChange={value => void fetchContext(value, true)}
            options={context.scripts.map(item => ({
              value: item.id,
              label: `${item.episode} · ${item.name}${item.version ? ` · ${item.version}` : ''}`,
            }))} />
          <label>封面标题</label>
          <Input value={title} maxLength={80} showCount disabled={loading || busy}
            onChange={event => setTitle(event.target.value)} placeholder="默认使用剧名" />
          <label>生图提示词</label>
          <Input.TextArea value={prompt} rows={12} maxLength={12000} showCount disabled={loading || busy}
            onChange={event => setPrompt(event.target.value)}
            placeholder="描述人物、场景、构图、光线和标题文字要求" />
          <small className="dm-muted">从所选剧本提炼剧名、人物与剧情摘要。新封面会保存为独立版本，旧封面保留；项目卡会改用新封面。</small>
        </div>
      </>}
    </>}
  </Modal>
}
