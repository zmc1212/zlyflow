import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import PhotoPost, { addAllImageRows, editorFrom, parseTags } from './PhotoPost'
import type { Detail, PhotoImage, PhotoPostContext } from './api'

const detail: Detail = {
  projectId: 'p1', projectName: '图文夹具', episode: 'S01E01', path: '', documents: [], videos: [], images: [],
  workflows: [], warnings: [], selection: { revision: 0, items: [], edits: {} },
}

const context: PhotoPostContext = {
  projectId: 'p1', projectName: '图文夹具', episode: 'S01E01',
  draftPath: '02_分集制作/S01E01/06_后期工程/图文作品/S01E01_图文作品.json',
  imageFolder: '03_交付成片/S01E01/图文',
  imageFolderPath: 'D:/workspace/01_剧集项目/图文夹具/03_交付成片/S01E01/图文',
  scripts: [{ id: 's1', name: 'S01E01_剧本_v001.md', version: 'v001', path: 'script.md' }],
  script: { id: 's1', name: 'S01E01_剧本_v001.md', version: 'v001', path: 'script.md' },
  scriptType: 'photo', isPhoto: true, scriptTitle: '雨夜便利店',
  pages: [
    { index: 1, heading: '第1页', caption: '三年前，她离开了。', visual: '雨夜便利店', prompt: 'cinematic rain', text: '' },
    { index: 2, heading: '第2页', caption: '三年后，我回来了。', visual: '发布会', prompt: '', text: '' },
  ],
  suggested: { title: '雨夜便利店', description: '三年前，她离开了。\n三年后，我回来了。', tags: ['都市情感'], collection: '图文夹具' },
  images: [{ path: 'img/p1.png', name: 'p1.png', url: '/p1', size: 100, width: 1080, height: 1440,
    sha256: 'a'.repeat(64), exists: true, folder: '04_生成素材/图片/图文' }],
  draft: {
    project: '图文夹具', episode: 'S01E01', kind: 'photo', scriptId: 's1', scriptPath: 'script.md',
    scriptType: 'photo', title: '雨夜便利店', description: '三年前，她离开了。', tags: ['都市情感'],
    collection: { name: '' }, declaration: '', account: 'fixture', images: [], revision: 0,
    status: 'draft', updatedAt: '2026-11-18T12:00:00+08:00', publication: {},
  },
  limits: { images: 35, imageBytes: 52428800, title: 20, description: 1000, caption: 200, tags: 10, tagLength: 20 },
  knownAccounts: ['fixture'], channel: { chrome: 'chrome.exe', chromeReady: true, running: true,
    loginRequired: false, port: 9333, profileReady: true },
  preparation: {}, publishReady: false, reasons: [],
}

const render = (value = context) => renderToStaticMarkup(<PhotoPost detail={detail} initialContext={value} desktop reveal={async () => true} />)

describe('photo post editor', () => {
  it('prefills script pages as ordered, captioned rows', () => {
    const editor = editorFrom(context)
    expect(editor.title).toBe('雨夜便利店')
    expect(editor.rows).toHaveLength(2)
    expect(editor.rows[0]).toMatchObject({ path: '', caption: '三年前，她离开了。', page: 0 })
    expect(render()).toContain('纯图文剧本')
    expect(render()).toContain('打开图文文件夹')
    expect(render()).toContain('刷新图片')
    expect(render()).toContain('上传图片')
    expect(render()).toContain('点击上传 / 拖入图片')
    expect(render()).toContain('一键加入全部图片')
    expect(render()).toContain('内容由AI生成')
    expect(render()).not.toContain('按图片顺序配图')
    expect(render()).toContain('第1页')
    expect(render()).toContain('还有 2 页未配图')
  })

  it('prefers saved draft images and explains an awaiting preparation', () => {
    const saved: PhotoPostContext = { ...context, draft: { ...context.draft,
      images: [{ path: 'img/p1.png', caption: '封面文案', sha256: 'a'.repeat(64) }],
      revision: 3 },
      preparation: { id: 'prep', state: 'awaiting_publish_confirm', publishClickCount: 0, preparedAt: '2026-11-18T13:00:00+08:00' } }
    const segments = editorFrom(saved).rows
    expect(segments).toEqual([{ path: 'img/p1.png', caption: '封面文案' }])
    const html = render(saved)
    expect(html).toContain('发布页已准备完成，尚未提交')
    expect(html).toContain('确认发布（仅一次）')
    expect(html).toContain('放弃本次准备')
  })

  it('keeps video scripts usable manually and shows the detection hint', () => {
    const video: PhotoPostContext = { ...context, scriptType: 'video', isPhoto: false, pages: [] }
    const html = render(video)
    expect(html).toContain('未识别为图文剧本')
    expect(html).toContain('本集剧本不是纯图文剧本')
  })

  it('adds every image from every folder in one pass', () => {
    const image = (path: string, folder: string): PhotoImage => ({
      ...context.images[0], path, name: path.split('/').pop() || path, folder,
    })
    const images = [
      image('04_生成素材/图片/场景/1.png', '04_生成素材/图片/场景'),
      image('03_交付成片/S01E01/图文/子目录/2.png', '03_交付成片/S01E01/图文/子目录'),
      image('04_生成素材/图片/人物/3.png', '04_生成素材/图片/人物'),
    ]
    const rows = [{ path: '', caption: '第一页', page: 0 }, { path: '', caption: '第二页', page: 1 }]
    expect(addAllImageRows(rows, images, 35)).toEqual([
      { path: images[0].path, caption: '第一页', page: 0 },
      { path: images[1].path, caption: '第二页', page: 1 },
      { path: images[2].path, caption: '' },
    ])
    expect(rows[0].path).toBe('')
  })

  it('does not duplicate selected images and caps the added rows', () => {
    const images = ['a.png', 'b.png', 'c.png'].map(path => ({ ...context.images[0], path, name: path }))
    const next = addAllImageRows([{ path: 'a.png', caption: '保留' }], images, 2)
    expect(next.map(row => row.path)).toEqual(['a.png', 'b.png'])
  })

  it('autofills title, description, tags, collection and the AI declaration without a script', () => {
    const empty: PhotoPostContext = {
      ...context, script: null, pages: [],
      suggested: { title: '', description: '', tags: [], collection: '' },
      draft: { ...context.draft, title: '', description: '', tags: [], collection: { name: '' }, declaration: '' },
    }
    const editor = editorFrom(empty)
    expect(editor.title).toBe('图文夹具 S01E01')
    expect(editor.description).toBe('图文夹具 S01E01 图文作品')
    expect(editor.tags).toBe('图文夹具')
    expect(editor.collection).toBe('图文夹具')
    expect(editor.declaration).toBe('内容由AI生成')
  })

  it('normalizes tags and handles an empty context', () => {
    expect(parseTags('都市情感, 逆袭  都市情感 #反转')).toEqual(['都市情感', '逆袭', '反转'])
    expect(editorFrom(null).rows).toEqual([])
  })

  it('shows published status without offering a second click', () => {
    const published: PhotoPostContext = { ...context, draft: { ...context.draft, status: 'published',
      publication: { status: 'published', receipt: 'receipt.json', publishClickedAt: '2026-11-18T14:00:00+08:00',
        verification: { visibleStatus: '作品管理：已发布' } } } }
    const html = render(published)
    expect(html).toContain('图文发布状态：已发布')
    expect(html).toContain('作品管理：已发布')
    expect(html).not.toContain('确认发布（仅一次）')
  })
})
