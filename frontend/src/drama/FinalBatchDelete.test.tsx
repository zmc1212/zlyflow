import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import FinalBatchDelete, { finalDeletionFailureText } from './FinalBatchDelete'
import type { FinalSelectionTarget } from './api'

const targets: FinalSelectionTarget[] = [
  { projectId: 'fixture', episode: 'S01E01', fileId: 'final-1', name: '第一集成片.mp4', version: 'v001', size: 1024 },
  { projectId: 'fixture', episode: 'S01E02', fileId: 'final-2', name: '第二集成片.mp4', version: 'v002', size: 2048 },
]
const render = (value = targets, disabled = false) => renderToStaticMarkup(<FinalBatchDelete projectId="fixture" targets={value}
  disabled={disabled} onDeleted={() => {}} onClear={() => {}} />)

describe('cross-episode final batch deletion', () => {
  it('shows the combined selection and episode count', () => {
    const html = render()
    expect(html).toContain('dm-finals-batch-project')
    expect(html).toContain('已跨集选择 <strong>2</strong> 个成片 · 2 集')
    expect(html).toContain('切换分集不会清空选择')
    expect(html).toContain('删除已选（2）')
  })

  it('disables deletion while any selected episode is occupied', () => {
    const html = render(targets, true)
    const button = (html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) || []).find(value => value.includes('删除已选（2）'))
    expect(button).toContain('disabled=""')
  })

  it('renders nothing without a selection', () => {
    expect(render([])).toBe('')
  })

  it('shows the episode, file name, and actionable reason for each failed deletion', () => {
    expect(finalDeletionFailureText([
      { episode: 'S01E03', fileId: 'final-3', name: '第三集成片.mp4', message: '视频文件仍被其他程序占用，请关闭播放器后重试' },
    ])).toBe('S01E03 第三集成片.mp4：视频文件仍被其他程序占用，请关闭播放器后重试')
  })
})
