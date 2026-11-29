import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import JsonDocument, { JsonSummary, jsonFieldLabel, jsonValueText, parseJsonDocument } from './JsonDocument'

describe('JSON document information view', () => {
  it('turns batch records into readable status and nested episode / shot progress', () => {
    const html = renderToStaticMarkup(<JsonSummary value={{ schemaVersion: 2, batchId: '验证批次', project_id: 'internal-project',
      model: { id: 'internal-model', name: 'Pally-Video' }, totalUnits: 1, status: 'configured_pending_submission',
      episodes: [{ episode: 'S01E21', version: 'v022', units: [{ unit: 'U91', status: 'not_submitted', doneCount: 0, doingCount: 0, failedCount: 0 }] }] }} />)
    for (const text of ['制作批次概览', '验证批次', '镜头总数', '已配置，待提交', 'Pally-Video', '分集进度', 'S01E21', 'v022', '镜头进度', 'U91', '未提交', '已完成', '进行中', '失败', '技术信息']) expect(html).toContain(text)
    expect(html).not.toContain('internal-project')
    expect(html).not.toContain('internal-model')
  })

  it('preserves unrecognized fields, false, zero, arrays and unknown states without inventing meaning', () => {
    const html = renderToStaticMarkup(<JsonSummary value={{ valid: false, budget: 0, customField: '原始内容', status: 'future_state', notes: ['说明一', null] }} />)
    for (const text of ['valid', '否', '>0<', 'customField', '原始内容', 'future_state', '说明一', '未记录']) expect(html).toContain(text)
    expect(jsonValueText('published', 'message')).toBe('published')
    expect(jsonValueText('published', 'status')).toBe('已发布')
    expect(jsonFieldLabel('constructor')).toBe('constructor')
    expect(jsonValueText('__proto__', 'status')).toBe('__proto__')
    expect(renderToStaticMarkup(<JsonSummary value={JSON.parse('{"constructor":"保留字段","status":"__proto__"}')} />)).toContain('保留字段')
  })

  it('keeps workflow account, cover paths and human review separate from published status', () => {
    const html = renderToStaticMarkup(<JsonSummary value={{ status: 'ready_for_review', finalVideo: { path: '成片.mp4' },
      publishing: { account: '本剧账号', stopBeforePublish: true }, humanReview: { reviewedAt: '2026-11-03T10:00:00+08:00' },
      covers: { portrait: { path: '竖版.png' } } }} />)
    for (const text of ['后期工作流', '待审看', '成片.mp4', '发布账号', '本剧账号', '发布前暂停', '是', '人工审看', '竖版封面', '竖版.png']) expect(html).toContain(text)
    expect(html).not.toContain('已发布')
  })

  it('offers source view and falls back to untouched content for malformed JSON', () => {
    const html = renderToStaticMarkup(<JsonDocument content={'{"status":'} />)
    expect(html).toContain('文件格式不完整，暂时显示原文')
    expect(html).toContain('JSON 原文')
    expect(html).toContain('&quot;status&quot;:')
    expect(parseJsonDocument('\uFEFF{"status":"draft"}')).toEqual({ value: { status: 'draft' }, error: false })
    expect(parseJsonDocument('false')).toEqual({ value: false, error: false })
  })

  it('handles empty documents and mixed arrays without throwing', () => {
    expect(renderToStaticMarkup(<JsonSummary value={[]} />)).toContain('文件中暂无记录')
    expect(renderToStaticMarkup(<JsonSummary value={{}} />)).toContain('文件中暂无记录')
    expect(renderToStaticMarkup(<JsonSummary value={[{ unit: 'U01' }, '保留文字', false]} />)).toContain('保留文字')
  })
})
