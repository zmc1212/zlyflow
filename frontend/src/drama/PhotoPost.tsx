import { useEffect, useMemo, useRef, useState } from 'react'
import { Alert, AutoComplete, Button, Empty, Image, Input, Modal, Select, Spin, Tag, message } from 'antd'
import { ArrowDown, ArrowUp, FolderOpen, Images, Plus, RefreshCw, Save, Send, Trash2, Upload, XCircle } from 'lucide-react'
import { api, errorText, loadPublishOptions, uploadFile, type Detail, type PhotoImage, type PhotoPostContext, type PhotoPublication, type PhotoUploadResult } from './api'
import { isDesktopRuntime, openPath } from '../standalone/desktop'

export type PhotoRow = { path: string; caption: string; page?: number }
export type PhotoEditor = {
  scriptId: string; title: string; description: string; tags: string; collection: string
  declaration: string; account: string; rows: PhotoRow[]
}

/** Build the editable rows from the saved draft, or from parsed script pages. */
export function editorFrom(context: PhotoPostContext | null | undefined): PhotoEditor {
  if (!context) {
    return { scriptId: '', title: '', description: '', tags: '', collection: '', declaration: '', account: '', rows: [] }
  }
  const draft = context.draft
  const saved = draft.images || []
  const rows: PhotoRow[] = saved.length
    ? saved.map(item => ({ path: item.path, caption: item.caption || '' }))
    : (context.pages || []).map(page => ({ path: '', caption: page.caption || '', page: page.index - 1 }))
  const fallbackTitle = [context.projectName, context.episode].filter(Boolean).join(' ')
  const suggestedTags = context.suggested?.tags?.length
    ? context.suggested.tags
    : (context.projectName ? [context.projectName] : [])
  return {
    scriptId: draft.scriptId || context.script?.id || '',
    title: draft.title || context.suggested?.title || fallbackTitle || context.episode,
    description: draft.description || context.suggested?.description || `${fallbackTitle} 图文作品`.trim(),
    tags: (draft.tags?.length ? draft.tags : suggestedTags).join(' '),
    collection: draft.collection?.name || context.suggested?.collection || context.projectName || '',
    declaration: draft.declaration || '内容由AI生成',
    account: draft.account || context.knownAccounts?.[0] || '',
    rows,
  }
}

