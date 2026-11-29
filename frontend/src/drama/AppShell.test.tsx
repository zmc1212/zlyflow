// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { StudioThemeProvider } from '../ThemeProvider'
import { api, loadEpisode, loadProject, loadTasks, loadWorkspace, loadWorkspaceStorage, type Episode, type Project, type ProjectDetail } from './api'
import App from './App'

// 方向键切集的 App 级交互测试：只 mock 数据加载层，路由、分集列表与键盘逻辑保持真实实现。
// 详情接口返回失败即可（方向键只依赖剧目分集列表），保持测试聚焦且轻量。
vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  loadWorkspace: vi.fn(),
  loadWorkspaceStorage: vi.fn(),
  loadProject: vi.fn(),
  loadEpisode: vi.fn(),
  loadTasks: vi.fn(),
  api: vi.fn(),
}))

const episodes: Episode[] = ['S01E01', 'S01E02', 'S01E03'].map(id => ({ id, title: `第 ${Number(id.slice(4))} 集`, scriptCount: 1, status: 'draft', version: 'v001', publishedCleaned: false }))
const project: Project = { id: 'p1', name: '测试剧目', path: 'G:/漫剧工作区/01_剧集项目/测试剧目', episodeCount: 3, cover: null }
const projectDetail: ProjectDetail = { ...project, episodes, documents: [] }

beforeAll(() => {
  // jsdom 缺失的浏览器 API：antd 响应式观察需要 matchMedia，切集后侧栏滚动定位需要 scrollIntoView。
  window.matchMedia = window.matchMedia || ((query: string) => ({ matches: false, media: query, onchange: null, addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false }) as MediaQueryList)
  Element.prototype.scrollIntoView = vi.fn()
})

beforeEach(() => {
  vi.mocked(loadWorkspace).mockResolvedValue({ workspace: 'G:/漫剧工作区', projects: [project], warning: '' })
  vi.mocked(loadWorkspaceStorage).mockResolvedValue({ workspace: 'G:/漫剧工作区', projects: [], failures: [], scannedAt: '' })
  vi.mocked(loadProject).mockResolvedValue(projectDetail)
  vi.mocked(loadEpisode).mockRejectedValue(new Error('测试跳过详情加载'))
  vi.mocked(loadTasks).mockResolvedValue([])
  vi.mocked(api).mockRejectedValue(new Error('测试跳过账号接口'))
})

let currentUrl = ''
function LocationProbe() {
  const location = useLocation()
  currentUrl = `${location.pathname}${location.search}`
  return null
}

function renderApp(initialEntry: string) {
  render(<StudioThemeProvider><MemoryRouter initialEntries={[initialEntry]}><LocationProbe /><App /></MemoryRouter></StudioThemeProvider>)
}

afterEach(() => cleanup())

describe('arrow key episode switching in the library workspace', () => {
  it('ArrowRight/ArrowLeft 在剧目内切换下一集/上一集并同步 URL 的 episode 参数', async () => {
    renderApp('/?project=p1&episode=S01E02')
    await screen.findByText('S01E01')
    expect(currentUrl).toBe('/?project=p1&episode=S01E02')
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    await waitFor(() => expect(currentUrl).toBe('/?project=p1&episode=S01E03'))
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' })
    await waitFor(() => expect(currentUrl).toBe('/?project=p1&episode=S01E02'))
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    await waitFor(() => expect(currentUrl).toBe('/?project=p1&episode=S01E03'))
    // 已在末集，再按右方向键保持原集
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    expect(currentUrl).toBe('/?project=p1&episode=S01E03')
  })
  it('输入框聚焦时方向键不切换集数，失焦后同样的按键恢复切换', async () => {
    renderApp('/?project=p1&episode=S01E02')
    await screen.findByText('S01E01')
    const input = screen.getByLabelText('搜索集数')
    await userEvent.click(input)
    fireEvent.keyDown(input, { key: 'ArrowRight' })
    expect(currentUrl).toBe('/?project=p1&episode=S01E02')
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    await waitFor(() => expect(currentUrl).toBe('/?project=p1&episode=S01E03'))
  })
  it('任务视图下方向键不劫持路由', async () => {
    renderApp('/?view=tasks&project=p1&episode=S01E02')
    await screen.findByText('测试剧目')
    fireEvent.keyDown(document.body, { key: 'ArrowRight' })
    expect(currentUrl).toBe('/?view=tasks&project=p1&episode=S01E02')
  })
})
