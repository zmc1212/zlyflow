import { useMemo, useState } from 'react'
import { Alert, Collapse, Descriptions, Empty, Segmented, Table, Tag } from 'antd'
import { statusText, taskLabels } from './api'

type JsonObject = Record<string, unknown>
const normalized = (key: string) => key.replace(/[_\s-]/g, '').toLowerCase()
const labels: Record<string, string> = {
  batchid: '批次', project: '剧目', projectname: '剧目', episode: '集数', episodes: '分集进度', version: '版本', status: '状态', state: '状态',
  model: '生成模型', name: '名称', title: '标题', description: '说明', totalunits: '镜头总数', units: '镜头进度', unit: '镜号',
  donecount: '已完成', doingcount: '进行中', failedcount: '失败', totalcount: '总数', completedcount: '已完成', pendingcount: '待处理',
  plan: '生成方案', promptfile: '提示词文件', prompt: '提示词', outputs: '生成结果', output: '输出结果', path: '文件路径', localpath: '本地路径',
  finalvideo: '成片', covers: '发布封面', landscape: '横版封面', portrait: '竖版封面', publishing: '发布设置', publication: '发布记录',
  account: '发布账号', platform: '发布平台', publishat: '预约发布时间', publishedat: '发布时间', stopbeforepublish: '发布前暂停',
  humanreview: '人工审看', reviewedat: '审看时间', reviewstate: '审看状态', reviewreason: '审看说明', qualityhold: '质检意见',
  active: '当前生效', reason: '原因', message: '说明', note: '备注', notes: '备注', error: '错误信息', errors: '错误记录', warnings: '提示',
  createdat: '创建时间', updatedat: '更新时间', startedat: '开始时间', completedat: '完成时间', submittedat: '提交时间',
  duration: '时长（秒）', durationseconds: '时长（秒）', size: '文件大小（字节）', width: '宽度', height: '高度', take: 'Take',
  items: '条目', files: '文件', videos: '视频', images: '图片', shots: '分镜', stages: '制作阶段', steps: '执行步骤',
  selection: '选片', revision: '修订号', edits: '剪辑工程', sources: '来源', source: '来源', sourcerecord: '来源记录',
  publishedretention: '发布后清理', sourceretention: '原片保留', finalretention: '成片保留', retention: '保留记录',
  retained: '保留项', removed: '已移除', cleaned: '已清理', missing: '缺失项', supersededby: '替代版本',
  receipt: '发布回执', url: '链接', verifiedat: '核验时间', verification: '核验记录', method: '核验方式',
  schemaversion: '记录格式版本', id: 'ID', projectid: '项目 ID', seriesid: '剧集 ID', storyid: '场次 ID', assetid: '资产 ID',
  fileid: '文件 ID', sessionid: '会话 ID', taskid: '任务 ID', sha256: 'SHA-256', workflowsha256: '工作流 SHA-256',
}
const states: Record<string, string> = {
  configured_pending_submission: '已配置，待提交', not_submitted: '未提交', submitted: '已提交', pending: '待处理', queued: '排队中',
  succeeded: '已成功', success: '已成功', done: '已完成', partial: '部分完成', cancelled: '已取消', cleaned: '已清理', retained: '已保留',
  approved: '已审看', stale: '记录已失效', deferred: '暂缓', rejected: '审核未通过', failed: '失败', completed: '已完成', running: '进行中',
}
const fieldLabels = new Map(Object.entries(labels))
const stateLabels = new Map(Object.entries({ ...taskLabels, ...states }))
export const jsonFieldLabel = (key: string) => fieldLabels.get(normalized(key)) || key
export const isJsonObject = (value: unknown): value is JsonObject => value !== null && typeof value === 'object' && !Array.isArray(value)
const technical = (key: string) => normalized(key) !== 'batchid' && (/^(schema(version)?|id|projectid|seriesid|storyid|assetid|fileid|sessionid|taskid|sha256|workflowsha256)$/.test(normalized(key)) || /(?:Id|ID|Sha256|Hash|_id|_hash|_sha256)$/.test(key))
const scalar = (value: unknown) => !Array.isArray(value) && !isJsonObject(value)
const fieldOrder = (key: string) => {
  const priority = ['episode', 'unit', 'name', 'title', 'version', 'status', 'state', 'totalunits', 'donecount', 'doingcount', 'failedcount', 'account', 'reason', 'path']
  const index = priority.indexOf(normalized(key))
  return index < 0 ? priority.length : index
}

export function jsonValueText(value: unknown, key = ''): string {
  if (value === null || value === undefined) return '未记录'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'string') {
    if (!value) return '未填写'
    if (['status', 'state', 'reviewstate'].includes(normalized(key))) {
      // Raw records keep unknown states untouched instead of inventing a UI label.
      const label = stateLabels.get(value) || statusText(value, value)
      return typeof label === 'string' ? label : value
    }
  }
  return String(value)
}

export function parseJsonDocument(content: string): { value: unknown; error: boolean } {
  try { return { value: JSON.parse(content.replace(/^\uFEFF/, '')), error: false } } catch { return { value: null, error: true } }
}

