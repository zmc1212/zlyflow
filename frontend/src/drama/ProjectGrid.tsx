import { Empty } from 'antd'
import type { Project, ProjectStorage } from './api'
import ProjectCard from './ProjectCard'

export type LibraryStorage = { loading: boolean; unavailable: boolean; projects: ProjectStorage[]; failures: string[] }

// 项目网格：按搜索词过滤后的剧目卡片列表；无匹配时沿用原有的空态文案。
export default function ProjectGrid({ projects, search, storage, storageByProject, onOpen, onGenerate, onCollectionCopy, onRename, onDelete }: {
  projects: Project[]; search: string; storage: LibraryStorage; storageByProject: Map<string, ProjectStorage>;
  onOpen: (id: string) => void; onGenerate: (project: Project) => void; onCollectionCopy: (project: Project) => void;
  onRename: (project: Project) => void; onDelete: (project: Project) => void
}) {
  if (!projects.length) return <Empty description={search ? '没有匹配的剧目' : '此目录尚未找到标准剧目'} />
  return <div className="dm-project-grid">{projects.map((item, index) => <ProjectCard key={item.id} project={item} tone={index % 4}
    storage={storageByProject.get(item.id)} storageLoading={storage.loading}
    storageError={storage.unavailable || storage.failures.includes(item.id)}
    onOpen={() => onOpen(item.id)} onGenerate={() => onGenerate(item)} onCollectionCopy={() => onCollectionCopy(item)} onRename={() => onRename(item)} onDelete={() => onDelete(item)} />)}</div>
}
