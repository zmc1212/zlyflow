import { useEffect, useMemo, useState } from 'react'
import { Alert, Button, Empty, Input, Select, Tag, message } from 'antd'
import { Check, ChevronLeft, ChevronRight, Film, FolderOpen, ListChecks } from 'lucide-react'
import { api, errorText, type Detail, type Selection, type FileRef } from './api'
import { DocumentContent } from './Documents'
import { isDesktopRuntime, revealPath } from '../standalone/desktop'

const availability = { local: '可播放', missing: '本地未找到', cleaned: '已按规则清理' }
const natural = (a: string, b: string) => a.localeCompare(b, 'zh-CN', { numeric: true })

export default function Shots({ detail, onChange }: { detail: Detail; onChange: (selection: Selection) => void }) {
  const clips = detail.videos.filter(x => x.kind === 'video')
  const units = useMemo(() => [...new Set(clips.map(x => x.unit))].sort(natural), [detail.videos])
  const [unit, setUnit] = useState(units[0] || '')
  const [version, setVersion] = useState('all')
  const [id, setId] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [playerError, setPlayerError] = useState('')
  const [promptId, setPromptId] = useState('')
  const [selectedOnly, setSelectedOnly] = useState(false)
  const versions = [...new Set(clips.map(x => x.version))].sort((a, b) => natural(b, a))
  const candidates = clips.filter(x => x.unit === unit && (version === 'all' || x.version === version))
  const picked = detail.selection.items.find(x => x.unit === unit)
  const file = candidates.find(x => x.id === id) || candidates.find(x => x.id === picked?.fileId) || [...candidates].sort((a, b) => natural(b.version, a.version))[0] || null
  const prompts = detail.documents.filter(x => x.kind === 'prompt' && !x.path.includes('/生成记录/'))
  const prompt = prompts.find(x => x.id === promptId) || prompts.find(x => x.path === file?.promptFile) || null
  useEffect(() => { setNote(picked?.note || ''); setPlayerError(''); setPromptId('') }, [file?.id, picked?.note])
  async function adopt(remove = false) {
    if (!file) return
    setBusy(true)
    try {
      const items = detail.selection.items.filter(x => x.unit !== unit)
      if (!remove) items.push({ fileId: file.id, unit: file.unit, note })
      items.sort((a, b) => natural(a.unit, b.unit))
      const selection = await api<Selection>(`/projects/${detail.projectId}/episodes/${detail.episode}/selection`, 'PUT', { revision: detail.selection.revision, items })
      onChange(selection)
      message.success(remove ? '已取消采用' : '选片已保存')
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  if (!clips.length) return <div className="dm-empty"><Empty description="本集还没有原片或原片生成记录" /><p className="dm-muted">生成记录中的已清理视频也会出现在这里，供追溯来源。</p></div>
  const shownUnits = selectedOnly ? units.filter(x => detail.selection.items.some(item => item.unit === x)) : units
  function thumbnail(item: FileRef) {
    return item.exists && item.url ? <video src={`${item.url}#t=0.15`} muted preload="metadata" aria-hidden="true" /> : <Film size={24} />
  }
  return <div className="dm-shots"><aside className="dm-units">
    <div className="dm-units-heading"><strong>镜头</strong><span>{units.length}</span></div>
    <Button size="small" type={selectedOnly ? 'primary' : 'default'} icon={<ListChecks size={14} />} onClick={() => setSelectedOnly(!selectedOnly)}>已选 {detail.selection.items.length}</Button>
    {shownUnits.map(value => <button key={value} className={`dm-unit ${unit === value ? 'active' : ''}`} onClick={() => { setUnit(value); setId('') }}><Film size={16} /><span>{value}<small>{clips.filter(x => x.unit === value).length} 个版本 / take</small></span>{detail.selection.items.some(x => x.unit === value) && <Check size={16} className="dm-accent" />}</button>)}
    {!shownUnits.length && <p className="dm-muted">尚未选片</p>}
  </aside><main className="dm-shot-stage">
    <div className="dm-shot-toolbar"><strong>{unit}</strong><Select aria-label="筛选原片版本" value={version} onChange={value => { setVersion(value); setId('') }} options={[{ label: '所有版本', value: 'all' }, ...versions.map(v => ({ label: v, value: v }))]} /><span className="dm-muted">{candidates.length} 条素材</span></div>
    <div className="dm-player">{file?.exists && file.url ? <video key={file.id} controls preload="metadata" src={file.url} onError={() => setPlayerError('该视频无法在播放器中解码，可尝试本机打开或核对文件。')} /> : <div className="dm-player-unavailable"><Film size={36} /><strong>{file ? availability[file.availability] : '这个版本没有对应素材'}</strong><p>{file?.availability === 'cleaned' ? '保留了原片来源与资产 ID。查看不会触发重新下载或生成。' : '选择其他版本，或检查生成记录和文件所在磁盘。'}</p></div>}</div>
    {playerError && <Alert type="warning" title={playerError} showIcon />}
    <div className="dm-shot-caption"><span title={file?.name}>{file?.name || '未选素材'}</span>{file && <Tag>{availability[file.availability]}</Tag>}</div>
    <div className="dm-takes">{candidates.map(item => <button key={item.id} className={`dm-take ${item.id === file?.id ? 'active' : ''}`} onClick={() => setId(item.id)}><div className="dm-take-image">{thumbnail(item)}{detail.selection.items.some(x => x.fileId === item.id) && <span className="dm-take-selected"><Check size={12} /> 已采用</span>}</div><strong>{item.version}{item.take ? ` · take ${String(item.take).padStart(2, '0')}` : ''}</strong><small>{item.duration ? `${Number(item.duration).toFixed(1)} 秒 · ` : ''}{availability[item.availability]}</small></button>)}</div>
    <div className="dm-take-nav"><Button size="small" icon={<ChevronLeft size={14} />} disabled={!file || candidates.indexOf(file) <= 0} onClick={() => file && setId(candidates[candidates.indexOf(file) - 1].id)}>上一条</Button><Button size="small" disabled={!file || candidates.indexOf(file) >= candidates.length - 1} onClick={() => file && setId(candidates[candidates.indexOf(file) + 1].id)}>下一条 <ChevronRight size={14} /></Button></div>
  </main><aside className="dm-shot-inspector">
    <div className="dm-inspector-section"><h3>采用素材</h3><p className="dm-muted">每个镜头保留一条选择，用于创建独立剪辑工程。</p>{picked && <div className="dm-current-pick"><Check size={14} /><span>已选 {clips.find(x => x.id === picked.fileId)?.version || picked.path}</span></div>}<Input.TextArea aria-label="选片备注" rows={2} value={note} onChange={e => setNote(e.target.value)} placeholder="记录表演、对白或构图上的选择理由" maxLength={2000} /><div className="dm-inline"><Button type="primary" icon={<Check size={15} />} loading={busy} disabled={!file?.exists || file.unit === '未标镜头'} onClick={() => void adopt()}>采用此片</Button>{picked && <Button disabled={busy} onClick={() => void adopt(true)}>取消采用</Button>}</div></div>
    <div className="dm-inspector-section"><h3>提示词</h3><Select aria-label="查看提示词文件" allowClear placeholder={file?.promptFile ? '关联的生成方案' : '选择本集提示词资料'} value={prompt?.id} onChange={value => setPromptId(value || '')} options={prompts.map(x => ({ label: x.name, value: x.id }))} />{prompt ? <DocumentContent file={prompt} unit={unit} /> : <p className="dm-muted">{file?.promptFile ? `记录中的提示词文件暂不可用：${file.promptFile}` : '这条素材未记录关联提示词，可在上方查看本集资料。'}</p>}</div>
    {file && <div className="dm-inspector-section"><h3>素材来源</h3><dl className="dm-metadata"><dt>版本</dt><dd>{file.version}</dd><dt>资产 ID</dt><dd>{file.assetId || '未登记'}</dd><dt>记录</dt><dd>{file.sourceRecord || '仅本地文件'}</dd><dt>路径</dt><dd>{file.path}</dd></dl>{isDesktopRuntime() && file.exists && <Button size="small" icon={<FolderOpen size={14} />} onClick={() => void revealPath(file.absolutePath)}>所在文件夹</Button>}</div>}
  </aside></div>
}
