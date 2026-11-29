import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import Images, { imageFolderAvailable, openImageFolder } from './Images'
import type { Detail, FileRef } from './api'

const cover: FileRef = {
  id: 'cover-01', name: 'S01E01_抖音封面_竖版_3x4_v001.png',
  path: '02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_抖音封面_竖版_3x4_v001.png',
  absolutePath: 'G:/漫剧/01_剧集项目/夹具/02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_抖音封面_竖版_3x4_v001.png',
  kind: 'image', version: 'v001', unit: '', take: null, exists: true, availability: 'local', size: 2048,
  url: '/api/drama/files/cover-01/media', assetId: '', sha256: '', duration: 0, promptFile: '', sourceRecord: '',
}
const render = (images: FileRef[], desktop: boolean) =>
  renderToStaticMarkup(<Images images={images} desktop={desktop} reveal={async () => true} />)

const detail: Detail = {
  projectId: 'fixture', projectName: '测试剧目', episode: 'S01E01', path: 'G:/漫剧/测试剧目/02_分集制作/S01E01',
  documents: [], videos: [], images: [], workflows: [], warnings: [], selection: { revision: 0, items: [], edits: {} },
}

describe('cover image folder shortcut', () => {
  it('offers opening the containing folder for existing images in the desktop shell', () => {
    const html = render([cover], true)
    expect(html).toContain('打开所在文件夹')
    expect(html).toContain('S01E01_抖音封面_竖版_3x4_v001.png')
  })
  it('hides the shortcut in a plain browser and for cleaned files', () => {
    expect(render([cover], false)).not.toContain('打开所在文件夹')
    expect(render([{ ...cover, exists: false, availability: 'cleaned', url: null }], true)).not.toContain('打开所在文件夹')
    expect(imageFolderAvailable({ ...cover, absolutePath: '' }, true)).toBe(false)
  })
  it('reveals the exact local file so Explorer selects it in the folder', async () => {
    const reveal = vi.fn(async (_path: string) => true)
    await expect(openImageFolder(cover, reveal)).resolves.toBe(true)
    expect(reveal).toHaveBeenCalledWith(cover.absolutePath)
  })
  it('reports a real failure instead of a successful unit result from the shell', async () => {
    const reveal = vi.fn(async (_path: string) => false)
    await expect(openImageFolder(cover, reveal)).resolves.toBe(false)
  })
  it('keeps the empty state when the episode has no images', () => {
    expect(render([], true)).toContain('本集还没有图片和封面')
  })
  it('offers cover generation when the episode has no scripts, workflows or images', () => {
    const html = renderToStaticMarkup(<Images images={[]} detail={detail} desktop reveal={async () => true} />)
    expect(html).toContain('生成封面')
    expect(html).toContain('用成片画面、剧本或自定义提示词')
    expect(html).toContain('抖音横竖封面')
    expect(html).toContain('本集还没有图片和封面')
  })
})
