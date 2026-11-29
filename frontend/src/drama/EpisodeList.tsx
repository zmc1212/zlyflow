import { useRef, useState, type RefObject } from 'react'
import { Button, Checkbox, Dropdown, Empty, Input, message, Tag, type MenuProps } from 'antd'
import { BookOpen, CalendarClock, Ellipsis, ListChecks, Search, Trash2 } from 'lucide-react'
import { statusText, type Episode } from './api'

export const EPISODE_SELECTION_LIMIT = 100

// 分集列表的抖音发布徽标：数据来自工作流里登记的真实发布核验，不伪造状态。
export function douyinBadge(state?: string) {
  if (state === 'published') return <Tag className="dm-episode-pub" color="success" title="已在抖音作品管理核验到已发布">已发布</Tag>
  if (state === 'reviewing' || state === 'submitted' || state === 'needs_check') return <Tag className="dm-episode-pub" color="warning" title="已在抖音作品管理核验到作品，当前审核中">已发布·审核中</Tag>
  return null
}

export function updateEpisodeSelection(selected: string[], candidates: string[], checked: boolean) {
  const next = checked ? [...new Set([...selected, ...candidates])] : selected.filter(id => !candidates.includes(id))
  return { ids: next.slice(0, EPISODE_SELECTION_LIMIT), limited: next.length > EPISODE_SELECTION_LIMIT }
}

export function episodeSelectionRange(visible: string[], anchor: string | null, target: string) {
  const start = anchor ? visible.indexOf(anchor) : -1, end = visible.indexOf(target)
  return start < 0 || end < 0 ? [target] : visible.slice(Math.min(start, end), Math.max(start, end) + 1)
}

/** 方向键切换上下集的定位：按列表顺序取相邻一集；越界或当前集不在列表时返回 null。 */
export function neighborEpisode(episodes: Episode[], current: string, delta: 1 | -1) {
  const index = episodes.findIndex(episode => episode.id === current)
  return index < 0 ? null : episodes[index + delta]?.id ?? null
}