function Value({ value, field = '', depth = 0 }: { value: unknown; field?: string; depth?: number }) {
  if (scalar(value)) {
    const text = jsonValueText(value, field)
    return ['status', 'state', 'reviewstate'].includes(normalized(field)) ? <Tag>{text}</Tag> : <span className="dm-json-value">{text}</span>
  }
  if (depth > 3 && !(isJsonObject(value) && Object.keys(value).every(technical))) return <Collapse size="small" items={[{ key: 'more', label: '展开详细内容', children: <Value value={value} field={field} /> }]} />
  if (Array.isArray(value)) {
    if (!value.length) return <span className="dm-muted">暂无记录</span>
    if (!value.every(isJsonObject)) return <ol className="dm-json-items">{value.map((item, index) => <li key={index}><Value value={item} depth={depth + 1} /></li>)}</ol>
    const keys = [...new Set(value.flatMap(item => Object.keys(item)))].filter(key => !technical(key) && value.some(item => scalar(item[key]) && item[key] !== undefined && String(item[key]).length <= 160))
      .sort((a, b) => fieldOrder(a) - fieldOrder(b)).slice(0, 6)
    if (!keys.length) return <Collapse items={value.map((item, index) => ({ key: String(index), label: `第 ${index + 1} 项`, children: <Value value={item} depth={depth + 1} /> }))} />
    const rows = value.map((item, index) => ({ index, item }))
    return <Table<{ index: number; item: JsonObject }> className="dm-json-table" size="small" rowKey="index" dataSource={rows} scroll={{ x: 'max-content' }}
      pagination={{ defaultPageSize: 10, hideOnSinglePage: true, showSizeChanger: true, pageSizeOptions: [10, 20, 50], showTotal: total => `共 ${total} 条` }}
      columns={keys.map(key => ({ title: jsonFieldLabel(key), key, render: (_, row) => <Value value={row.item[key]} field={key} depth={depth + 1} /> }))}
      expandable={{ defaultExpandedRowKeys: rows.length <= 3 ? rows.filter(row => Object.keys(row.item).some(key => !keys.includes(key) && !technical(key))).map(row => row.index) : [],
        rowExpandable: row => Object.keys(row.item).some(key => !keys.includes(key)),
        expandedRowRender: row => <Value value={Object.fromEntries(Object.entries(row.item).filter(([key]) => !keys.includes(key)))} depth={depth + 1} /> }} />
  }
  if (!isJsonObject(value) || !Object.keys(value).length) return <span className="dm-muted">暂无记录</span>
  const entries = Object.entries(value)
  const namedModel = (key: string, item: unknown): item is JsonObject => normalized(key) === 'model' && isJsonObject(item) && typeof item.name === 'string'
  const fields = entries.filter(([key, item]) => !technical(key) && (scalar(item) || namedModel(key, item)))
  const groups = entries.filter(([key, item]) => !technical(key) && !scalar(item) && !namedModel(key, item))
  const internals = entries.filter(([key]) => technical(key)).concat(entries.filter(([key, item]) => namedModel(key, item) && Object.keys(item).some(key => key !== 'name')).map(([key, item]) => [key, Object.fromEntries(Object.entries(item as JsonObject).filter(([key]) => key !== 'name'))]))
  return <div className="dm-json-object">
    {fields.length > 0 && <Descriptions size="small" bordered column={1} items={fields.map(([key, item]) => ({ key, label: jsonFieldLabel(key), children: <Value value={namedModel(key, item) ? item.name : item} field={key} depth={depth + 1} /> }))} />}
    {groups.map(([key, item]) => <section className="dm-json-section" key={key}><h3>{jsonFieldLabel(key)}{Array.isArray(item) && <span className="dm-muted">{item.length} 项</span>}</h3><Value value={item} field={key} depth={depth + 1} /></section>)}
    {internals.length > 0 && <Collapse className="dm-json-technical" size="small" items={[{ key: 'technical', label: `技术信息（${internals.length} 项）`, children: <Descriptions size="small" column={1} items={internals.map(([key, item]) => ({ key, label: jsonFieldLabel(key), children: <Value value={item} field={key} depth={depth + 1} /> }))} /> }]} />}
  </div>
}

const summaryTitle = (value: unknown) => isJsonObject(value) && 'batchId' in value ? '制作批次概览'
    : isJsonObject(value) && ('finalVideo' in value || 'publishing' in value) ? '后期工作流'
    : isJsonObject(value) && 'outputs' in value ? '生成记录' : '文件信息'

export function JsonSummary({ value, showHeading = true }: { value: unknown; showHeading?: boolean }) {
  if (isJsonObject(value) && !Object.keys(value).length || Array.isArray(value) && !value.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="文件中暂无记录" />
  return <div className="dm-json-summary">{showHeading && <h2>{summaryTitle(value)}</h2>}<Value value={value} /></div>
}

export default function JsonDocument({ content }: { content: string }) {
  const [mode, setMode] = useState('summary')
  const parsed = useMemo(() => parseJsonDocument(content), [content])
  return <div className="dm-json-document">
    <div className="dm-document-view"><h2>{mode === 'source' || parsed.error ? '文件原文' : summaryTitle(parsed.value)}</h2><Segmented aria-label="文件查看方式" value={parsed.error ? 'source' : mode} onChange={setMode} options={[{ value: 'summary', label: '关键信息', disabled: parsed.error }, { value: 'source', label: 'JSON 原文' }]} /></div>
    {parsed.error && <Alert type="warning" showIcon title="文件格式不完整，暂时显示原文" />}
    {mode === 'source' || parsed.error ? <pre className="dm-source">{content}</pre> : <JsonSummary value={parsed.value} showHeading={false} />}
  </div>
}
