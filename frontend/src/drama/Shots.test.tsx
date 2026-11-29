import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import Shots from './Shots'
import type { Detail, FileRef } from './api'

const video: FileRef = { id: 'take-02', name: 'S01E01_U01_视频_v002_take02.mp4', path: '02_分集制作/S01E01/04_生成素材/视频/v002/S01E01_U01_视频_v002_take02.mp4', absolutePath: '', kind: 'video',
  version: 'v002', unit: 'U01', take: 2, exists: true, availability: 'local', size: 30, url: '/fixture.mp4', assetId: 'asset-02',
  sha256: 'a'.repeat(64), duration: 5, promptFile: '', sourceRecord: '' }
const detail: Detail = {
  projectId: 'fixture', projectName: '删除素材夹具', episode: 'S01E01', path: '', documents: [], images: [], warnings: [],
  selection: { revision: 0, items: [], edits: {} }, videos: [video], workflows: [],
}
const render = (value: Detail) => renderToStaticMarkup(<Shots detail={value} onChange={() => {}} onRevise={() => {}} onDownload={() => {}} onDeleted={() => {}} />)

describe('shot video deletion', () => {
  it('offers deletion and states which related records are removed', () => {
    const html = render(detail)
    expect(html).toContain('删除素材')
    expect(html).toContain('删除这条素材')
    expect(html).toContain('生成记录')
    expect(html).toContain('工作流')
  })
  it('does not offer deletion for media already cleaned from disk', () => {
    const cleaned = render({ ...detail, videos: [{ ...video, exists: false, availability: 'cleaned', url: null }] })
    expect(cleaned).toMatch(/<button[^>]*disabled=""[^>]*>.*?删除这条素材/)
  })
})