export default function EpisodeList({ episodes, activeEpisode, search, onSearch, selected, onSelect, onOpen, onSchedule, onDelete, onDeleteSelected, listRef }: {
  episodes: Episode[]; activeEpisode: string; search: string; onSearch: (value: string) => void;
  selected: string[]; onSelect: (ids: string[]) => void; onOpen: (id: string) => void;
  onSchedule: (ids: string[]) => void; onDelete: (id: string) => void; onDeleteSelected: (ids: string[]) => void;
  listRef: RefObject<HTMLDivElement | null>
}) {
  const [batchMode, setBatchMode] = useState(false)
  const anchor = useRef<string | null>(null)
  const selecting = batchMode || selected.length > 0
  const selectedSet = new Set(selected)
  const visible = episodes.filter(episode => `${episode.id} ${episode.title}`.toLowerCase().includes(search.toLowerCase()))
  const visibleIds = visible.map(episode => episode.id)
  const allChecked = visible.length > 0 && visible.every(episode => selectedSet.has(episode.id))
  const hiddenCount = selected.filter(id => !visibleIds.includes(id)).length

  function select(ids: string[], checked: boolean) {
    const result = updateEpisodeSelection(selected, ids, checked)
    onSelect(result.ids)
    if (result.limited) message.info('每批最多 100 集，已选满本批；其余集数请分批预约。')
  }
  function menuFor(episode: Episode): MenuProps {
    return {
      items: [
        { key: 'open', label: '打开本集', icon: <BookOpen size={15} /> },
        { key: 'schedule', label: '定时发布本集…', icon: <CalendarClock size={15} /> },
        ...(selectedSet.has(episode.id) && selected.length > 1 ? [{ key: 'schedule-selected', label: `定时发布已选 ${selected.length} 集…`, icon: <CalendarClock size={15} /> }] : []),
        { type: 'divider' },
        { key: 'select', label: selectedSet.has(episode.id) ? '取消选择本集' : '加入批量排期', icon: <ListChecks size={15} />,
          disabled: !selectedSet.has(episode.id) && selected.length >= EPISODE_SELECTION_LIMIT },
        { key: 'delete', label: '删除整集…', icon: <Trash2 size={15} />, danger: true },
      ],
      onClick: ({ key }) => {
        if (key === 'open') onOpen(episode.id)
        if (key === 'schedule') onSchedule([episode.id])
        if (key === 'schedule-selected') onSchedule(selected)
        if (key === 'select') { setBatchMode(true); select([episode.id], !selectedSet.has(episode.id)); anchor.current = episode.id }
        if (key === 'delete') onDelete(episode.id)
      },
    }
  }

  return <>
    <Input className="dm-episode-search" aria-label="搜索集数" prefix={<Search size={14} />} value={search} onChange={event => onSearch(event.target.value)} placeholder="搜索集号或标题" allowClear />
    <div className="dm-episode-toolbar">{selecting ? <>
      <Checkbox aria-label="勾选当前搜索结果" checked={allChecked} indeterminate={!allChecked && visible.some(episode => selectedSet.has(episode.id))}
        disabled={!visible.length} onChange={event => select(visibleIds, event.target.checked)}>全选结果</Checkbox>
      <Button type="text" size="small" onClick={() => { onSelect([]); setBatchMode(false); anchor.current = null }}>退出批量</Button>
    </> : <><span className="dm-muted">{visible.length} 集{search ? '匹配' : '本地资料'}</span><Button size="small" type="text" icon={<ListChecks size={15} />} onClick={() => setBatchMode(true)}>批量排期</Button></>}</div>
    <div className="dm-episode-list" ref={listRef} aria-label="集数列表">
      {visible.map(episode => <Dropdown key={episode.id} menu={menuFor(episode)} trigger={['contextMenu']}>
        <div className={`dm-episode-choice ${activeEpisode === episode.id ? 'active' : ''} ${selectedSet.has(episode.id) ? 'selected' : ''}`}>
          {selecting && <Checkbox aria-label={`勾选 ${episode.id}`} checked={selectedSet.has(episode.id)} disabled={!selectedSet.has(episode.id) && selected.length >= EPISODE_SELECTION_LIMIT}
            onChange={event => {
              const ids = event.nativeEvent.shiftKey ? episodeSelectionRange(visibleIds, anchor.current, episode.id) : [episode.id]
              select(ids, event.target.checked); anchor.current = episode.id
            }} />}
          <button className="dm-episode-row" aria-current={activeEpisode === episode.id ? 'page' : undefined} onClick={() => onOpen(episode.id)}>
            <div><strong>{episode.id}</strong><small>{episode.version}</small></div>
            <span title={episode.title}>{episode.title || '未提取标题'}</span><small>{douyinBadge(episode.douyinPublication)}{statusText(episode.status)} · {episode.scriptCount} 份剧本</small>
          </button>
          <Dropdown menu={menuFor(episode)} trigger={['click']}>
            <Button className="dm-episode-more" type="text" size="small" icon={<Ellipsis size={16} />} aria-label={`${episode.id} 更多操作`} title="更多操作（也可右键本集）" />
          </Dropdown>
        </div>
      </Dropdown>)}
      {!visible.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={search ? '没有匹配的集数' : '还没有本地集数'} />}
    </div>
    {selecting && <div className="dm-episode-batch" aria-label="批量发布操作">
      <div className="dm-episode-toolbar"><span role="status">已选 <strong>{selected.length}</strong> / 100 集</span><Button type="link" size="small" disabled={!selected.length} onClick={() => { onSelect([]); anchor.current = null }}>清空</Button></div>
      {hiddenCount > 0 && <p className="dm-muted">含 {hiddenCount} 集筛选外的选择</p>}
      <Button block type="primary" icon={<CalendarClock size={15} />} disabled={!selected.length} onClick={() => onSchedule(selected)}>定时发布{selected.length ? `（${selected.length} 集）` : ''}</Button>
      <Button block danger icon={<Trash2 size={15} />} disabled={!selected.length} onClick={() => onDeleteSelected(selected)}>删除已选{selected.length ? `（${selected.length} 集）` : ''}</Button>
      <small className="dm-muted">按住 Shift 勾选可连续选择；删除会清空所选集的本地制作内容，且不可恢复</small>
    </div>}
  </>
}
