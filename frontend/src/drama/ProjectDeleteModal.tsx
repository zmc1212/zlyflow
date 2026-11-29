import { useEffect, useState } from 'react'
import { Alert, Button, Input, Modal, message } from 'antd'
import { Trash2 } from 'lucide-react'
import { api, errorText, type Project, type ProjectDeletion } from './api'

/** The delete button stays disabled until the exact project name is typed. */
export const projectDeleteReady = (project: Project | null, text: string) =>
  !!project && text.trim() === project.name

export default function ProjectDeleteModal({ project, open, onClose, onDeleted }: {
  project: Project | null
  open: boolean
  onClose: () => void
  onDeleted: (result: ProjectDeletion) => void
}) {
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setConfirm(''); setError(''); setBusy(false)
    // Every opening starts from an empty confirmation, never a remembered name.
  }, [open, project?.id])

  async function remove() {
    if (!project || !projectDeleteReady(project, confirm)) return
    setBusy(true); setError('')
    try {
      const result = await api<ProjectDeletion>(
        `/projects/${project.id}?confirm=${encodeURIComponent(confirm.trim())}`, 'DELETE')
      message.success(`已删除《${result.deleted}》的全部本地文件${result.tasksRemoved ? `，并清理 ${result.tasksRemoved} 条任务记录` : ''}`)
      if (result.warning) message.warning(result.warning)
      onDeleted(result)
      onClose()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return <Modal title={project ? `删除《${project.name}》整部剧` : '删除整部剧'}
    open={open} onCancel={() => !busy && onClose()} width={620} okButtonProps={{ danger: true }}
    footer={[
      <Button key="cancel" disabled={busy} onClick={onClose}>取消</Button>,
      <Button key="delete" danger type="primary" loading={busy} disabled={!projectDeleteReady(project, confirm)}
        icon={<Trash2 size={15} />} onClick={() => void remove()}>删除整部剧</Button>,
    ]}>
    {project && <>
      {error && <Alert type="error" showIcon closable title="删除未完成" description={error}
        onClose={() => setError('')} />}
      <Alert type="error" showIcon title="删除后无法恢复，不进回收站"
        description="将永久删除这部剧目录下的全部本地文件，并清空本剧在管理器里的 AI 任务记录、日志与定时发布预约。工作区里的其他剧目不受影响；已创建的独立剪辑工程不会删除，但其素材路径会失效。" />
      <div className="dm-project-delete-body">
        <p>即将删除《{project.name}》的全部内容：</p>
        <ul>
          <li>剧本、分镜与提示词、生成素材、封面与参考图</li>
          <li>选片、后期工程、成片、交付成片与质检记录</li>
          <li>工作流、发布回执、清单等 00_项目管理 资料</li>
          <li>本剧 {project.episodeCount} 集的整集资料与临时文件</li>
          <li>本剧的 AI 任务记录、日志与定时发布预约</li>
        </ul>
        <p className="dm-muted">目录：<code>{project.path}</code></p>
        <p className="dm-muted">正在运行、等待回答、排队发布或已预约发布的 AI 任务会阻止删除，请先处理任务。需要留档请先备份该目录。</p>
        <label htmlFor="dm-project-delete-confirm">请输入剧名 <strong>{project.name}</strong> 确认</label>
        <Input id="dm-project-delete-confirm" value={confirm} disabled={busy} autoComplete="off"
          placeholder={project.name} onChange={event => setConfirm(event.target.value)}
          onPressEnter={() => void remove()} />
      </div>
    </>}
  </Modal>
}
