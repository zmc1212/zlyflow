import { Button } from 'antd'
import { ChevronRight, RefreshCw, Settings, Users } from 'lucide-react'
import ThemeToggle from '../components/ThemeToggle'
import CopyTextButton from './CopyTextButton'

// 顶栏：面包屑（剧目层级 + 「剧名/集数」一键复制）与右侧本地操作按钮组，
// 回调和路由状态由 App 传入，组件本身不持有状态。
export default function Topbar({ title, inLibrary, hasProject, projectId, episodeId, onGoLibrary, onGoProject, onRefresh, onOpenManagerAccounts, onOpenSettings }: {
  title: string; inLibrary: boolean; hasProject: boolean; projectId: string; episodeId: string;
  onGoLibrary: () => void; onGoProject: () => void; onRefresh: () => void; onOpenManagerAccounts: () => void; onOpenSettings: () => void
}) {
  const titleClickable = hasProject && inLibrary && !!episodeId
  return <header className="dm-topbar"><div className="dm-breadcrumb"><button onClick={onGoLibrary}>项目库</button>{(hasProject || !inLibrary) && <><ChevronRight size={14} />{titleClickable ? <button title={`返回 ${title} 剧目`} aria-label={`返回 ${title} 剧目`} onClick={onGoProject}>{title}</button> : <span>{title}</span>}</>}{episodeId && <><ChevronRight size={14} /><strong>{episodeId}</strong></>}{titleClickable && <CopyTextButton className="dm-breadcrumb-copy" text={`${title}/${episodeId}`} label="剧名和集数" success="已复制剧名和集数" />}</div><div className="dm-inline"><span className="dm-local-indicator">本地文件</span><Button icon={<RefreshCw size={15} />} onClick={onRefresh}>刷新</Button><ThemeToggle /><Button aria-label="管理器账号" icon={<Users size={17} />} onClick={onOpenManagerAccounts}>管理器账号</Button><Button aria-label="AI 设置" icon={<Settings size={17} />} onClick={onOpenSettings} /></div></header>
}
