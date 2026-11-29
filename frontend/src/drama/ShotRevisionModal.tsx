import { useEffect, useState } from 'react'
import { Alert, Button, Descriptions, Form, Input, Modal } from 'antd'
import { api, errorText, type AiSettings, type AiTask, type Detail, type FileRef } from './api'

export default function ShotRevisionModal({ detail, file, settingsOpen, activeTask, onClose, onSettings, onStarted }: {
  detail: Detail; file: FileRef; settingsOpen: boolean; activeTask: boolean;
  onClose: () => void; onSettings: () => void; onStarted: (task: AiTask) => void;
}) {
  const [form] = Form.useForm<{ instruction: string }>()
  const [ready, setReady] = useState(false)
  const [checking, setChecking] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (settingsOpen) return
    let active = true
    setChecking(true)
    api<AiSettings>('/ai/settings').then(value => { if (active) { setReady(Boolean(value.shotReady)); setError('') } })
      .catch(e => { if (active) { setReady(false); setError(errorText(e)) } })
      .finally(() => { if (active) setChecking(false) })
    return () => { active = false }
  }, [settingsOpen])
  async function start({ instruction }: { instruction: string }) {
    if (busy || !ready || activeTask) return
    setBusy(true); setError('')
    try {
      const task = await api<AiTask>(`/projects/${detail.projectId}/episodes/${detail.episode}/shots/${file.id}/revise`, 'POST', { instruction: instruction.trim() })
      onStarted(task)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <Modal title={`返修镜头 ${file.unit}`} open onCancel={onClose} onOk={() => form.submit()} width={640}
    okText="开始返修" cancelText="取消" confirmLoading={busy} closable={!busy} mask={{ closable: !busy }} keyboard={!busy}
    cancelButtonProps={{ disabled: busy }} okButtonProps={{ disabled: checking || !ready || activeTask }}>
    <Descriptions className="dm-revision-source" size="small" column={2} items={[
      { key: 'episode', label: '剧目 / 集号', children: `${detail.projectName} · ${detail.episode}`, span: 2 },
      { key: 'unit', label: '目标镜头', children: file.unit },
      { key: 'source', label: '源片版本', children: `${file.version}${file.take ? ` · 第 ${file.take} 条` : ''}` },
    ]} />
    <p className="dm-muted dm-revision-note">描述这个镜头需要怎样修改。AI 会结合原提示词和角色、场景参考生成新的返修版本，完成后可回到分镜选片对比采用。</p>
    {file.availability !== 'local' && <Alert type="info" showIcon title="源片当前不在本地" description="将按生成记录核对来源，必要时补下载；无法恢复时会在任务中说明。" />}
    {!checking && !ready && <Alert type="warning" showIcon title="请先配置本机 Codex 与 WorkRally 场次技能" action={<Button size="small" onClick={onSettings}>AI 设置</Button>} />}
    {activeTask && <Alert type="warning" showIcon title="已有 AI 任务进行中，请完成或停止后再返修" />}
    {error && <Alert type="error" showIcon title={error} />}
    <Form form={form} layout="vertical" className="dm-form" onFinish={value => void start(value)}>
      <Form.Item name="instruction" label="返修要求" rules={[{ required: true, whitespace: true, message: '请描述这个镜头需要修改的内容' }]}>
        <Input.TextArea aria-label="镜头返修要求" autoFocus rows={6} maxLength={12000} showCount
          placeholder="例如：人物表情更克制，镜头缓慢推近；保留原对白、角色服装和场景。" disabled={busy} />
      </Form.Item>
    </Form>
    <p className="dm-muted dm-revision-note">本次仅交付这一镜的新原片，当前选片和剪辑工程保留；采用后再进入剪辑。</p>
  </Modal>
}
