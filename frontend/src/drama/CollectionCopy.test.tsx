import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { CollectionCopyEditor, collectionCopyTags } from './CollectionCopyModal'
import type { CollectionCopy } from './api'

const value: CollectionCopy = {
  projectId: 'fixture', projectName: '我的同事都开挂了', projectPath: 'G:/漫剧/01_剧集项目/我的同事都开挂了',
  collectionName: '女同事轮流来我工位', collectionNameSource: 'workflow', genre: '程序员职场轻喜剧',
  characters: ['周屿', '唐予宁'],
  tags: ['程序员', '职场日常', '前端开发'],
  hooks: [{ episode: 'S01E44', text: '改了名，显示成编号' }, { episode: 'S01E43', text: '名字里打了段代码' }],
  episodes: { total: 44, withCopy: 31, latest: 'S01E44' }, workflowCount: 44,
  description: '《女同事轮流来我工位》｜程序员职场轻喜剧\n改了名，显示成编号；名字里打了段代码。\n全剧共 44 集，周屿、唐予宁的职场日常。\n#女同事轮流来我工位 #程序员 #职场日常',
  generatedAt: '2026-11-18T10:00:00+08:00',
}

const render = (overrides: Partial<CollectionCopy> = {}) => renderToStaticMarkup(
  <CollectionCopyEditor value={{ ...value, ...overrides }} name={value.collectionName}
    description={value.description} busy={false} onName={() => {}} onDescription={() => {}} />)

describe('Douyin collection description editor', () => {
  it('shows the collection name, description, and every copy affordance', () => {
    const html = render()
    expect(html).toContain('合集名')
    expect(html).toContain('合集描述')
    expect(html).toContain('复制合集名')
    expect(html).toContain('复制合集描述')
    expect(html).toContain('复制话题')
    expect(html).toContain('女同事轮流来我工位')
    expect(html).toContain('全剧 44 集')
    expect(html).toContain('31 集已有发布文案')
    expect(html).toContain('参考每集看点')
    expect(html).toContain('S01E44')
    expect(html).toContain(`当前 ${value.description.length} 字（含话题）`)
  })
  it('explains where the collection name came from', () => {
    expect(render()).toContain('工作流里已登记的抖音合集')
    expect(render({ collectionNameSource: 'project' })).toContain('先沿用剧名')
    expect(render({ collectionNameSource: 'manual' })).toContain('你当前填写的名称')
  })
  it('keeps the topic chips ready to paste separately', () => {
    expect(collectionCopyTags(value)).toEqual(['#女同事轮流来我工位', '#程序员', '#职场日常', '#前端开发'])
  })
})
