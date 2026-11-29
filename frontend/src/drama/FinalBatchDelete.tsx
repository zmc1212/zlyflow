import { useEffect, useState } from 'react'
import { Alert, Button, Input, Modal, message } from 'antd'
import { Trash2 } from 'lucide-react'
import { api, errorText, formatBytes, type FinalSelectionTarget, type ProjectFinalDeletionFailure, type ProjectFinalDeletionResult } from './api'
import { finalDeletePhrase, releaseFinalPreviews } from './Finals'

export const finalDeletionFailureText = (failures: ProjectFinalDeletionFailure[]) =>
  failures.map(item => `${item.episode} ${item.name}：${item.message}`).join('；')

export default function FinalBatchDelete({ projectId, targets, disabled, onDeleted, onClear }: {
  projectId: string
  targets: FinalSelectionTarget[]
  disabled: boolean
  onDeleted: (result: ProjectFinalDeletionResult) => void
  onClear: () => void
}) {
  const [open, setOpen] = useState(false)
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const phrase = finalDeletePhrase(targets.length)
  const bytes = targets.reduce((total, item) => total + item.size, 0)
  const episodeCount = new Set(targets.map(item => item.episode)).size

  useEffect(() => {
    if (targets.length) return
    setOpen(false); setConfirm(''); setError('')
  }, [targets.length])

  function openDeletion() {
    if (!targets.length || disabled || busy) return
    setError(''); setConfirm(''); setOpen(true)
  }

  async function submit() {
    if (!targets.length || busy) return
    const restorePreviews = releaseFinalPreviews()
    setBusy(true); setError('')
    try {
      const result = await api<ProjectFinalDeletionResult>(`/projects/${projectId}/finals/delete`, 'POST', {
        targets: targets.map(item => ({ episode: item.episode, fileId: item.fileId })),
        confirm,
      })
      onDeleted(result)
      setConfirm('')
      const incomplete = result.deletions.filter(item => item.deletion.cleanupError || item.deletion.receiptError)
      if (result.deletions.length && incomplete.length) {
        message.warning(`已删除 ${result.deletions.length} 个成片，其中 ${incomplete.length} 个的关联记录或回执写入不完整：${incomplete.map(item => `${item.episode} ${item.name}`).join('、')}`)
      } else if (result.deletions.length) {
        message.success(`已删除 ${result.deletions.length} 个成片，相关记录已同步清理`)
      }
      if (result.failures.length) {
        restorePreviews()
        setError(`${result.failures.length} 个成片未删除：${finalDeletionFailureText(result.failures)}`)
        message.error(`${result.failures.length} 个成片未删除，请查看失败原因后重试`)
      } else {
        setOpen(false)
      }
    } catch (caught) {
      restorePreviews()
      setError(errorText(caught))
    } finally {
      setBusy(false)
    }
  }

  if (!targets.length) return null
  return <>
    <div className="dm-finals-batch dm-finals-batch-project" aria-label="跨集批量删除成片">
      <span className="dm-final-batch-count" role="status">已跨集选择 <strong>{targets.length}</strong> 个成片 · {episodeCount} 集</span>
      <span className="dm-muted">切换分集不会清空选择</span>
      <Button type="link" size="small" disabled={disabled || busy} onClick={onClear}>清空</Button>
      <Button className="dm-final-batch-delete" danger size="small" icon={<Trash2 size={15} />}
        disabled={disabled || busy} onClick={openDeletion}>删除已选（{targets.length}）</Button>
    </div>
    <Modal title={`删除已选 ${targets.length} 个成片？`} open={open}
      onCancel={() => { if (!busy) { setOpen(false); setConfirm(''); setError('') } }}
      onOk={() => void submit()} okText={`永久删除 ${targets.length} 个成片`} cancelText="取消"
      confirmLoading={busy} okButtonProps={{ danger: true, disabled: confirm.replace(/\s+/g, '') !== phrase }} width={680}>
      <Alert type="warning" showIcon title="所选成片将被永久删除"
        description="服务器会先对所有集完整预检，再开始删除。成片文件、对应工作流和采用记录会同步清理；即使版本已审核、已发布、待核对或已替代，勾选后也会强制删除。原片、剧本、质检与平台发布证据不会删除，抖音和视频号上的已发布作品不受影响。删除时会自动停止管理器内预览；若外部播放器仍占用文件，请关闭后重试。此操作不可恢复。" />
      <p className="dm-muted">将删除以下 {targets.length} 个成片，合计 {formatBytes(bytes)}：</p>
      <ul className="dm-final-delete-list">{targets.map(item => <li key={`${item.episode}-${item.fileId}`}>
        <strong title={item.name}>{item.episode} · {item.name}</strong><span>{item.version} · {formatBytes(item.size)}</span>
      </li>)}</ul>
      {error && <Alert type="error" showIcon title="批量删除未完成" description={error} />}
      <p>请输入 <strong>{phrase}</strong> 确认：</p>
      <Input aria-label="确认批量删除成片" value={confirm} onChange={event => setConfirm(event.target.value)}
        placeholder={phrase} autoComplete="off" />
    </Modal>
  </>
}
