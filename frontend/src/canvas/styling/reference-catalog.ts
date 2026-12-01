import { fetchCanvasReferenceFile } from "../canvas-generation"
import { uploadCanvasMedia } from "../canvas-api"
import catalog from "./reference-catalog-data.json"
import { newStylingReferenceId, STYLING_ROLES, type StylingReference, type StylingRole } from "./styling-model"

export type PoseRepresentation = NonNullable<StylingReference["representation"]>

export const STYLING_CATALOG_LABELS = { zly: "ZLY 图库", posewear: "PoseWear 图库", builtin: "内置 CC0" } as const
export type StylingCatalogSource = keyof typeof STYLING_CATALOG_LABELS
type RemoteCatalogSource = Exclude<StylingCatalogSource, "builtin">

export function catalogSourceForReference(catalogId?: string): StylingCatalogSource {
  if (!catalogId || catalogId.startsWith("ZLY-")) return "zly"
  return catalogId.startsWith("posewear-") ? "posewear" : "builtin"
}

export type StylingCatalogVariant = {
  id: string
  image: string
  thumbnail: string
  angle?: string
  angleEn?: string
  poseGroup?: string
  representation?: PoseRepresentation
  promptZh?: string
  promptEn?: string
}

export type StylingCatalogEntry = {
  id: string
  role: StylingRole
  title: string
  category?: string
  searchText?: string
  source: string
  sourceUrl: string
  collection?: string
  promptZh?: string
  promptEn?: string
  variants: StylingCatalogVariant[]
}

export type StylingCatalogSelection = {
  entry: StylingCatalogEntry
  variant: StylingCatalogVariant
}

const SHISEI_SITE = "https://shisei.indaloop.app"
const SHISEI_IMAGES = "https://shisei-media.indaloop.app/images"
const VIEW_LABELS: Record<string, string> = {
  front: "正面", diag: "斜侧", side: "侧面", back: "背面", above: "俯拍", below: "仰拍", eye: "平视",
}
const LIBRARY_ROLES = {
  costume: "garment", scene: "scene", light: "lighting", prop: "prop", furniture: "furniture",
} as const
type LibraryKey = keyof typeof LIBRARY_ROLES
type CatalogSnapshot = {
  local: StylingCatalogEntry[]
  poses: {
    id: string
    title: string
    category: string
    description: string
    views: [string, string][]
    depth: [string, string][]
  }[]
  libraries: {
    key: LibraryKey
    dir: string
    views: string[]
    items: { id: string; title: string; category: string; search: string; views: (string | null)[]; primary?: number }[]
  }[]
}

export const POSE_REPRESENTATION_LABELS: Record<PoseRepresentation, string> = {
  line: "线稿",
  depth: "深度图",
}

function shiseiVariant(directory: string, view: string, filename: string, id = view): StylingCatalogVariant {
  return {
    id,
    image: `${SHISEI_IMAGES}/${directory}/w900/${filename}`,
    thumbnail: `${SHISEI_IMAGES}/${directory}/w300/${filename}`,
    angle: VIEW_LABELS[view],
  }
}

function poseEntry(pose: CatalogSnapshot["poses"][number]): StylingCatalogEntry {
  const id = `shisei-pose-${pose.id}`
  const depthByView = new Map(pose.depth)
  const variants: StylingCatalogVariant[] = []
  for (const [view, filename] of pose.views) {
    const poseGroup = `${id}:${view}`
    variants.push({ ...shiseiVariant("line", view, filename, `${view}-line`), poseGroup, representation: "line" })
    const depthFile = depthByView.get(view)
    if (depthFile) variants.push({ ...shiseiVariant("depth", view, depthFile, `${view}-depth`), poseGroup, representation: "depth" })
  }
  return {
    id, role: "pose", title: pose.title, category: pose.category, searchText: pose.description,
    source: "Shisei · CC0", sourceUrl: `${SHISEI_SITE}/`, variants,
  }
}

