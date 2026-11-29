import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Form, Image, Input, Modal, Segmented, Select, Spin, message } from 'antd'
import { ImagePlus } from 'lucide-react'
import { api, errorText, type CoverContext, type CoverGeneration, type CoverInputSource, type CoverVideo, type Detail } from './api'

const coverPath = (detail: Detail) => `/projects/${detail.projectId}/episodes/${detail.episode}`

function loadCoverContext(detail: Detail, scriptId = '', version = '') {
  const query = new URLSearchParams()
  if (scriptId) query.set('scriptId', scriptId)
  if (version) query.set('version', version)
  return api<CoverContext>(`${coverPath(detail)}/cover-context${query.size ? `?${query}` : ''}`)
}

type CoverDraft = { title: string; prompt: string }

export default function EpisodeCoverModal({ detail, onClose, onGenerated }: {
  detail: Detail; onClose: () => void; onGenerated?: (detail: Detail) => void
}) {
  const [context, setContext] = useState<CoverContext | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [source, setSource] = useState<CoverInputSource>('manual')
  const [version, setVersion] = useState('')
  const [videoId, setVideoId] = useState('')
  const [frameTime, setFrameTime] = useState<number | null>(null)
  const [drafts, setDrafts] = useState<Record<CoverInputSource, CoverDraft>>({
    script: { title: '', prompt: '' },
    video: { title: detail.projectName.slice(0, 80), prompt: '' },
    manual: { title: '', prompt: '' },
  })

  useEffect(() => {
    let active = true
    loadCoverContext(detail).then(value => {
      if (!active) return
      const videos = value.videos || []
      const video = [...videos].reverse().find(item => !item.blocked)
      setContext(value)
      setSource(value.prompt ? 'script' : video ? 'video' : 'manual')
      setVersion(value.version)
      setVideoId(video?.id || videos[videos.length - 1]?.id || '')
      setDrafts(current => ({ ...current, script: { title: value.title, prompt: value.prompt } }))
    }).catch(error => { if (active) setError(errorText(error)) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [detail.projectId, detail.episode])

  const videos = context?.videos || []
  const video = source === 'video' ? videos.find(item => item.id === videoId) : undefined
  const selectedVersion = context?.versions.find(item => item.version === (video?.version || version))
  const existing = selectedVersion?.covers || {}
  const blocked = video?.blocked || selectedVersion?.blocked
  const draft = drafts[source]
  const editing = !loading && !busy
  const inputReady = source === 'video' ? !!video && frameTime !== null
    : source === 'script' ? !!context?.scriptId && !context.scriptError && draft.prompt.trim().length >= 20
      : !!draft.prompt.trim()
  const canGenerate = !!context?.available && !blocked && editing && inputReady

  function changeDraft(change: Partial<CoverDraft>) {
    setDrafts(current => ({ ...current, [source]: { ...current[source], ...change } }))
  }

  async function selectScript(id: string) {
    setLoading(true)
    setError('')
    try {
      const value = await loadCoverContext(detail, id, version)
      setContext(value)
      setDrafts(current => ({ ...current, script: { title: value.title, prompt: value.prompt } }))
    } catch (error) { setError(errorText(error)) }
    finally { setLoading(false) }
  }

  async function generate() {
    if (!context || !canGenerate) return
    setBusy(true)
    setError('')
    try {
      const result = await api<CoverGeneration>(`${coverPath(detail)}/cover`, 'POST', {
        source, version: video?.version || version, title: draft.title,
        prompt: source === 'script' && draft.prompt === context.prompt ? '' : draft.prompt,
        ...(source === 'script' ? { scriptId: context.scriptId } : {}),
        ...(video ? { videoId: video.id, frameTime } : {}),
      })
      onGenerated?.(result.detail)
      if (result.registered) message.success(`已生成 ${result.version} 横竖封面并关联到本版`)
      else if (result.registrationError) message.warning(`横竖封面已保存。本版关联失败：${result.registrationError}`)
      else message.success('横竖封面已保存到本集')
      onClose()
    } catch (error) { setError(errorText(error)) }
    finally { setBusy(false) }
  }

  const titleField = <Form.Item label="封面标题" htmlFor="episode-cover-title">
    <Input id="episode-cover-title" value={draft.title} maxLength={80} disabled={!editing}
      onChange={event => changeDraft({ title: event.target.value })}
      placeholder={source === 'script' ? '默认取剧本标题' : '可选，也可在提示词中指定'} />
  </Form.Item>

  const promptField = <Form.Item label={source === 'video' ? '补充画面要求（选填）' : '生图提示词'} htmlFor="episode-cover-prompt">
    <Input.TextArea id="episode-cover-prompt" value={draft.prompt} rows={source === 'script' ? 8 : 4} maxLength={12000}
      disabled={!editing} onChange={event => changeDraft({ prompt: event.target.value })}
      placeholder={source === 'video' ? '例如保留两位主角，突出人物表情' : '描述人物、场景和构图'} />
  </Form.Item>

  return <Modal title="生成抖音封面" open onCancel={() => !busy && onClose()} closable={!busy}
    width={780} style={{ top: 24 }} styles={{ body: { maxHeight: 'calc(100vh - 190px)', overflowY: 'auto' } }}
    footer={[
      <Button key="cancel" disabled={busy} onClick={onClose}>取消</Button>,
      <Button key="generate" type="primary" loading={busy} disabled={!canGenerate}
        icon={<ImagePlus size={15} />} onClick={() => void generate()}>生成横竖两张封面</Button>,
    ]}>
    <div className="dm-episode-cover">
      {loading && !context && <div className="dm-loading"><Spin description="正在读取本集素材…" /></div>}
      {error && <Alert type="error" showIcon closable title="无法完成封面操作" description={error} onClose={() => setError('')} />}
      {context && <>
        <Segmented<CoverInputSource> aria-label="封面来源" value={source} disabled={!editing}
          options={[
            { label: '成片取帧', value: 'video', disabled: !videos.length },
            { label: '按剧本', value: 'script', disabled: !context.scripts.length },
            { label: '自定义提示词', value: 'manual' },
          ]} onChange={value => { setSource(value); setFrameTime(null); setError('') }} />
        {context.activeTask && <Alert type="warning" showIcon title={context.activeTask} />}
        {blocked && <Alert type="warning" showIcon title={video?.reason || selectedVersion?.reason || '本版不能替换封面'} />}
        <Form layout="vertical">
          {source === 'video' ? <>
            <Form.Item label="采用成片" htmlFor="episode-cover-video">
              <Select id="episode-cover-video" value={videoId} disabled={!editing}
                onChange={value => { setVideoId(value); setFrameTime(null); setError('') }}
                options={videos.map(item => ({ value: item.id, disabled: item.blocked, label: `${item.name} · ${item.version}` }))} />
            </Form.Item>
            <div className="dm-cover-video-layout">
              {video && <CoverFramePicker key={video.id} video={video} selected={frameTime} onSelect={setFrameTime} disabled={!editing || !!blocked} />}
              <div>{titleField}{promptField}</div>
            </div>
          </> : <>
            {source === 'script' && <>
              <Form.Item label="采用剧本" htmlFor="episode-cover-script">
                <Select id="episode-cover-script" value={context.scriptId} disabled={!editing} onChange={value => void selectScript(value)}
                  options={context.scripts.map(item => ({ value: item.id, label: `${item.name}${item.version ? ` · ${item.version}` : ''}` }))} />
              </Form.Item>
              {context.scriptError && <Alert type="warning" showIcon title={context.scriptError} />}
            </>}
            <Form.Item label="后期版本" htmlFor="episode-cover-version">
              <Select id="episode-cover-version" value={version} disabled={!editing} onChange={setVersion}
                options={context.versions.map(item => ({ value: item.version, disabled: item.blocked,
                  label: item.blocked ? `${item.version}（不可替换）` : item.version }))} />
            </Form.Item>
            {titleField}{promptField}
          </>}
        </Form>
        {video && !video.registered && !blocked && <div className="dm-muted">生成后会把封面关联到这条成片，供后续发布使用。</div>}
        {!video && selectedVersion && !selectedVersion.registerable && !blocked && <div className="dm-muted">本版封面将直接保存到本集图片目录。</div>}
        {Object.keys(existing).length > 0 && <div className="dm-cover-existing">
          <span>本版已登记封面</span>
          <div className="dm-inline">{Object.entries(existing).map(([kind, item]) => item?.url
            ? <Image key={kind} src={item.url} alt={kind === 'portrait' ? '竖版封面' : '横版封面'} width={96} />
            : null)}</div>
          <small>重新生成会更新本版采用的封面，旧图片仍可在本集找到。</small>
        </div>}
        {context.available ? <div className="dm-muted">
          调用云端生图服务可能产生费用。{source === 'video' && '仅上传所选画面。'}
        </div> : !context.activeTask && <Alert type="warning" showIcon
          title={context.unavailableReason || '请先在 AI 设置中配置封面生图'} />}
      </>}
    </div>
  </Modal>
}

function CoverFramePicker({ video, selected, onSelect, disabled }: {
  video: CoverVideo; selected: number | null; onSelect: (seconds: number | null) => void; disabled: boolean
}) {
  const player = useRef<HTMLVideoElement>(null)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState('')

  function selectFrame() {
    const media = player.current
    if (!media || media.seeking || media.readyState < 2) return
    if (media.ended) {
      setError('请把进度稍微往前拖动，再选取画面。')
      return
    }
    media.pause()
    setError('')
    onSelect(media.currentTime)
  }

  return <div>
    <video ref={player} className="dm-cover-video" aria-label="成片预览" controls playsInline preload="auto" src={video.url}
      onLoadedData={() => setReady(true)} onPlay={() => onSelect(null)}
      onSeeking={() => { onSelect(null); setError('') }}
      onError={() => { setReady(false); onSelect(null); setError('无法播放这条成片，可选择其他成片或改用自定义提示词。') }} />
    <div className="dm-cover-frame-action">
      <Button size="small" disabled={!ready || disabled} onClick={selectFrame}>选用当前画面</Button>
      <span className="dm-muted">{selected === null ? '拖动进度条选择画面' : `已选 ${selected.toFixed(2)} 秒`}</span>
    </div>
    {error && <Alert type="warning" showIcon title={error} />}
  </div>
}
