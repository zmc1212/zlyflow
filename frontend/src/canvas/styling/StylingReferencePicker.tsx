import { Alert, Button, Collapse, Empty, Image, Input, Modal, Pagination, Segmented, Select, Spin, Typography } from "antd"
import { Check, Search } from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import {
  catalogEmptyGuidance, catalogGarmentCollection, catalogReferencePrompts, catalogSourceForReference,
  catalogVariantLabel, filterCatalogEntries, loadStylingCatalog, loadStylingGenerationPrompt,
  POSE_REPRESENTATION_LABELS, STYLING_CATALOG_LABELS, stylingCatalog, stylingCatalogVariants,
  type PoseRepresentation, type StylingCatalogEntry, type StylingCatalogSelection, type StylingCatalogSource,
} from "./reference-catalog"
import { STYLING_ROLE_LABELS, type StylingRole } from "./styling-model"

const CATALOG_PAGE_SIZE = 24
const CATALOG_SOURCES = (Object.keys(STYLING_CATALOG_LABELS) as StylingCatalogSource[])
  .map((value) => ({ value, label: STYLING_CATALOG_LABELS[value] }))
const EMPTY_CHOICES: StylingCatalogSelection[] = []

function GenerationPrompt({ variantId }: { variantId: string }) {
  const [prompt, setPrompt] = useState("")
  const [error, setError] = useState("")
  useEffect(() => {
    const controller = new AbortController()
    void loadStylingGenerationPrompt(variantId, controller.signal).then(setPrompt).catch((failure) => {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "出图提示词读取失败")
    })
    return () => controller.abort()
  }, [variantId])
  if (error) return <span role="alert">{error}</span>
  if (!prompt) return <Spin size="small" />
  return <Typography.Paragraph className="styling-catalog-prompt" copyable>{prompt}</Typography.Paragraph>
}

function selectionKey({ entry, variant }: StylingCatalogSelection) {
  return `${entry.id}:${variant.id}`
}

