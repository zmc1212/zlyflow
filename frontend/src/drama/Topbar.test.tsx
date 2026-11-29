// @vitest-environment jsdom
import type { ComponentProps } from 'react'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { message } from 'antd'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { StudioThemeProvider } from '../ThemeProvider'
import Topbar from './Topbar'

// 顶栏交互：面包屑一键复制「剧名/集数」与返回导航。
type TopbarProps = ComponentProps<typeof Topbar>

function renderTopbar(overrides: Partial<TopbarProps> = {}) {
  const props: TopbarProps = {
    title: '测试剧目', inLibrary: true, hasProject: true, projectId: 'p1', episodeId: 'S01E34',
    onGoLibrary: vi.fn(), onGoProject: vi.fn(), onRefresh: vi.fn(), onOpenManagerAccounts: vi.fn(), onOpenSettings: vi.fn(),
    ...overrides,
  }
  render(<StudioThemeProvider><Topbar {...props} /></StudioThemeProvider>)
  return props
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  delete (navigator as unknown as { clipboard?: unknown }).clipboard
})

describe('topbar breadcrumb copy and navigation', () => {
  it('一键复制把「剧名/S01E34」写入剪贴板并提示复制成功', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    const success = vi.spyOn(message, 'success').mockImplementation(() => undefined as never)
    renderTopbar()
    await userEvent.click(screen.getByRole('button', { name: '复制剧名和集数' }))
    await waitFor(() => expect(success).toHaveBeenCalled())
    expect(writeText).toHaveBeenCalledWith('测试剧目/S01E34')
    expect(success).toHaveBeenCalledWith('已复制剧名和集数')
  })
  it('点击「项目库」与剧名分别触发返回库与返回剧目的回调', async () => {
    const props = renderTopbar()
    await userEvent.click(screen.getByRole('button', { name: '项目库' }))
    expect(props.onGoLibrary).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: '返回 测试剧目 剧目' }))
    expect(props.onGoProject).toHaveBeenCalledTimes(1)
  })
  it('没有集数上下文时剧名只是文本，不出现复制按钮和集数', () => {
    renderTopbar({ episodeId: '' })
    expect(screen.queryByRole('button', { name: '复制剧名和集数' })).toBeNull()
    expect(screen.queryByText('S01E34')).toBeNull()
    expect(screen.getByText('测试剧目').tagName).toBe('SPAN')
  })
})
