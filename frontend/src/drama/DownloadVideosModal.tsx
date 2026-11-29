import { useEffect, useState } from 'react'
import { Alert, Button, Descriptions, Form, Modal, Select } from 'antd'
import { api, ApiError, errorText, loadDownloadRuntime, type DownloadRuntime, type AiTask, type Detail, type FileRef } from './api'
import { setVisibleInterval } from '../visibleInterval'

export default function DownloadVideosModal({ detail, file, settingsOpen, activeTask, onClose, onSettings, onStarted }: {
  detail: Detail; file?: FileRef; settingsOpen: boolean; activeTask: boolean;
  onClose: () => void; onSettings: () => void; onStarted: (task: AiTask) => void;
}) {
  const [version, setVersion] = useState(file?.version || 'all')
  const [runtime, setRuntime] = useState<DownloadRuntime | null>(null)
  const [checking, setChecking] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [connectionError, setConnectionError] = useState('')
  const clips = detail.videos.filter(item => item.kind === 'video')
  const versions = [...new Set([...clips, ...detail.documents.filter(item => ['prompt', 'storyboard'].includes(item.kind))]
    .map(item => item.version).filter(value => /^v\d{3,}$/.test(value)))].sort((a, b) => b.localeCompare(a, undefined, { numeric: true }))
  const sources = file ? [file] : clips.filter(item => version === 'all' || item.version === version)
  useEffect(() => {
    if (settingsOpen) return
    let active = true, pending = false
    setChecking(true)
    async function check() {
      if (pending) return
      pending = true
      try {
        const value = await loadDownloadRuntime()
        if (active) { setRuntime(value); setConnectionError('') }
      } catch (e) { if (active) { setRuntime(null); setConnectionError(errorText(e)) } }
      finally { pending = false; if (active) setChecking(false) }
    }
    void check()
    const stop = setVisibleInterval(() => void check(), 5000)
    return () => { active = false; stop() }
  }, [settingsOpen])
  async function start() {
    if (busy || checking || !runtime?.ready || !runtime.supported || activeTask) return
    setBusy(true); setError('')
    try {
      const task = await api<AiTask>(`/projects/${detail.projectId}/episodes/${detail.episode}/download`, 'POST', { version, ...(file ? { fileId: file.id } : {}) })
      onStarted(task)
    } catch (e) {
      if (e instanceof ApiError && [404, 405].includes(e.status)) {
        setRuntime(old => old ? { ...old, supported: false } : null)
      } else setError(errorText(e))
    } finally { setBusy(false) }
  }
  return <Modal title="下载片子到本地" open centered onCancel={onClose} onOk={() => void start()} width={600}
    styles={{ body: { maxHeight: '60vh', overflowY: 'auto' } }}
    okText="开始下载" cancelText="取消" confirmLoading={busy} closable={!busy} mask={{ closable: !busy }} keyboard={!busy}
    cancelButtonProps={{ disabled: busy }} okButtonProps={{ disabled: checking || !runtime?.ready || !runtime.supported || activeTask }}>
    <Descriptions size="small" column={1} items={[
      { key: 'episode', label: '剧目 / 集号', children: `${detail.projectName} · ${detail.episode}` },
      ...(file ? [{ key: 'file', label: '当前原片', children: `${file.unit} · ${file.version}${file.take ? ` · 第 ${file.take} 条` : ''}` }] : []),
    ]} />
    <p className="dm-muted">将 WorkRally 已生成的原片保存到本集素材目录。已有文件先校验复用，下载进度可在任务页查看。</p>
    {!file && <Form layout="vertical" className="dm-form"><Form.Item label="原片版本"><Select aria-label="下载原片版本" value={version} onChange={setVersion} disabled={busy}
      options={[{ value: 'all', label: '全部已有原片版本' }, ...versions.map(value => ({ value, label: value }))]} /></Form.Item></Form>}
    <p className="dm-muted">{sources.length ? `本地已登记 ${sources.length} 条原片，其中 ${sources.filter(item => !item.exists).length} 条待补下载；执行时还会核对平台结果。` : '本地尚无原片记录，将按本集生成方案与平台已有结果核对来源。'}</p>
    <Alert type="info" showIcon title="仅下载已有原片" description="保留每个版本和每条素材，不重新生成视频，也不执行剪辑或发布。完成后返回分镜选片即可播放和采用。" />
    {runtime && !runtime.supported && <Alert type="warning" showIcon title={runtime.activeWork ? '下载功能等待更新' : '下载功能暂不可用'}
      description={runtime.activeWork ? '后台仍有任务运行或排队，任务结束后本窗口会自动启用下载。' : '请重新启动管理器；使用正式版时，请更新到包含下载功能的版本。就绪后本窗口会自动启用下载。'} />}
    {!checking && runtime && !runtime.ready && <Alert type="warning" showIcon title="请先配置本机 Codex 与 WorkRally 场次技能" action={<Button size="small" onClick={onSettings}>AI 设置</Button>} />}
    {activeTask && <Alert type="warning" showIcon title="本集已有 AI 任务运行、排队或等待核对，请先处理原任务" />}
    {connectionError && <Alert type="warning" showIcon title="正在等待本机服务连接" description={connectionError} />}
    {error && <Alert type="error" showIcon title={error} />}
  </Modal>
}
