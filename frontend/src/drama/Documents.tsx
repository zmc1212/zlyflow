import { useEffect, useState } from 'react'
import { Alert, Button, Empty, Select, Spin } from 'antd'
import { ExternalLink, FileText } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { loadText, errorText, type FileRef } from './api'
import { isDesktopRuntime, openPath } from '../standalone/desktop'
import JsonDocument from './JsonDocument'

export function DocumentContent({ file, unit }: { file: FileRef | null; unit?: string }) {
  const [data, setData] = useState<{ content: string; format: string } | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setData(null); setError('')
    if (file) loadText(file.id).then(value => { if (active) setData(value) }).catch(e => { if (active) setError(errorText(e)) })
    return () => { active = false }
  }, [file?.id])
  if (!file) return <Empty description="没有可预览的文件" />
  if (error) return <Alert type="error" showIcon title="文件暂时无法打开" description={error} />
  if (!data) return <div className="dm-loading"><Spin description="正在读取文件…" /></div>
  let content = data.content
  if (unit && data.format === 'md') {
    const start = content.indexOf(`<!-- animation_prompt:start ${unit} -->`)
    const end = content.indexOf(`<!-- animation_prompt:end ${unit} -->`, start)
    if (start >= 0 && end > start) content = content.slice(start + `<!-- animation_prompt:start ${unit} -->`.length, end).trim()
  }
  return <div className="dm-document-content">
    <div className="dm-file-meta"><span title={file.path}>{file.name}{file.version ? ` · ${file.version}` : ''}</span>{isDesktopRuntime() && <Button size="small" icon={<ExternalLink size={13} />} onClick={() => void openPath(file.absolutePath)}>本机打开</Button>}</div>
    {data.format === 'md' ? <article className="dm-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{ img: ({ alt }) => <span className="dm-muted">[参考图片：{alt || '请在图片页查看'}]</span>, a: ({ children }) => <span>{children}</span> }}>{content}</ReactMarkdown></article> : data.format === 'json' ? <JsonDocument key={file.id} content={content} /> : <pre className="dm-source">{content}</pre>}
  </div>
}

export default function Documents({ files, initialId }: { files: FileRef[]; initialId?: string }) {
  const [selected, setSelected] = useState(initialId || '')
  const [version, setVersion] = useState('all')
  const versions = [...new Set(files.map(x => x.version))].sort((a, b) => b.localeCompare(a, undefined, { numeric: true }))
  const filtered = files.filter(x => version === 'all' || x.version === version).sort((a, b) => b.version.localeCompare(a.version, undefined, { numeric: true }))
  const file = filtered.find(x => x.id === selected) || filtered[0] || null
  useEffect(() => { if (initialId) setSelected(initialId) }, [initialId])
  if (!files.length) return <div className="dm-empty"><Empty description="这个阶段还没有本地文件" /></div>
  return <div className="dm-documents"><aside className="dm-document-list">
    <Select aria-label="筛选文档版本" value={version} onChange={setVersion} options={[{ value: 'all', label: '全部版本' }, ...versions.map(v => ({ value: v, label: v }))]} />
    {filtered.map(item => <button className={`dm-file-row ${item.id === file?.id ? 'active' : ''}`} key={item.id} onClick={() => setSelected(item.id)}><FileText size={16} /><span>{item.name}<small>{item.version}</small></span></button>)}
  </aside><div className="dm-reader"><DocumentContent file={file} /></div></div>
}