export function parseTags(value: string): string[] {
  return [...new Set(value.split(/[\s,，、#]+/).map(item => item.trim()).filter(Boolean))].slice(0, 10)
}

/** Fill empty page rows first, then append every remaining candidate image. */
export function addAllImageRows(rows: PhotoRow[], images: PhotoImage[], limit: number): PhotoRow[] {
  const used = new Set(rows.map(row => row.path).filter(Boolean))
  const remaining = images.filter(item => !used.has(item.path))
  const next = rows.map(row => {
    if (row.path || !remaining.length) return row
    return { ...row, path: remaining.shift()!.path }
  })
  for (const item of remaining) next.push({ path: item.path, caption: '' })
  return next.slice(0, Math.max(0, limit))
}

const basePath = (detail: Detail) => `/projects/${detail.projectId}/episodes/${detail.episode}/photo-post`

export const PHOTO_DECLARATIONS = ['内容由AI生成', '虚构演绎，仅供娱乐', '个人观点，仅供参考', '取材网络']

const preparationText: Record<string, string> = {
  preparing: '正在准备发布页', awaiting_publish_confirm: '已准备，等待确认发布', publishing: '正在提交',
  published: '已发布', reviewing: '审核中', unverified: '结果待人工核对', failed: '准备失败', abandoned: '已放弃',
}

function publicationLabel(publication: PhotoPublication): string {
  return ({ published: '已发布', reviewing: '审核中', rejected: '未通过', unverified: '结果待核对' } as Record<string, string>)[publication.status || ''] || '待发布'
}

export default function PhotoPost({ detail, activeTask = false, initialContext, desktop = isDesktopRuntime(), reveal = openPath }: {
  detail: Detail; activeTask?: boolean; initialContext?: PhotoPostContext
  desktop?: boolean; reveal?: (path: string) => Promise<boolean>
}) {
  const [context, setContext] = useState<PhotoPostContext | null>(initialContext || null)
  const [editor, setEditor] = useState<PhotoEditor>(() => editorFrom(initialContext))
  const [loading, setLoading] = useState(!initialContext)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [autoPublish, setAutoPublish] = useState(false)
  const [projectAccounts, setProjectAccounts] = useState<string[]>([])
  const fileInput = useRef<HTMLInputElement | null>(null)
  const uploadStart = useRef<number | null>(null)

  const path = basePath(detail)

  function apply(value: PhotoPostContext) {
    setContext(value)
    setEditor(editorFrom(value))
  }

  async function load(scriptId = '') {
    setLoading(true); setError('')
    try {
      const query = scriptId ? `?scriptId=${encodeURIComponent(scriptId)}` : ''
      apply(await api<PhotoPostContext>(`${path}${query}`))
    } catch (e) {
      setError(errorText(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!initialContext) void load()
    // The editor reloads when the episode changes; script switches call load()
    // explicitly so unsaved edits can be confirmed first.
  }, [detail.projectId, detail.episode])

  useEffect(() => {
    let active = true
    loadPublishOptions(detail.projectId)
      .then(options => { if (active) setProjectAccounts(options.knownAccounts || []) })
      .catch(() => { /* Account history is optional; the field still accepts input. */ })
    return () => { active = false }
  }, [detail.projectId])

  const dirty = useMemo(() => !!context && JSON.stringify(editor) !== JSON.stringify(editorFrom(context)), [context, editor])
  const preparation = context?.preparation || {}
  const publication = context?.draft.publication || {}
  const confirmedPublished = ['published', 'reviewing'].includes(publication.status || '')
  const unresolved = preparation.state === 'unverified'
  const published = confirmedPublished || unresolved
  const awaiting = preparation.state === 'awaiting_publish_confirm'
  const imageOptions = (context?.images || []).map(item => ({
    value: item.path,
    label: `${item.name}${item.width && item.height ? ` · ${item.width}×${item.height}` : ''} · ${item.folder}`,
    title: item.folder,
  }))
  const accountOptions = [...new Set([...(context?.knownAccounts || []), ...projectAccounts, editor.account]
    .map(value => value.trim()).filter(Boolean))]
  const missingRows = editor.rows.filter(row => !row.path).length
  const canPrepare = !!context && !activeTask && !busy && !published && !awaiting
    && context.channel.chromeReady && editor.rows.length > 0 && missingRows === 0
    && editor.rows.length <= (context.limits.images || 35)
    && !!editor.title.trim() && !!editor.description.trim()

  function update(patch: Partial<PhotoEditor>) {
    setEditor(current => ({ ...current, ...patch }))
  }

  function updateRow(index: number, patch: Partial<PhotoRow>) {
    setEditor(current => ({ ...current,
      rows: current.rows.map((row, position) => position === index ? { ...row, ...patch } : row) }))
  }

  function moveRow(index: number, delta: number) {
    setEditor(current => {
      const target = index + delta
      if (target < 0 || target >= current.rows.length) return current
      const rows = [...current.rows]
      const [row] = rows.splice(index, 1)
      rows.splice(target, 0, row)
      return { ...current, rows }
    })
  }

  function openPicker(start: number | null) {
    uploadStart.current = start
    fileInput.current?.click()
  }

  async function uploadImages(files: File[], start: number | null) {
    if (!context || !files.length || busy) return
    const allowed = ['image/png', 'image/jpeg', 'image/webp']
    for (const file of files) {
      if (!allowed.includes(file.type) && !/\.(png|jpe?g|webp)$/i.test(file.name)) {
        setError(`「${file.name}」不是支持的图片格式，请使用 png、jpg、jpeg 或 webp。`)
        return
      }
      if (file.size > context.limits.imageBytes) {
        setError(`「${file.name}」超过 ${Math.round(context.limits.imageBytes / 1024 / 1024)} MB，请先压缩后重试。`)
        return
      }
    }
    setBusy('upload'); setError('')
    try {
      let rows = [...editor.rows]
      let first = true
      for (const file of files) {
        const result = await uploadFile<PhotoUploadResult>(`${path}/images`, file)
        const image = result.image
        setContext(current => current
          ? { ...current, images: [...current.images.filter(item => item.path !== image.path), image] }
          : result.context)
        if (first && start !== null && start < rows.length) {
          rows[start] = { ...rows[start], path: image.path }
        } else {
          const empty = rows.findIndex((row, index) => !row.path && (start === null || index >= start))
          if (empty >= 0) rows[empty] = { ...rows[empty], path: image.path }
          else rows.push({ path: image.path, caption: '' })
        }
        first = false
      }
      setEditor(current => ({ ...current, rows }))
      message.success(`已上传 ${files.length} 张图片；原图已保存到本集图文目录，可继续调整顺序`)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy('')
    }
  }

  async function openFolder() {
    if (!context) return
    setBusy('folder'); setError('')
    try {
      const folder = await api<{ path: string }>(`${path}/folder`, 'POST')
      const opened = await reveal(folder.path)
      if (!opened) setError(`无法打开图文文件夹，请手动打开：${folder.path}`)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy('')
    }
  }

  async function refreshImages() {
    if (!context) return
    setBusy('refresh-images'); setError('')
    try {
      const query = editor.scriptId ? `?scriptId=${encodeURIComponent(editor.scriptId)}` : ''
      const value = await api<PhotoPostContext>(`${path}${query}`)
      setContext(current => current ? {
        ...current, images: value.images, imageFolderPath: value.imageFolderPath,
        channel: value.channel, preparation: value.preparation,
        publishReady: value.publishReady, reasons: value.reasons,
      } : value)
      message.success(`已重新扫描本集图片，共 ${value.images.length} 张；新图可在配图下拉框中选择`)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy('')
    }
  }

  async function fillAllImages() {
    if (!context) return
    setBusy('fill-images'); setError('')
    try {
      const query = editor.scriptId ? `?scriptId=${encodeURIComponent(editor.scriptId)}` : ''
      const value = await api<PhotoPostContext>(`${path}${query}`)
      setContext(current => current ? {
        ...current, images: value.images, imageFolderPath: value.imageFolderPath,
        channel: value.channel, preparation: value.preparation,
        publishReady: value.publishReady, reasons: value.reasons,
      } : value)
      if (!value.images.length) {
        message.warning('没有找到可加入的图片；请先上传，或把图片放进本集图片目录后重试')
        return
      }
      const rows = addAllImageRows(editor.rows, value.images, value.limits.images)
      setEditor(current => ({ ...current, rows }))
      const count = rows.filter(row => row.path).length
      const folders = new Set(rows.map(row => value.images.find(item => item.path === row.path)?.folder).filter(Boolean)).size
      if (value.images.length > value.limits.images) {
        message.warning(`本集共 ${value.images.length} 张图片，抖音最多 ${value.limits.images} 张；已保留前 ${count} 页`)
      } else {
        message.success(`已一键加入 ${count} 张图片，来自 ${folders} 个文件夹；请核对顺序和文案`)
      }
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy('')
    }
  }

  function resetRows() {
    if (!context) return
    const next = (context.pages || []).map(page => ({ path: '', caption: page.caption || '', page: page.index - 1 }))
    setEditor(current => ({ ...current, rows: next.length ? next : [] }))
    message.info('已按剧本页重置配图行，需要重新选择图片')
  }

  function payload() {
    return {
      revision: context?.draft.revision || 0,
      scriptId: editor.scriptId,
      title: editor.title,
      description: editor.description,
      tags: parseTags(editor.tags),
      images: editor.rows.filter(row => row.path).map(row => ({ path: row.path, caption: row.caption.slice(0, 200) })),
      collection: editor.collection,
      declaration: editor.declaration,
      account: editor.account,
    }
  }

  async function persist(): Promise<PhotoPostContext> {
    const value = await api<PhotoPostContext>(path, 'PUT', payload())
    apply(value)
    return value
  }

  async function save(quiet = false) {
    if (busy) return
    setBusy('save'); setError('')
    try {
      await persist()
      if (!quiet) message.success(missingRows ? `草稿已保存；还有 ${missingRows} 页未配图，不会载入发布` : '图文草稿已保存')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function prepare() {
    if (!canPrepare || busy) return
    setBusy('prepare'); setError('')
    try {
      const saved = await persist()
      if (!editor.rows.every(row => row.path)) throw new Error('还有页面没有配图，请先补齐或删除该页')
      const prepared = await api<PhotoPostContext>(`${path}/prepare`, 'POST',
        { revision: saved.draft.revision, account: editor.account, autoPublish })
      apply(prepared)
      message.success(autoPublish
        ? '发布页已准备完成，已按本次授权点击发布一次并读取结果'
        : '发布页已准备完成，尚未点击发布；核对截图和网页后点击“确认发布”')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function confirm() {
    if (!context || busy) return
    setBusy('confirm'); setError('')
    try {
      const value = await api<PhotoPostContext>(`${path}/confirm`, 'POST', { revision: context.draft.revision })
      apply(value)
      message.success('已点击发布一次，并读取到创作者中心结果；请核对作品管理')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function abandon() {
    if (!context || busy) return
    setBusy('abandon'); setError('')
    try {
      apply(await api<PhotoPostContext>(`${path}/abandon`, 'POST', { expectedUpdatedAt: context.draft.updatedAt }))
      message.success('已放弃本次发布准备；发布页已关闭，未点击发布')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function launchChannel() {
    setBusy('channel'); setError('')
    try {
      await api('/ai/browser-channel/launch', 'POST')
      message.success('已打开管理器专用 Chrome，请在该窗口扫码登录抖音创作者中心')
      await load(editor.scriptId)
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  function changeScript(scriptId: string) {
    const applyChange = () => void load(scriptId)
    if (!dirty) { applyChange(); return }
    Modal.confirm({
      title: '切换剧本会重新载入页面与文案',
      content: '当前未保存的图文修改会丢失，是否继续？',
      okText: '切换剧本', cancelText: '取消', onOk: applyChange,
    })
  }

  if (loading && !context) return <div className="dm-loading"><Spin description="正在读取图文作品…" /></div>
  if (!context) return <div className="dm-photo-pane">
    <Alert type="error" showIcon title="无法读取图文作品" description={error || '请稍后重试'} />
    <Button icon={<RefreshCw size={15} />} onClick={() => void load()}>重新读取</Button>
  </div>

  return <div className="dm-photo-pane">
    <div className="dm-photo-head">
      <div>
        <h2>图文作品</h2>
        <p className="dm-muted">把本集剧本排成图文卡片，按顺序上传抖音「发布图文」，文案与图片顺序都可调整。</p>
      </div>
      <div className="dm-inline">
        <Tag color={context.isPhoto ? 'success' : 'default'}>{context.isPhoto ? '纯图文剧本' : '未识别为图文剧本'}</Tag>
        <Select aria-label="图文采用剧本" style={{ width: 260 }} value={editor.scriptId || undefined}
          placeholder={context.scripts.length ? '选择剧本' : '本集没有剧本'}
          disabled={!context.scripts.length || !!busy}
          options={context.scripts.map(item => ({ value: item.id, label: `${item.name}${item.version ? ` · ${item.version}` : ''}` }))}
          onChange={changeScript} />
        <Button icon={<RefreshCw size={15} />} disabled={!!busy} onClick={() => void load(editor.scriptId)}>刷新</Button>
      </div>
    </div>

    {error && <Alert type="error" showIcon closable title="操作未完成" description={error} onClose={() => setError('')} />}
    {!context.isPhoto && <Alert type="info" showIcon title="本集剧本不是纯图文剧本"
      description="仍可手动添加图片按图文作品发布。若要自动识别，请在剧本中写“作品类型：图文”，或使用“第N页 + 文案：”的分页格式。" />}
    {context.isPhoto && <Alert type="success" showIcon title={`已识别纯图文剧本：${context.pages.length} 页`}
      description={context.scriptTitle ? `剧名“${context.scriptTitle}”已预填标题；每页文案已预填到下方卡片，可修改后再发布。` : '每页文案已预填到下方卡片，可修改后再发布。'} />}
    <Alert type={context.channel.chromeReady ? 'info' : 'warning'} showIcon title="抖音图文发布通道"
      description={`使用管理器专用 Chrome 上传 ${context.limits.images} 张以内的图片（单张 ≤50MB，标题 ${context.limits.title} 字、描述 ${context.limits.description} 字），准备阶段停在发布按钮前，确认后只点击一次并核验作品管理。${context.channel.loginRequired ? ' 该 Chrome 尚未检测到抖音登录，请先扫码登录。' : context.channel.running ? ' 专用 Chrome 已在运行。' : ' 首次准备时会自动打开专用 Chrome。'}`}
      action={!context.channel.chromeReady || context.channel.loginRequired
        ? <Button size="small" loading={busy === 'channel'} onClick={() => void launchChannel()}>打开并登录</Button>
        : undefined} />

    {awaiting && <Alert type="warning" showIcon title="发布页已准备完成，尚未提交"
      description="请在专用 Chrome 里核对图片顺序、标题、描述和话题；只有点击“确认发布”才会点击一次发布按钮，提交后不会重复点击。" />}
    {unresolved && <Alert type="error" showIcon title="上次发布已点击，但结果尚未核验"
      description={preparation.lastError || '请先在创作者中心作品管理核对真实结果；不要重复点击发布，也不要修改本次图文草稿。'} />}
    {publication.status && <Alert type={confirmedPublished ? 'success' : 'warning'} showIcon
      title={`图文发布状态：${publicationLabel(publication)}`}
      description={<span>{publication.verification?.visibleStatus || preparation.lastError || '可在作品管理核对真实结果。'}</span>} />}

    <div className="dm-photo-limits">
      <span>图片 {editor.rows.length}/{context.limits.images}</span>
      <span>单张 ≤ {Math.round(context.limits.imageBytes / 1024 / 1024)} MB</span>
      <span>标题 {editor.title.length}/{context.limits.title}</span>
      <span>描述 {editor.description.length}/{context.limits.description}</span>
      <span>建议 3:4 或 4:3，宽高比不超过 1:2</span>
      <span>也可打开文件夹手动放入图片，再点“刷新图片”</span>
      <span>“一键加入全部图片”会扫描本集所有图片子目录</span>
    </div>

    <div className="dm-photo-toolbar">
      {desktop && <Button icon={<FolderOpen size={15} />} loading={busy === 'folder'} disabled={!!busy}
        onClick={() => void openFolder()}>打开图文文件夹</Button>}
      <Button icon={<RefreshCw size={15} />} loading={busy === 'refresh-images'} disabled={!!busy}
        onClick={() => void refreshImages()}>刷新图片</Button>
      <Button icon={<Upload size={15} />} loading={busy === 'upload'} disabled={!!busy || published} onClick={() => openPicker(null)}>上传图片</Button>
      <Button icon={<Images size={15} />} loading={busy === 'fill-images'} disabled={!!busy || published}
        onClick={() => void fillAllImages()}>一键加入全部图片</Button>
      <Button icon={<Plus size={15} />} disabled={!!busy} onClick={() => update({ rows: [...editor.rows, { path: '', caption: '' }] })}>添加一页</Button>
      <Button disabled={!!busy} onClick={() => {
        if (!dirty) { resetRows(); return }
        Modal.confirm({
          title: '按剧本页重置？',
          content: '会清空当前已选配图，并重新从剧本页文案生成卡片；已保存的草稿图片不会从磁盘删除。',
          okText: '重置', cancelText: '取消', onOk: resetRows,
        })
      }}>按剧本页重置</Button>
      {missingRows > 0 && <span className="dm-photo-warning">还有 {missingRows} 页未配图</span>}
    </div>

    {editor.rows.length === 0
      ? <Empty description="还没有图文页；添加一页或按剧本页重置" />
      : <div className="dm-photo-pages">{editor.rows.map((row, index) => {
        const used = new Set(editor.rows.filter((item, position) => position !== index && item.path).map(item => item.path))
        const page = row.page !== undefined ? context.pages[row.page] : undefined
        const candidate = context.images.find(item => item.path === row.path)
        const src = candidate?.url || (row.path ? apiImage(detail, row.path) : '')
        return <div className="dm-photo-page" key={`${row.path || 'empty'}-${index}`}
          onDragOver={event => { if (!published && !busy) event.preventDefault() }}
          onDrop={event => {
            event.preventDefault()
            if (published || busy) return
            const files = Array.from(event.dataTransfer.files)
            if (files.length) void uploadImages(files, index)
          }}>
          <div className="dm-photo-order"><strong>{index + 1}</strong>
            <Button size="small" aria-label={`第 ${index + 1} 页上移`} icon={<ArrowUp size={13} />} disabled={index === 0 || !!busy} onClick={() => moveRow(index, -1)} />
            <Button size="small" aria-label={`第 ${index + 1} 页下移`} icon={<ArrowDown size={13} />} disabled={index === editor.rows.length - 1 || !!busy} onClick={() => moveRow(index, 1)} />
          </div>
          <div className="dm-photo-thumb">{src
            ? <Image src={src} alt={candidate?.name || `第 ${index + 1} 页`} width={96} height={128} />
            : <div className="dm-photo-empty dm-photo-drop" role="button" tabIndex={0} title="点击上传或把图片拖到这里"
              onClick={() => { if (!busy && !published) openPicker(index) }}
              onKeyDown={event => { if (event.key === 'Enter' && !busy && !published) openPicker(index) }}>
              <Images size={22} /><span>点击上传 / 拖入图片</span></div>}</div>
          <div className="dm-photo-fields">
            <Select aria-label={`第 ${index + 1} 页配图`} showSearch optionFilterProp="label" value={row.path || undefined}
              placeholder="从本集图片中选择配图" disabled={!!busy} options={imageOptions.map(option => ({
                ...option, disabled: used.has(option.value),
              }))} onChange={value => updateRow(index, { path: value })} />
            <Input.TextArea aria-label={`第 ${index + 1} 页文案`} value={row.caption} maxLength={context.limits.caption}
              autoSize={{ minRows: 1, maxRows: 4 }} placeholder="这张图的文案；仅用于草稿和发布前核对，不会烘焙进图片"
              onChange={e => updateRow(index, { caption: e.target.value })} />
            {page && <small className="dm-muted">剧本页：{page.heading || `第 ${page.index} 页`}{page.visual || page.prompt ? ` · ${(page.visual || page.prompt).slice(0, 160)}` : ''}</small>}
          </div>
          <div className="dm-photo-row-actions">
            <Button size="small" aria-label={`上传第 ${index + 1} 页图片`} icon={<Upload size={13} />} disabled={!!busy || published}
              onClick={() => openPicker(index)} />
            <Button danger size="small" aria-label={`删除第 ${index + 1} 页`} icon={<Trash2 size={14} />} disabled={!!busy}
              onClick={() => update({ rows: editor.rows.filter((_, position) => position !== index) })} />
          </div>
        </div>
      })}</div>}

    <div className="dm-photo-copy">
      <div className="dm-cover-form">
        <label>作品标题（最多 {context.limits.title} 字）</label>
        <Input aria-label="图文作品标题" value={editor.title} maxLength={context.limits.title}
          disabled={!!busy || published} onChange={e => update({ title: e.target.value })} />
        <label>作品描述（最多 {context.limits.description} 字）</label>
        <Input.TextArea aria-label="图文作品描述" value={editor.description} maxLength={context.limits.description}
          showCount autoSize={{ minRows: 4, maxRows: 10 }} disabled={!!busy || published}
          onChange={e => update({ description: e.target.value })} />
        <label>话题（空格或逗号分隔，不含 #）</label>
        <Input aria-label="图文话题" value={editor.tags} maxLength={220} disabled={!!busy || published}
          onChange={e => update({ tags: e.target.value })} />
        <label>合集</label>
        <Input aria-label="图文合集" value={editor.collection} maxLength={40} disabled={!!busy || published}
          onChange={e => update({ collection: e.target.value })} placeholder="可留空；与抖音合集名称一致" />
        <label>自主声明</label>
        <Select aria-label="图文自主声明" value={editor.declaration || undefined}
          options={[...new Set([editor.declaration, ...PHOTO_DECLARATIONS].filter(Boolean))]
            .map(value => ({ value, label: value }))}
          disabled={!!busy || published} onChange={value => update({ declaration: value || '' })}
          placeholder="默认内容由AI生成" />
        <label>发布账号（用于记录与核对）</label>
        <AutoComplete aria-label="图文发布账号" style={{ width: '100%' }} value={editor.account}
          options={accountOptions.map(account => ({ value: account }))} disabled={!!busy || published}
          placeholder="选择历史发布账号，或直接输入本剧抖音账号" filterOption
          onChange={value => update({ account: value })} />
        <p className="dm-muted">账号选项来自本剧已有视频发布、定时发布和图文草稿；没有历史账号时可直接输入。自主声明默认“内容由AI生成”。</p>
      </div>
      <p className="dm-muted">图片按上方顺序上传；保存草稿会记录每张图片的校验信息，发布前会再次核对，准备后修改内容必须重新准备。</p>
    </div>

    <div className="dm-photo-actions">
      <Button icon={<Save size={15} />} loading={busy === 'save'} disabled={!!busy || published} onClick={() => void save()}>保存草稿</Button>
      <Button type="primary" icon={<Send size={15} />} loading={busy === 'prepare'} disabled={!canPrepare}
        onClick={() => void prepare()}>准备发布页</Button>
      {awaiting && <Button type="primary" danger icon={<Send size={15} />} loading={busy === 'confirm'}
        disabled={!!busy || activeTask} onClick={() => void confirm()}>确认发布（仅一次）</Button>}
      {(preparation.id || awaiting || preparation.state === 'failed') && !published && <Button icon={<XCircle size={15} />}
        loading={busy === 'abandon'} disabled={!!busy} onClick={() => void abandon()}>放弃本次准备</Button>}
      <label className="dm-inline"><input type="checkbox" checked={autoPublish} disabled={!!busy || published}
        onChange={e => setAutoPublish(e.target.checked)} />准备完成后自动点击发布（不可撤回）</label>
    </div>
    {activeTask && <Alert type="warning" showIcon title="本集有任务运行或等待发布核对" description="请先处理原任务，再准备图文发布，避免同时操作同一个 Chrome。" />}
    {preparation.id && <p className="dm-muted">最近一次准备：{preparationText[preparation.state || ''] || '状态已更新'}{preparation.preparedAt ? ` · ${new Date(preparation.preparedAt).toLocaleString('zh-CN')}` : ''}{preparation.publishClickCount ? ` · 已点击发布 ${preparation.publishClickCount} 次` : ''}</p>}
    <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp" multiple hidden
      onChange={event => {
        const files = Array.from(event.target.files || [])
        event.target.value = ''
        void uploadImages(files, uploadStart.current)
      }} />
  </div>
}

/** Build a media URL from a project-relative path when the image was not indexed. */
function apiImage(detail: Detail, raw: string): string {
  const found = detail.images.find(item => item.path === raw)
  return found?.url || ''
}
