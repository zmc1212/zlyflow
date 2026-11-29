import { useEffect, useState } from 'react'
import { Alert, Button, Input, Modal, Spin, Tag, message } from 'antd'
import { RefreshCw } from 'lucide-react'
import { api, errorText, type CollectionCopy } from './api'
import CopyTextButton from './CopyTextButton'

const COLLECTION_LIMIT = 40

export function collectionCopyTags(value: CollectionCopy) {
  return [value.collectionName, ...value.tags].filter(Boolean).map(tag => tag.startsWith('#') ? tag : `#${tag}`)
}

/** Presentational body so the copy affordances can be checked without a live backend. */
export function CollectionCopyEditor({ value, name, description, busy, onName, onDescription }: {
  value: CollectionCopy
  name: string
  description: string
  busy: boolean
  onName: (value: string) => void
  onDescription: (value: string) => void
}) {
  const source = value.collectionNameSource === 'workflow'
    ? '合集名取自本剧工作流里已登记的抖音合集'
    : value.collectionNameSource === 'manual'
      ? '合集名使用你当前填写的名称'
      : '还没找到已登记的抖音合集名，先沿用剧名'
  const topicText = collectionCopyTags(value).join(' ')
  return <>
    <Alert type="info" showIcon
      title={`全剧 ${value.episodes.total} 集 · ${value.episodes.withCopy} 集已有发布文案`}
      description={`${source}。描述按本剧已发布版本的标题、简介、话题和最新剧本整理，不调用模型、不写入文件；可直接修改后再复制。`} />
    <div className="dm-copy-form">
      <label htmlFor="dm-collection-name">合集名</label>
      <div className="dm-copy-field">
        <Input id="dm-collection-name" value={name} maxLength={COLLECTION_LIMIT} showCount
          disabled={busy} onChange={event => onName(event.target.value)}
          placeholder="抖音合集名称，默认沿用工作流登记的合集名" />
        <CopyTextButton text={name} label="合集名" success="已复制合集名" />
      </div>
      <label htmlFor="dm-collection-description">合集描述</label>
      <Input.TextArea id="dm-collection-description" value={description} rows={7} maxLength={1000}
        showCount disabled={busy} onChange={event => onDescription(event.target.value)}
        placeholder="可直接使用整理结果，也可以在这里修改" />
      <div className="dm-copy-meta">
        <span>当前 {description.length} 字（含话题），发到抖音前可再删减</span>
        <CopyTextButton text={description} label="合集描述" success="已复制合集描述" />
        {value.tags.length > 0 && <div className="dm-copy-tags">
          <span>参考话题</span>
          {value.tags.map(tag => <Tag key={tag}>#{tag}</Tag>)}
          <CopyTextButton text={topicText} label="话题" />
        </div>}
      </div>
      {value.hooks.length > 0 && <div className="dm-copy-sources">
        <span>参考每集看点</span>
        <div>{value.hooks.slice(0, 6).map(item => <Tag key={`${item.episode}-${item.text}`}>
          {item.episode} · {item.text}
        </Tag>)}</div>
      </div>}
    </div>
  </>
}

export default function CollectionCopyModal({ project, open, onClose }: {
  project: { id: string; name: string } | null
  open: boolean
  onClose: () => void
}) {
  const [value, setValue] = useState<CollectionCopy | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [variant, setVariant] = useState(0)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open || !project) return
    let active = true
    setValue(null); setName(''); setDescription(''); setVariant(0); setError(''); setBusy(false)
    setLoading(true)
    api<CollectionCopy>(`/projects/${project.id}/collection-copy`)
      .then(result => {
        if (!active) return
        setValue(result); setName(result.collectionName); setDescription(result.description)
      })
      .catch(e => { if (active) setError(errorText(e)) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
    // Reload from disk each time the dialog opens.
  }, [open, project?.id])

  function changeName(next: string) {
    setName(next)
    setDescription(current => {
      const lines = current.split('\n')
      if (!lines.length || !lines[0].startsWith('《')) return current
      const separator = lines[0].indexOf('｜')
      lines[0] = `《${next}》${separator >= 0 ? lines[0].slice(separator) : ''}`
      return lines.join('\n')
    })
  }

  async function regenerate() {
    if (!project || !value) return
    const next = variant + 1
    setBusy(true); setError('')
    try {
      const result = await api<CollectionCopy>(`/projects/${project.id}/collection-copy`, 'POST',
        { collectionName: name.trim(), variant: next })
      setValue(result); setName(result.collectionName); setDescription(result.description)
      setVariant(next)
    } catch (e) {
      message.error(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  function requestRegenerate() {
    if (!value || busy) return
    if (description.trim() && description !== value.description) {
      Modal.confirm({
        title: '换一组看点会覆盖当前描述',
        content: '你手动改过的描述会被新的整理结果替换，是否继续？',
        okText: '继续', cancelText: '取消',
        onOk: () => void regenerate(),
      })
      return
    }
    void regenerate()
  }

  const footer = [
    <Button key="close" disabled={busy} onClick={onClose}>关闭</Button>,
    <Button key="refresh" icon={<RefreshCw size={14} />} loading={busy} disabled={!value || !value.hooks.length}
      onClick={requestRegenerate}>换一组看点</Button>,
    <CopyTextButton key="copy" type="primary" size="middle" text={description} label="合集描述"
      success="已复制合集描述" className="dm-copy-primary">复制合集描述</CopyTextButton>,
  ]

  return <Modal title={project ? `生成《${project.name}》抖音合集描述` : '生成抖音合集描述'}
    open={open} onCancel={() => !busy && onClose()} width={700} footer={footer}
    style={{ top: 24 }} styles={{ body: { maxHeight: 'calc(100vh - 220px)', overflowY: 'auto' } }}>
    {loading && !value ? <div className="dm-loading"><Spin description="正在整理本剧已发布文案与剧本…" /></div> : <>
      {error && <Alert type="error" showIcon closable title="无法整理合集描述" description={error}
        onClose={() => setError('')} />}
      {value && <CollectionCopyEditor value={value} name={name} description={description} busy={busy}
        onName={changeName} onDescription={setDescription} />}
    </>}
  </Modal>
}
