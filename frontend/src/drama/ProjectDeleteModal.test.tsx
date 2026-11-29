import { describe, expect, it } from 'vitest'
import { projectDeleteReady } from './ProjectDeleteModal'
import type { Project } from './api'

const project: Project = {
  id: 'fixture', name: '测试剧目', path: 'G:/漫剧/01_剧集项目/测试剧目', episodeCount: 12,
  cover: null, coverPath: '',
}

describe('whole project delete confirmation', () => {
  it('requires the exact project name before enabling the delete button', () => {
    expect(projectDeleteReady(project, '')).toBe(false)
    expect(projectDeleteReady(project, '测试')).toBe(false)
    expect(projectDeleteReady(project, '保留剧目')).toBe(false)
    expect(projectDeleteReady(project, '测试剧目整')).toBe(false)
    expect(projectDeleteReady(project, '  测试剧目 ')).toBe(true)
  })
  it('stays blocked without a project', () => {
    expect(projectDeleteReady(null, '测试剧目')).toBe(false)
  })
})
