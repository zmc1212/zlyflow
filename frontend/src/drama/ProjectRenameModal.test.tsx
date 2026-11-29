import { describe, expect, it } from 'vitest'
import { projectRenameReady } from './ProjectRenameModal'
import type { Project } from './api'

const project: Project = {
  id: 'fixture', name: 'Vibe知识大赏', path: 'G:/漫剧/01_剧集项目/Vibe知识大赏', episodeCount: 12,
  cover: null, coverPath: '',
}

describe('whole project rename confirmation', () => {
  it('requires a changed, filesystem-safe name before enabling the rename button', () => {
    expect(projectRenameReady(project, '')).toBe(false)
    expect(projectRenameReady(project, 'Vibe知识大赏')).toBe(false)
    expect(projectRenameReady(project, '含/分隔')).toBe(false)
    expect(projectRenameReady(project, '以点结尾.')).toBe(false)
    expect(projectRenameReady(project, ' vibe知识大赏 ')).toBe(true)
  })
  it('stays blocked without a project', () => {
    expect(projectRenameReady(null, 'vibe知识大赏')).toBe(false)
  })
})
