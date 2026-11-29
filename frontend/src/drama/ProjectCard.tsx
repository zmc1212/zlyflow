import { Button, message } from 'antd'
import { ArrowRight, ChevronRight, Clapperboard, FileText, FolderOpen, ImagePlus, PenLine, Trash2 } from 'lucide-react'
import { isDesktopRuntime, revealPath } from '../standalone/desktop'
import { formatBytes, type Project, type ProjectStorage } from './api'
import CopyTextButton from './CopyTextButton'

/** The folder action needs a known cover file and the desktop shell that can reveal it. */
export function projectCoverFolderAvailable(project: Project, desktop = isDesktopRuntime()) {
  return desktop && !!project.coverPath
}

/** Resolves to whether the shell really revealed the cover; failures are reported by the button. */
export async function openProjectCoverFolder(project: Project, reveal: (path: string) => Promise<boolean> = revealPath) {
  if (!project.coverPath) return false
  return await reveal(project.coverPath)
}

export default function ProjectCard({ project, tone = 0, onOpen, onGenerate, onCollectionCopy, onRename, onDelete,
  desktop = isDesktopRuntime(), reveal = revealPath, storage, storageLoading = false, storageError = false,
}: {
  project: Project
  tone?: number
  onOpen: () => void
  onGenerate?: () => void
  onCollectionCopy?: () => void
  onRename?: () => void
  onDelete?: () => void
  desktop?: boolean
  reveal?: (path: string) => Promise<boolean>
  storage?: ProjectStorage
  storageLoading?: boolean
  storageError?: boolean
}) {
  return <div className="dm-project-card">
    <div className="dm-project-main">
      <button type="button" className="dm-project-cover-button" onClick={onOpen} aria-label={`打开《${project.name}》`}>
        <div className={`dm-project-cover tone-${tone}`}>
          {project.cover ? <img src={project.cover} alt={project.name} loading="lazy" />
            : <div className="dm-project-placeholder"><Clapperboard size={38} /><span>{project.name}</span></div>}
          <span className="dm-project-open"><ArrowRight size={18} /></span>
        </div>
      </button>
      <div className="dm-project-caption">
        <div className="dm-project-title-row">
          <button type="button" className="dm-project-title-button" onClick={onOpen} title={`打开《${project.name}》`}>
            <h2>{project.name}</h2>
          </button>
          <CopyTextButton className="dm-project-copy" text={project.name} label="剧名" success="已复制剧名" />
        </div>
        <div className="dm-project-meta">
          <button type="button" className="dm-project-count" onClick={onOpen}>{project.episodeCount} 集 <ChevronRight size={14} /></button>
          <span className="dm-project-storage" title={storage ? `${storage.files} 个普通文件 · 扫描于 ${new Date(storage.scannedAt).toLocaleString('zh-CN')} · 跳过链接` : '项目目录内普通文件的大小总和，跳过链接'}>
            {storage ? `容量 ${formatBytes(storage.bytes)}` : storageError ? '容量暂不可用' : storageLoading ? '容量统计中…' : '暂无容量'}
          </span>
        </div>
      </div>
    </div>
    {(onCollectionCopy || onGenerate || onRename || onDelete || projectCoverFolderAvailable(project, desktop)) && <div className="dm-project-actions">
      {onCollectionCopy && <Button size="small" icon={<FileText size={13} />} onClick={onCollectionCopy}>生成合集描述</Button>}
      {onGenerate && <Button size="small" icon={<ImagePlus size={13} />} onClick={onGenerate}>生成封面</Button>}
      {projectCoverFolderAvailable(project, desktop) && <Button className="dm-project-folder" size="small" title="打开封面文件夹" aria-label="打开封面文件夹" icon={<FolderOpen size={13} />}
        onClick={() => void openProjectCoverFolder(project, reveal).then(opened => {
          if (!opened) message.error(`无法打开《${project.name}》的封面文件夹，请确认封面仍在本地`)
        })} />}
      {onRename && <Button className="dm-project-rename" size="small" title="重命名剧目" aria-label="重命名剧目" icon={<PenLine size={13} />}
        onClick={onRename} />}
      {onDelete && <Button className="dm-project-delete" danger size="small" title="删除整剧" aria-label="删除整剧" icon={<Trash2 size={13} />}
        onClick={onDelete} />}
    </div>}
  </div>
}
