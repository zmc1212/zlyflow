// @vitest-environment jsdom
import { createRef, useState } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Episode } from './api'
import EpisodeList from './EpisodeList'

// 分集列表交互：批量排期入口、行点击打开；onSelect 用真实 state 承接以模拟受控用法。
const episodes: Episode[] = ['S01E01', 'S01E02', 'S01E03'].map(id => ({ id, title: `第 ${Number(id.slice(4))} 集`, scriptCount: 1, status: 'draft', version: 'v001', publishedCleaned: false }))

function renderList() {
  const handlers = { onSearch: vi.fn(), onOpen: vi.fn(), onSchedule: vi.fn(), onDelete: vi.fn(), onDeleteSelected: vi.fn() }
  function Harness() {
    const [selected, setSelected] = useState<string[]>([])
    return <EpisodeList episodes={episodes} activeEpisode="S01E01" search="" onSearch={handlers.onSearch} selected={selected} onSelect={setSelected} onOpen={handlers.onOpen} onSchedule={handlers.onSchedule} onDelete={handlers.onDelete} onDeleteSelected={handlers.onDeleteSelected} listRef={createRef()} />
  }
  render(<Harness />)
  return handlers
}

afterEach(() => cleanup())

describe('episode list batch scheduling entry and row opening', () => {
  it('点击「批量排期」后出现全选结果、定时发布、删除已选和批量操作面板', async () => {
    renderList()
    expect(screen.queryByRole('checkbox', { name: '勾选 S01E01' })).toBeNull()
    expect(screen.queryByLabelText('批量发布操作')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: /批量排期/ }))
    expect(screen.getByRole('checkbox', { name: '勾选当前搜索结果' })).not.toBeNull()
    expect(screen.getByLabelText('批量发布操作')).not.toBeNull()
    expect(screen.getByRole('button', { name: '定时发布' }).hasAttribute('disabled')).toBe(true)
    expect(screen.getByRole('button', { name: '删除已选' }).hasAttribute('disabled')).toBe(true)
  })
  it('点击集数行触发 onOpen 打开对应集', async () => {
    const handlers = renderList()
    await userEvent.click(screen.getByText('S01E02'))
    expect(handlers.onOpen).toHaveBeenCalledTimes(1)
    expect(handlers.onOpen).toHaveBeenCalledWith('S01E02')
  })
  it('勾选一集后「定时发布」把所选集号交给 onSchedule', async () => {
    const handlers = renderList()
    await userEvent.click(screen.getByRole('button', { name: /批量排期/ }))
    await userEvent.click(screen.getByRole('checkbox', { name: '勾选 S01E01' }))
    await screen.findByRole('button', { name: '定时发布（1 集）' })
    await userEvent.click(screen.getByRole('button', { name: '定时发布（1 集）' }))
    expect(handlers.onSchedule).toHaveBeenCalledTimes(1)
    expect(handlers.onSchedule).toHaveBeenCalledWith(['S01E01'])
  })
})
