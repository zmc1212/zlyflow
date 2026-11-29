import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import ProjectCard, { openProjectCoverFolder, projectCoverFolderAvailable } from './ProjectCard'
import { formatBytes, type Project } from './api'

const project: Project = {
  id: 'fixture', name: '测试剧目', path: 'G:/漫剧/01_剧集项目/测试剧目', episodeCount: 12,
  cover: '/api/drama/files/cover/media',
  coverPath: 'G:/漫剧/01_剧集项目/测试剧目/01_公共资产/封面/合集/v001/测试剧目_合集封面_1x1_v001.png',
}
const render = (value: Project, desktop: boolean, onGenerate?: () => void, onCollectionCopy?: () => void) =>
  renderToStaticMarkup(<ProjectCard project={value} onOpen={() => {}} onGenerate={onGenerate}
    onCollectionCopy={onCollectionCopy} desktop={desktop} reveal={async () => true} />)

describe('project card cover folder shortcut', () => {
  it('keeps the whole card openable and adds the cover folder action in the desktop shell', () => {
    const html = render(project, true)
    expect(html).toContain('打开封面文件夹')
    expect(html).toContain('测试剧目')
    expect(html).toContain('12 集')
    expect(html).toContain('dm-project-main')
  })
  it('hides the shortcut in a plain browser or when the project has no cover', () => {
    expect(render(project, false)).not.toContain('打开封面文件夹')
    expect(render({ ...project, cover: null, coverPath: '' }, true)).not.toContain('打开封面文件夹')
    expect(projectCoverFolderAvailable({ ...project, coverPath: '' }, true)).toBe(false)
  })
  it('adds project cover generation beside the card without nesting buttons', () => {
    const html = render(project, true, () => undefined)
    expect(html).toContain('生成封面')
    expect(html).toContain('dm-project-actions')
    expect(html).toContain('dm-project-main')
  })
  it('offers the whole-project delete action only when the library page wires it', () => {
    expect(render(project, true)).not.toContain('删除整剧')
    const html = renderToStaticMarkup(<ProjectCard project={project} onOpen={() => {}} desktop
      onDelete={() => undefined} reveal={async () => true} />)
    expect(html).toContain('删除整剧')
    expect(html).toContain('dm-project-delete')
    expect(html).not.toMatch(/<button[^>]*>(?:(?!<\/button>).)*<button/s)
  })
  it('reveals the exact cover file so Explorer selects it in its folder', async () => {
    const reveal = vi.fn(async (_path: string) => true)
    await expect(openProjectCoverFolder(project, reveal)).resolves.toBe(true)
    expect(reveal).toHaveBeenCalledWith(project.coverPath)
  })
  it('reports a real failure instead of a successful unit result from the shell', async () => {
    const reveal = vi.fn(async (_path: string) => false)
    await expect(openProjectCoverFolder(project, reveal)).resolves.toBe(false)
    await expect(openProjectCoverFolder({ ...project, coverPath: '' }, reveal)).resolves.toBe(false)
    expect(reveal).toHaveBeenCalledTimes(1)
  })
})

describe('project card storage', () => {
  it('shows the asynchronously loaded directory size and scan details', () => {
    const html = renderToStaticMarkup(<ProjectCard project={project} onOpen={() => {}} desktop
      storage={{ projectId: project.id, files: 3, bytes: 1536, scannedAt: '2026-11-26T12:00:00+08:00' }} />)
    expect(html).toContain('容量 1.5 KB')
    expect(html).toContain('3 个普通文件')
    expect(html).toContain('跳过链接')
  })
  it('distinguishes loading, unavailable and empty storage states', () => {
    const card = (loading: boolean, error = false) => renderToStaticMarkup(<ProjectCard project={project} onOpen={() => {}}
      desktop storageLoading={loading} storageError={error} />)
    expect(card(true)).toContain('容量统计中…')
    expect(card(false, true)).toContain('容量暂不可用')
    expect(card(false)).toContain('暂无容量')
  })
  it('formats binary file sizes without pretending to measure allocated disk blocks', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(1024)).toBe('1 KB')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(1024 ** 3)).toBe('1 GB')
  })
})

describe('project card title copy and collection description', () => {
  it('puts a one-click title copy beside the project title', () => {
    const html = render(project, true)
    expect(html).toContain('dm-project-title-row')
    expect(html).toContain('dm-project-title-button')
    expect(html).toContain('复制剧名')
    expect(html).toContain('dm-project-copy')
    // The copy control must not be nested inside the open-project buttons.
    expect(html).not.toMatch(/<button[^>]*>(?:(?!<\/button>).)*<button/s)
  })
  it('offers the Douyin collection description entry beside the cover actions', () => {
    const html = render(project, true, undefined, () => undefined)
    expect(html).toContain('生成合集描述')
    expect(html).toContain('dm-project-actions')
  })
  it('keeps the collection entry hidden when the library page does not wire it', () => {
    expect(render(project, true, () => undefined)).not.toContain('生成合集描述')
  })
})