const snapshot = catalog as CatalogSnapshot
export const stylingCatalog: readonly StylingCatalogEntry[] = [
  ...snapshot.local,
  ...snapshot.poses.map(poseEntry),
  ...snapshot.libraries.flatMap((library) => library.items.map((item): StylingCatalogEntry => {
    const variants = item.views.flatMap((file, index) => file ? [shiseiVariant(library.dir, library.views[index], file)] : [])
    const primaryView = item.primary !== undefined ? library.views[item.primary] : undefined
    const primaryIndex = variants.findIndex((variant) => variant.id === primaryView)
    if (primaryIndex > 0) variants.unshift(variants.splice(primaryIndex, 1)[0])
    return {
      id: `shisei-${library.key}-${item.id}`, role: LIBRARY_ROLES[library.key],
      title: item.title, category: item.category, searchText: item.search,
      source: "Shisei · CC0", sourceUrl: `${SHISEI_SITE}/${library.key}/`, variants,
    }
  })),
]

export function stylingCatalogVariants(entry: StylingCatalogEntry, representation: PoseRepresentation): StylingCatalogVariant[] {
  return entry.role === "pose" ? entry.variants.filter((variant) => variant.representation === representation) : entry.variants
}

const GARMENT_COLLECTION_LABELS: Record<string, string> = {
  "posewear-costume": "写实服装", "posewear-anime": "动画服装", "posewear-dynasties": "历代服饰",
}

export function catalogGarmentCollection(entry: StylingCatalogEntry) {
  const collection = entry.collection || ""
  return GARMENT_COLLECTION_LABELS[collection] ?? collection
}

export function filterCatalogEntries(
  entries: readonly StylingCatalogEntry[], role: StylingRole, representation: PoseRepresentation,
  category = "", search = "", garmentCollection = "",
): StylingCatalogEntry[] {
  const terms = search.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
  return entries.filter((entry) => {
    if (entry.role !== role || (category && entry.category !== category)) return false
    if (role === "garment" && garmentCollection && catalogGarmentCollection(entry) !== garmentCollection) return false
    if (role === "pose" && !entry.variants.some((variant) => variant.representation === representation)) return false
    const description = [entry.id, entry.title, entry.category, entry.searchText].filter(Boolean).join(" ").toLocaleLowerCase()
    return terms.every((term) => description.includes(term))
  })
}

export function filterStylingCatalog(role: StylingRole, representation: PoseRepresentation, category = "", search = ""): StylingCatalogEntry[] {
  return filterCatalogEntries(stylingCatalog, role, representation, category, search)
}

export function catalogVariantLabel(variant: StylingCatalogVariant) {
  return [variant.angle, variant.representation ? POSE_REPRESENTATION_LABELS[variant.representation] : ""]
    .filter(Boolean).join(" · ") || "默认"
}

const GENERIC_ANGLES = new Set(["", "正面", "默认", "front view"])

function promptText(value: string | undefined, en: boolean) {
  return (value || "").trim().replace(en ? /[.,]+$/ : /[。.,，]+$/, "")
}

function mergePrompt(base: string | undefined, extras: string[], en: boolean) {
  return [promptText(base, en), ...extras.map((value) => value.trim())]
    .filter(Boolean).join(en ? ", " : "，")
}

export function catalogReferencePrompts(entry: StylingCatalogEntry, variant: StylingCatalogVariant) {
  const angleZh = variant.angle && !GENERIC_ANGLES.has(variant.angle) ? variant.angle : ""
  const angleEn = variant.angleEn && !GENERIC_ANGLES.has(variant.angleEn) ? variant.angleEn : angleZh
  const representationZh = variant.representation === "depth" ? "深度图" : variant.representation === "line" ? "姿势线稿" : ""
  const representationEn = variant.representation === "depth" ? "depth map" : variant.representation === "line" ? "pose sketch" : ""
  return {
    promptZh: mergePrompt(variant.promptZh || entry.promptZh || entry.title, [angleZh, representationZh], false),
    promptEn: mergePrompt(variant.promptEn || entry.promptEn || entry.title, [angleEn, representationEn], true),
  }
}

