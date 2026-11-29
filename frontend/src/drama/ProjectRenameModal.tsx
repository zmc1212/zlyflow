import { useEffect, useState } from 'react'
import { Alert, Button, Input, Modal, message } from 'antd'
import { PenLine } from 'lucide-react'
import { api, errorText, renameProject, type Project, type ProjectRename } from './api'

const INVALID_NAME = /[<>:"/\\|?*\u0000-\u001f]/

/** A rename needs a changed, filesystem-safe name; conflicts and busy tasks are re-checked by the backend. */
export const projectRenameReady = (project: Project | null, text: string) => {
  const name = text.trim()
  return !!project && !!name && name !== project.name && !INVALID_NAME.test(name) && !name.endsWith('.')
}

export default function ProjectRenameModal({ project, open, onClose, onRenamed }: {
  project: Project | null
  open: boolean
  onClose: () => void
  onRenamed: (result: ProjectRename) => void
}) {
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setName(''); setError(''); setBusy(false)
    // Every opening starts from an empty name, never a remembered one.
  }, [open, project?.id])

  async function rename() {
    if (!project || !projectRenameReady(project, name)) return
    setBusy(true); setError('')
    try {
      const result = await renameProject(project.id, name.trim())
      message.success(`已将《${result.oldName}》重命名为《${result.name}》`
        + (result.tasksUpdated?.length ? `，并同步 ${result.tasksUpdated.length} 条 AI 任务记录` : ''))
      if (result.warning) message.warning(result.warning)
      onRenamed(result)
      onClose()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return <Modal title={project ? `重命名《${project.name}》` : '重命名剧目'}
    open={open} onCancel={() => !busy && onClose()} width={620}
    footer={[
      <Button key="cancel" disabled={busy} onClick={onClose}>取消</Button>,
      <Button key="rename" type="primary" loading={busy} disabled={!projectRenameReady(project, name)}
        icon={<PenLine size={15} />} onClick={() => void rename()}>重命名剧目</Button>,
    ]}>
    {project && <>
      {error && <Alert type="error" showIcon closable title="重命名未完成" description={error}
        onClose={() => setError('')} />}
      <Alert type="info" showIcon title="重命名会直接修改磁盘上的剧目目录名"
        description="工作流、选片等记录里的剧名会同步更新，AI 任务记录保持可续跑；抖音发布按剧目名匹配合集，改名后请保持与抖音合集名一致。正在运行、等待回答或已预约发布的 AI 任务会阻止重命名。" />
      <div className="dm-project-delete-body">
        <p>当前剧名：<strong>{project.name}</strong></p>
        <label htmlFor="dm-project-rename-input">输入新剧名（最多 80 字，不含路径分隔符和特殊字符）</label>
        <Input id="dm-project-rename-input" value={name} disabled={busy} autoComplete="off"
          maxLength={80} placeholder={project.name}
          onChange={event => setName(event.target.value)} onPressEnter={() => void rename()} />
        <p className="dm-muted">剧目标识会随目录名变化，旧的打开链接需要从项目库重新进入。只改大小写（如 Vibe → vibe）也支持。</p>
      </div>
    </>}
  </Modal>
}