export default function StylingReferencePicker({ roles, multiple, initial, language = "zh", onConfirm, onClose }: {
  roles: readonly StylingRole[]
  multiple: boolean
  initial?: { catalogId?: string; variantId?: string }
  language?: "zh" | "en"
  onConfirm: (choices: StylingCatalogSelection[]) => Promise<void>
  onClose: () => void
}) {
  const initialSource = catalogSourceForReference(initial?.catalogId)
  const [source, setSource] = useState<StylingCatalogSource>(initialSource)
  const sourceLabel = STYLING_CATALOG_LABELS[source]
  const rolesKey = roles.join("|")
  const [entries, setEntries] = useState<readonly StylingCatalogEntry[]>(source === "builtin" ? stylingCatalog : [])
  const [availability, setAvailability] = useState({ available: true, root: "" })
  const [loading, setLoading] = useState(source !== "builtin")
  const [role, setRole] = useState(roles[0])
  const [representation, setRepresentation] = useState<PoseRepresentation>("line")
  const [query, setQuery] = useState("")
  const [collection, setCollection] = useState("")
  const [category, setCategory] = useState("")
  const [activeId, setActiveId] = useState<string | null>(null)
  const [variantId, setVariantId] = useState("")
  const [sourceChoices, setSourceChoices] = useState<Partial<Record<StylingCatalogSource, StylingCatalogSelection[]>>>({})
  const choices = sourceChoices[source] ?? EMPTY_CHOICES
  const [page, setPage] = useState(1)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const listRef = useRef<HTMLDivElement>(null)
  const initialApplied = useRef(false)

  useEffect(() => {
    let cancelled = false
    setLoading(source !== "builtin")
    setError("")
    const applyEntries = (items: readonly StylingCatalogEntry[]) => {
      setEntries(items)
      if (source === initialSource && !initialApplied.current && initial?.catalogId) {
        initialApplied.current = true
        const first = items.find((entry) => entry.id === initial.catalogId && roles.includes(entry.role))
        if (!first) return
        const view = first.variants.find((variant) => variant.id === initial.variantId) ?? first.variants[0]
        const nextRepresentation = view?.representation ?? "line"
        const index = filterCatalogEntries(items, first.role, nextRepresentation).findIndex((entry) => entry.id === first.id)
        setRole(first.role)
        setRepresentation(nextRepresentation)
        setActiveId(first.id)
        setVariantId(view?.id ?? "")
        setPage(Math.floor(Math.max(index, 0) / CATALOG_PAGE_SIZE) + 1)
      }
    }
    if (source === "builtin") {
      applyEntries(stylingCatalog)
      return
    }
    void loadStylingCatalog(source).then(({ entries: items, available, root }) => {
      if (cancelled) return
      setAvailability({ available, root })
      applyEntries(items)
    }).catch((failure) => {
      if (!cancelled) setError(failure instanceof Error ? failure.message : sourceLabel + "读取失败")
    }).finally(() => {
      if (!cancelled) setLoading(false)
    })
    return () => { cancelled = true }
  }, [source, sourceLabel, initialSource, initial?.catalogId, initial?.variantId, rolesKey])

  const collections = useMemo(() => role === "garment"
    ? [...new Set(entries.filter((entry) => entry.role === role).map(catalogGarmentCollection).filter(Boolean))]
    : [], [entries, role])
  const activeCollection = collections.includes(collection) ? collection : ""
  const roleEntries = useMemo(() => filterCatalogEntries(entries, role, representation, "", "", activeCollection),
    [entries, role, representation, activeCollection])
  const categories = useMemo(() => {
    const counts = new Map<string, number>()
    for (const entry of roleEntries) {
      if (entry.category) counts.set(entry.category, (counts.get(entry.category) ?? 0) + 1)
    }
    return [...counts].map(([value, count]) => ({ value, count }))
  }, [roleEntries])
  const activeCategory = categories.some(({ value }) => value === category) ? category : ""
  const filtered = useMemo(() => filterCatalogEntries(roleEntries, role, representation, activeCategory, query),
    [roleEntries, role, representation, activeCategory, query])
  const viewCount = useMemo(() => role === "pose"
    ? filtered.reduce((count, entry) => count + stylingCatalogVariants(entry, representation).length, 0)
    : 0, [filtered, representation, role])
  const paged = filtered.slice((page - 1) * CATALOG_PAGE_SIZE, page * CATALOG_PAGE_SIZE)
  const active = paged.find((entry) => entry.id === activeId) ?? paged[0]
  const variants = active ? stylingCatalogVariants(active, representation) : []
  const variant = variants.find((item) => item.id === variantId) ?? variants[0]
  const current = active && variant ? { entry: active, variant } : null
  const currentPrompt = current ? catalogReferencePrompts(current.entry, current.variant)[language === "en" ? "promptEn" : "promptZh"] : ""
  const chosenEntries = useMemo(() => new Set(choices.map((choice) => choice.entry.id)), [choices])
  const chosenVariants = useMemo(() => new Set(choices.map(selectionKey)), [choices])
  const selected = current ? chosenVariants.has(selectionKey(current)) : false

  useEffect(() => { if (listRef.current) listRef.current.scrollTop = 0 }, [source, page, role, query, category, collection, representation])

  const setChoices = (update: (previous: StylingCatalogSelection[]) => StylingCatalogSelection[]) =>
    setSourceChoices((previous) => ({ ...previous, [source]: update(previous[source] ?? EMPTY_CHOICES) }))

  const changeSource = (next: StylingCatalogSource) => {
    setSource(next)
    setEntries(next === "builtin" ? stylingCatalog : [])
    setLoading(next !== "builtin")
    setError("")
    setActiveId(null)
    setVariantId("")
    setPage(1)
  }

  const selectEntry = (entry: StylingCatalogEntry) => {
    setActiveId(entry.id)
    setVariantId(stylingCatalogVariants(entry, representation)[0]?.id ?? "")
  }

  const toggleEntry = (entry: StylingCatalogEntry) => {
    const defaultVariant = stylingCatalogVariants(entry, representation)[0]
    if (!defaultVariant) return
    setActiveId(entry.id)
    setVariantId(defaultVariant.id)
    setChoices((previous) => {
      const rest = previous.filter((choice) => choice.entry.id !== entry.id)
      if (previous.some((choice) => choice.entry.id === entry.id)) return rest
      return [...rest, { entry, variant: defaultVariant }]
    })
  }

  const changeRepresentation = (next: PoseRepresentation) => {
    const available = filterCatalogEntries(entries, role, next)
    const nextCategory = available.some((entry) => entry.category === category) ? category : ""
    const nextEntries = filterCatalogEntries(entries, role, next, nextCategory, query)
    const index = nextEntries.findIndex((entry) => entry.id === active?.id)
    const sameAngle = active && stylingCatalogVariants(active, next).find((item) => item.angle === variant?.angle)
    setRepresentation(next)
    setCategory(nextCategory)
    setActiveId(index >= 0 ? nextEntries[index].id : null)
    setVariantId(sameAngle?.id ?? "")
    setPage(Math.floor(Math.max(index, 0) / CATALOG_PAGE_SIZE) + 1)
  }

  const confirm = async () => {
    const items = multiple && choices.length ? choices : current ? [current] : []
    if (!items.length || busy) return
    setBusy(true)
    setError("")
    try {
      await onConfirm(items)
      onClose()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "素材导入失败，请重试")
    } finally {
      setBusy(false)
    }
  }

  const statusText = loading ? `正在读取${sourceLabel}…` : role === "pose"
    ? `${filtered.length} 个姿势 · ${viewCount} 张${POSE_REPRESENTATION_LABELS[representation]}`
    : `${filtered.length} 项素材`

  return <Modal
    open
    title={null}
    centered
    width={1080}
    className="styling-catalog-modal"
    mask={{ closable: false }}
    keyboard={!busy}
    closable={!busy}
    onCancel={onClose}
    footer={null}
  >
    {error && <Alert type="error" showIcon title={error} style={{ marginBottom: 10 }} />}
    {source !== "builtin" && !loading && !error && entries.length === 0 && (
      <Alert type="warning" showIcon title={catalogEmptyGuidance(source, availability)} style={{ marginBottom: 10 }} />
    )}
    <header className="styling-catalog-header">
      <strong>{roles.length === 1 ? `选择${STYLING_ROLE_LABELS[role]}参考` : "参考图库"}</strong>
      <Segmented<StylingCatalogSource> aria-label="图库来源" size="small" value={source}
        options={CATALOG_SOURCES} disabled={busy} onChange={changeSource} />
      <Input autoFocus allowClear placeholder="搜索名称、分类或描述" prefix={<Search size={15} />} value={query}
        aria-label="搜索参考图库" onChange={(event) => { setQuery(event.target.value); setPage(1) }} />
      <Button type="primary" loading={busy} disabled={loading || (!current && !choices.length)} onClick={() => void confirm()}>
        {choices.length ? `完成 · 添加 ${choices.length} 张` : "完成"}
      </Button>
    </header>
    <div className="styling-catalog-tabs">
      {roles.length > 1 && <Segmented
        aria-label="素材类型"
        value={role}
        options={roles.map((item) => ({ value: item, label: STYLING_ROLE_LABELS[item] }))}
        onChange={(value) => { setRole(value); setCollection(""); setCategory(""); setActiveId(null); setVariantId(""); setPage(1) }}
      />}
      {collections.length > 1 && <Segmented<string> aria-label="服装系列" value={activeCollection}
        options={[{ value: "", label: "全部服装" }, ...collections.map((value) => ({ value, label: value }))]}
        onChange={(value) => { setCollection(value); setCategory(""); setActiveId(null); setVariantId(""); setPage(1) }} />}
      {role === "pose" && <Segmented<PoseRepresentation>
        aria-label="姿势图种"
        value={representation}
        options={[{ value: "line", label: "线稿" }, { value: "depth", label: "深度图" }]}
        onChange={changeRepresentation}
      />}
      <span className="styling-catalog-count" role="status">{statusText}</span>
    </div>
    {categories.length > 1 && <div className="styling-catalog-chips" aria-label="素材分类">
      <Button size="small" className={`styling-catalog-chip${activeCategory === "" ? " is-active" : ""}`}
        aria-pressed={activeCategory === ""} onClick={() => { setCategory(""); setPage(1) }}>
        全部<span className="styling-catalog-chip-count">{roleEntries.length}</span>
      </Button>
      {categories.map(({ value, count }) => <Button size="small" key={value}
        className={`styling-catalog-chip${activeCategory === value ? " is-active" : ""}`}
        aria-pressed={activeCategory === value}
        onClick={() => { setCategory(activeCategory === value ? "" : value); setPage(1) }}>
        {value}<span className="styling-catalog-chip-count">{count}</span>
      </Button>)}
    </div>}
    {loading ? <div className="styling-catalog-loading"><Spin /><span>{statusText}</span></div>
      : current ? <div className="styling-catalog-content">
      <div className="styling-catalog-results">
        <div className="styling-catalog-list" ref={listRef}>
          <div className="styling-catalog-grid">
          {paged.map((entry) => {
            const isActive = active.id === entry.id
            const isChosen = chosenEntries.has(entry.id)
            return <Button
              key={entry.id}
              type="text"
              className={`styling-catalog-card${isActive ? " is-active" : ""}`}
              aria-pressed={multiple ? isChosen : isActive}
              onClick={() => (multiple ? toggleEntry(entry) : selectEntry(entry))}
            >
              <span className="styling-catalog-thumb">
                <img src={stylingCatalogVariants(entry, representation)[0]?.thumbnail} alt="" loading="lazy" referrerPolicy="no-referrer" />
                {isChosen && <span className="styling-catalog-check"><Check size={12} /></span>}
              </span>
              <span className="styling-catalog-name" title={entry.title}>{entry.title}</span>
            </Button>
          })}
          </div>
        </div>
        {filtered.length > CATALOG_PAGE_SIZE && <Pagination size="small" className="styling-catalog-pagination"
          aria-label="参考图库分页" current={page} pageSize={CATALOG_PAGE_SIZE} total={filtered.length} showSizeChanger={false}
          onChange={(next) => { setPage(next); setActiveId(null); setVariantId("") }} />}
      </div>
      <div className="styling-catalog-detail">
        <Image className="styling-catalog-preview" width="100%" src={current.variant.thumbnail}
          alt={`查看${current.entry.title}原图`}
          preview={{ src: current.variant.image }} referrerPolicy="no-referrer" />
        <strong>{current.entry.title}</strong>
        {current.entry.category && <span className="styling-catalog-detail-tag">{current.entry.category}</span>}
        {variants.length > 1 && <Select
          aria-label="参考机位"
          size="small"
          value={current.variant.id}
          options={variants.map((item) => ({ label: item.angle || catalogVariantLabel(item), value: item.id }))}
          onChange={setVariantId}
        />}
        {currentPrompt && <p className="styling-catalog-prompt">{currentPrompt}</p>}
        {current.entry.sourceUrl && <a href={current.entry.sourceUrl} target="_blank" rel="noreferrer">{current.entry.source}</a>}
        {source === "zly" && <Collapse ghost size="small" items={[{
          key: "generation-prompt", label: "出图提示词",
          children: <GenerationPrompt key={current.variant.id} variantId={current.variant.id} />,
        }]} />}
        {multiple && <Button size="small" block disabled={Boolean(selected) || busy}
          icon={selected ? <Check size={14} /> : undefined}
          onClick={() => setChoices((previous) => [...previous, current])}
        >{selected ? "已选此视图" : "加入待选"}</Button>}
      </div>
    </div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
      description={roleEntries.length ? "没有匹配的素材" : `暂无公开${STYLING_ROLE_LABELS[role]}图，可从画布或本地添加`} />}
  </Modal>
}