export async function importStylingCatalogReference(
  csrfToken: string,
  { entry, variant }: StylingCatalogSelection,
): Promise<StylingReference> {
  const file = await fetchCanvasReferenceFile(variant.image, 1)
  const uploaded = await uploadCanvasMedia(csrfToken, file)
  return {
    id: newStylingReferenceId(),
    role: entry.role,
    label: entry.title,
    url: uploaded.url,
    catalogId: entry.id,
    variantId: variant.id,
    angle: variant.angle,
    poseGroup: variant.poseGroup,
    representation: variant.representation,
    collection: entry.collection,
    ...catalogReferencePrompts(entry, variant),
  }
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function text(value: unknown) {
  return typeof value === "string" && value.trim() ? value : undefined
}

export function readStylingCatalog(value: unknown): StylingCatalogEntry[] {
  const raw = record(value)
  const items = Array.isArray(value) ? value : Array.isArray(raw.entries) ? raw.entries : []
  return items.flatMap((value): StylingCatalogEntry[] => {
    const item = record(value)
    if (typeof item.id !== "string" || typeof item.title !== "string" || !STYLING_ROLES.includes(item.role as StylingRole)) return []
    const variants = (Array.isArray(item.variants) ? item.variants : []).flatMap((value): StylingCatalogVariant[] => {
      const variant = record(value)
      const image = text(variant.image)
      if (typeof variant.id !== "string" || !image) return []
      return [{
        id: variant.id,
        image,
        thumbnail: text(variant.thumbnail) || image,
        angle: text(variant.angle),
        angleEn: text(variant.angleEn),
        poseGroup: text(variant.poseGroup),
        representation: variant.representation === "line" || variant.representation === "depth" ? variant.representation : undefined,
        promptZh: text(variant.promptZh),
        promptEn: text(variant.promptEn),
      }]
    })
    if (!variants.length) return []
    return [{
      id: item.id,
      role: item.role as StylingRole,
      title: item.title,
      category: text(item.category),
      searchText: text(item.searchText),
      source: text(item.source) || "PoseWear",
      sourceUrl: text(item.sourceUrl) || "",
      collection: text(item.collection),
      promptZh: text(item.promptZh),
      promptEn: text(item.promptEn),
      variants,
    }]
  })
}

export type StylingCatalogLoad = {
  entries: StylingCatalogEntry[]
  available: boolean
  root: string
}

const catalogRequests = new Map<RemoteCatalogSource, Promise<StylingCatalogLoad>>()

export function loadStylingCatalog(source: RemoteCatalogSource): Promise<StylingCatalogLoad> {
  const cached = catalogRequests.get(source)
  if (cached) return cached
  const label = STYLING_CATALOG_LABELS[source]
  const request = fetch(`/api/styling/catalog?source=${source}`, { credentials: "include" })
    .then(async (response) => {
      if (response.status === 401) throw new Error(`登录已过期，请重新登录后打开${label}`)
      if (!response.ok) throw new Error(`${label}读取失败（HTTP ${response.status}）`)
      const data = record(await response.json())
      return {
        entries: readStylingCatalog(data),
        available: data.available === true,
        root: typeof data.root === "string" ? data.root : "",
      }
    })
    .catch((failure) => {
      catalogRequests.delete(source)
      throw failure
    })
  catalogRequests.set(source, request)
  return request
}

export function resetStylingCatalogCache() {
  catalogRequests.clear()
}

export async function loadStylingGenerationPrompt(variantId: string, signal: AbortSignal): Promise<string> {
  const response = await fetch(`/api/styling/prompts/zly/${encodeURIComponent(variantId)}`, { credentials: "include", signal })
  if (!response.ok) throw new Error(`出图提示词读取失败（HTTP ${response.status}）`)
  const prompt = text(record(await response.json()).prompt)
  if (!prompt) throw new Error("该图片暂无出图提示词")
  return prompt
}

export function catalogEmptyGuidance(source: RemoteCatalogSource, { available, root }: Omit<StylingCatalogLoad, "entries">): string {
  const label = STYLING_CATALOG_LABELS[source]
  const files = source === "zly" ? "catalog.json 和 generation-plan.jsonl" : "各图库的 catalog.csv"
  if (available) return `${label}暂无可用素材，请检查${files}和图片文件。`
  const where = root ? `当前查找目录为 ${root}。` : ""
  return `未找到${label}的素材清单。${where}请确认${files}已就位。图库根目录可用 ZLY_AI_VIDEO_STUDIO_STYLING_ASSETS_DIR 配置。`
}
