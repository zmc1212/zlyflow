import { createRef } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import EpisodeList, { episodeSelectionRange, neighborEpisode, updateEpisodeSelection } from './EpisodeList'
import type { Episode } from './api'

const episodes: Episode[] = Array.from({ length: 125 }, (_, index) => ({ id: `S01E${String(index + 1).padStart(2, '0')}`, title: `第 ${index + 1} 集`, scriptCount: 1, status: 'draft', version: 'v001', publishedCleaned: false }))
const render = (selected: string[] = [], search = '') => renderToStaticMarkup(<EpisodeList episodes={episodes} activeEpisode="S01E01" search={search} onSearch={() => {}} selected={selected} onSelect={() => {}} onOpen={() => {}} onSchedule={() => {}} onDelete={() => {}} onDeleteSelected={() => {}} listRef={createRef()} />)

describe('episode browsing and batch scheduling', () => {
  it('keeps single episode menus available without putting checkboxes in browsing mode', () => {
    const html = render()
    expect(html).toContain('批量排期')
    expect(html).toContain('S01E125 更多操作')
    expect(html).toContain('aria-current="page"')
    expect(html).not.toContain('勾选 S01E01')
    expect(html).not.toContain('批量发布操作')
  })
  it('exposes selection count, exit, clear and scheduling in batch mode, including filtered-out selections', () => {
    const html = render(['S01E01', 'S01E02'], 'S01E01')
    for (const text of ['退出批量', '清空', '已选', '含 1 集筛选外的选择', '定时发布', '删除已选', '不可恢复', '按住 Shift', '批量发布操作']) expect(html).toContain(text)
  })
  it('selects search results without losing previous choices and deselects only the current results', () => {
    const selected = updateEpisodeSelection(['S01E01'], ['S01E02', 'S01E02'], true)
    expect(selected).toEqual({ ids: ['S01E01', 'S01E02'], limited: false })
    expect(updateEpisodeSelection(selected.ids, ['S01E02'], false).ids).toEqual(['S01E01'])
  })
  it('reports the batch limit and keeps existing choices first', () => {
    const result = updateEpisodeSelection(['S01E125'], episodes.map(episode => episode.id), true)
    expect(result.limited).toBe(true)
    expect(result.ids).toHaveLength(100)
    expect(result.ids[0]).toBe('S01E125')
    expect(new Set(result.ids).size).toBe(100)
  })
  it('selects forward or backward ranges only within the current search results', () => {
    const visible = ['S01E01', 'S01E03', 'S01E05']
    expect(episodeSelectionRange(visible, 'S01E01', 'S01E05')).toEqual(visible)
    expect(episodeSelectionRange(visible, 'S01E05', 'S01E03')).toEqual(['S01E03', 'S01E05'])
    expect(episodeSelectionRange(visible, 'S01E02', 'S01E05')).toEqual(['S01E05'])
  })
  it('steps to the neighbouring episode for arrow-key switching, or reports no neighbour', () => {
    expect(neighborEpisode(episodes, 'S01E01', 1)).toBe('S01E02')
    expect(neighborEpisode(episodes, 'S01E02', -1)).toBe('S01E01')
    expect(neighborEpisode(episodes, 'S01E125', 1)).toBeNull()
    expect(neighborEpisode(episodes, 'S01E01', -1)).toBeNull()
    expect(neighborEpisode(episodes, 'S01E126', 1)).toBeNull()
  })
  it('marks douyin-published episodes with a list badge and leaves unpublished rows plain', () => {
    const renderList = (items: Episode[]) => renderToStaticMarkup(<EpisodeList episodes={items} activeEpisode="S01E01" search="" onSearch={() => {}} selected={[]} onSelect={() => {}} onOpen={() => {}} onSchedule={() => {}} onDelete={() => {}} onDeleteSelected={() => {}} listRef={createRef()} />)
    const html = renderList([
      { id: 'S01E01', title: '已发布集', scriptCount: 1, status: 'published', version: 'v002', publishedCleaned: false, douyinPublication: 'published' },
      { id: 'S01E02', title: '审核集', scriptCount: 1, status: 'reviewing', version: 'v001', publishedCleaned: false, douyinPublication: 'reviewing' },
    ])
    expect(html).toContain('已发布·审核中')
    expect(html).toContain('>已发布</span>')
    const plain = renderList([{ id: 'S01E09', title: '未发布集', scriptCount: 1, status: 'draft', version: '', publishedCleaned: false }])
    expect(plain).not.toContain('ant-tag')
  })
})
