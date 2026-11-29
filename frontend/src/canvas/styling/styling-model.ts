export const STYLING_ROLE_LABELS = {
  person: "人物",
  garment: "服装",
  pose: "姿势",
  expression: "表情",
  hair: "发型",
  scene: "场景",
  lighting: "光影",
  prop: "道具",
  furniture: "家具",
} as const

export type StylingRole = keyof typeof STYLING_ROLE_LABELS
export const STYLING_ROLES = Object.keys(STYLING_ROLE_LABELS) as StylingRole[]
export const STYLING_EXTRA_ROLES = STYLING_ROLES.slice(3)

export const STYLING_STYLES = {
  photo: { label: "自然摄影", zh: "自然摄影质感，保留真实材质和肤质。", en: "Natural photography with faithful material and skin textures." },
  studio: { label: "影棚写真", zh: "影棚写真，干净的轮廓和柔和可控的布光。", en: "Studio portrait photography with clean silhouettes and soft, controlled lighting." },
  film: { label: "电影胶片", zh: "电影胶片质感，保留光影层次和自然的色彩过渡。", en: "Cinematic film photography with layered shadows and natural color transitions." },
  illustration: { label: "动漫插画", zh: "动漫插画，清晰线条和统一的色彩设计。", en: "Anime illustration with clear linework and a cohesive color palette." },
} as const

export type StylingStyle = keyof typeof STYLING_STYLES
export type StylingLanguage = "zh" | "en"
export type StylingMode = "generate" | "try-on"
export type StylingPoseOutput = "separate" | "combined"
export type StylingOptionValue = string | number | boolean

export type StylingReference = {
  id: string
  role: StylingRole
  label: string
  url: string
  previewUrl?: string
  poseGroup?: string
  angle?: string
  representation?: "line" | "depth"
  catalogId?: string
  variantId?: string
  collection?: string
  promptZh?: string
  promptEn?: string
}

export type StylingJob = {
  id: string
  label: string
}

export type StylingDraft = {
  mode: StylingMode
  language: StylingLanguage
  style: StylingStyle | ""
  poseOutput: StylingPoseOutput
  notes: string
  references: StylingReference[]
  workflowId?: string
  options: Record<string, StylingOptionValue>
  jobs: StylingJob[]
}

export const EMPTY_STYLING_DRAFT: StylingDraft = {
  mode: "generate",
  language: "zh",
  style: "",
  poseOutput: "separate",
  notes: "",
  references: [],
  options: {},
  jobs: [],
}

export function newStylingReferenceId() {
  const random = crypto.getRandomValues(new Uint32Array(2))
  return `styling-ref-${random[0].toString(36)}-${random[1].toString(36)}`
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function mediaUrl(value: unknown): value is string {
  return typeof value === "string" && /^(?:https?:\/\/|\/(?!\/)|data:image\/)/i.test(value)
}

export function readStylingDraft(value: unknown): StylingDraft {
  const raw = record(value)
  const references = (Array.isArray(raw.references) ? raw.references : []).flatMap((value): StylingReference[] => {
    const item = record(value)
    if (typeof item.id !== "string" || typeof item.label !== "string" || !mediaUrl(item.url)
      || !STYLING_ROLES.includes(item.role as StylingRole)) return []
    return [{
      id: item.id,
      role: item.role as StylingRole,
      label: item.label,
      url: item.url,
      previewUrl: mediaUrl(item.previewUrl) ? item.previewUrl : undefined,
      poseGroup: typeof item.poseGroup === "string" ? item.poseGroup : undefined,
      angle: typeof item.angle === "string" ? item.angle : undefined,
      representation: item.representation === "line" || item.representation === "depth" ? item.representation : undefined,
      catalogId: typeof item.catalogId === "string" ? item.catalogId : undefined,
      variantId: typeof item.variantId === "string" ? item.variantId : undefined,
      collection: typeof item.collection === "string" ? item.collection : undefined,
      promptZh: typeof item.promptZh === "string" ? item.promptZh.slice(0, 4000) : undefined,
      promptEn: typeof item.promptEn === "string" ? item.promptEn.slice(0, 4000) : undefined,
    }]
  })
  const jobs = (Array.isArray(raw.jobs) ? raw.jobs : []).flatMap((value): StylingJob[] => {
    const job = record(value)
    return typeof job.id === "string" && /^[\w-]+$/.test(job.id) && typeof job.label === "string"
      ? [{ id: job.id, label: job.label }] : []
  })
  const options = Object.fromEntries(Object.entries(record(raw.options)).filter((entry): entry is [string, StylingOptionValue] => (
    typeof entry[1] === "string" || typeof entry[1] === "boolean" || (typeof entry[1] === "number" && Number.isFinite(entry[1]))
  )))
  return {
    mode: raw.mode === "try-on" ? "try-on" : "generate",
    language: raw.language === "en" ? "en" : "zh",
    style: typeof raw.style === "string" && Object.prototype.hasOwnProperty.call(STYLING_STYLES, raw.style) ? raw.style as StylingStyle : "",
    poseOutput: raw.poseOutput === "combined" ? "combined" : "separate",
    notes: typeof raw.notes === "string" ? raw.notes : "",
    references,
    workflowId: typeof raw.workflowId === "string" ? raw.workflowId : undefined,
    options,
    jobs,
  }
}

export function stylingReferencesInOrder(references: readonly StylingReference[]): StylingReference[] {
  return STYLING_ROLES.flatMap((role) => references.filter((reference) => reference.role === role))
}

export function stylingPoseGroups(references: readonly StylingReference[]): StylingReference[][] {
  const groups = new Map<string, StylingReference[]>()
  for (const reference of references) {
    if (reference.role !== "pose") continue
    const key = reference.poseGroup || reference.id
    const group = groups.get(key)
    if (group) group.push(reference)
    else groups.set(key, [reference])
  }
  return [...groups.values()]
}

export function addStylingReferences(
  current: readonly StylingReference[], incoming: readonly StylingReference[], replaceId?: string,
): StylingReference[] {
  const sameVariant = (a: StylingReference, b: StylingReference) => (
    a.role === b.role && (a.catalogId && b.catalogId
      ? a.catalogId === b.catalogId && a.variantId === b.variantId
      : a.url === b.url)
  )
  const next = [...current]
  const index = replaceId ? next.findIndex((item) => item.id === replaceId) : -1
  if (index >= 0 && incoming[0]) {
    const replacement = incoming[0]
    if (next.some((item, i) => i !== index && sameVariant(item, replacement))) return next
    next[index] = { ...replacement, id: next[index].id }
    return next
  }
  for (const reference of incoming) {
    if (!next.some((item) => sameVariant(item, reference))) next.push(reference)
  }
  return next
}

const ROLE_GUIDANCE: Record<StylingRole, Record<StylingLanguage, string>> = {
  person: { zh: "人物身份参考，保留面部与人物特征", en: "Identity reference. Preserve the person's facial features and identity" },
  garment: { zh: "服装参考，采用这套服装的款式、材质和颜色", en: "Outfit reference. Match the garment design, materials and colors" },
  pose: { zh: "姿势与机位参考，只参考肢体动作、相对位置和拍摄角度", en: "Pose and camera reference. Follow the body gesture, relative positions and camera angle" },
  expression: { zh: "表情参考，参考情绪和面部肌肉变化", en: "Expression reference. Match the emotion and facial movement" },
  hair: { zh: "发型参考，参考发型轮廓、长度和发色", en: "Hairstyle reference. Match the hairstyle, length and hair color" },
  scene: { zh: "场景参考，参考环境与空间关系", en: "Scene reference. Match the environment and spatial layout" },
  lighting: { zh: "光影参考，参考光向、明暗与色温", en: "Lighting reference. Match light direction, contrast and color temperature" },
  prop: { zh: "道具参考，采用图中的道具特征", en: "Prop reference. Match the characteristics of the prop" },
  furniture: { zh: "家具参考，采用图中的家具造型", en: "Furniture reference. Match the shape and style of the furniture" },
}

function referenceDescription(reference: StylingReference, language: StylingLanguage): string {
  const description = (language === "en" ? reference.promptEn : reference.promptZh)?.trim()
  const representation = reference.role === "pose"
    ? reference.representation === "depth" ? (language === "en" ? "depth map" : "深度图")
      : reference.representation === "line" ? (language === "en" ? "pose sketch" : "姿势线稿") : ""
    : ""
  const detail = [description, representation && !description?.includes(representation) ? representation : ""]
    .filter(Boolean).join(language === "en" ? ", " : "，")
  return detail
}

function stylingPrompt(draft: StylingDraft, references: StylingReference[], combined: boolean): string {
  const { language, style, notes } = draft
  const en = language === "en"
  const lines: string[] = []
  if (draft.mode === "try-on") {
    lines.push(en ? "Create a virtual try-on image of the referenced person wearing the referenced outfit."
      : "为参考人物试穿指定服装，保留人物身份，呈现贴合自然的穿着效果。")
  } else if (references.length) {
    lines.push(en ? "Create an image using each reference for its stated purpose." : "按下列参考图的用途创作画面。")
  }
  if (combined) {
    lines.push(en ? "Arrange the different poses in separate panels within one image. Keep the depicted person and clothing consistent across panels."
      : "将不同姿势分格排在同一张图中，保持各格中的人物身份和服装一致。")
  }
  references.forEach((reference, index) => {
    const detail = referenceDescription(reference, language)
    const suffix = detail ? (en ? `. Description: ${detail}` : `。参考描述：${detail}`) : (en ? "." : "。")
    lines.push(`<Picture ${index + 1}> ${ROLE_GUIDANCE[reference.role][language]}${suffix}`)
  })
  if (style && lines.length) lines.push(STYLING_STYLES[style][language])
  if (notes.trim()) {
    if (!lines.length && style) lines.push(STYLING_STYLES[style][language])
    lines.push(notes.trim())
  }
  return lines.join("\n")
}

export type StylingTask = {
  label: string
  references: StylingReference[]
  prompt: string
}

export function planStylingTasks(draft: StylingDraft): StylingTask[] {
  const groups = stylingPoseGroups(draft.references)
  const persons = draft.references.filter((reference) => reference.role === "person")
  const garments = draft.references.filter((reference) => reference.role === "garment")
  const shared = draft.references.filter((reference) => (
    reference.role !== "person" && reference.role !== "garment" && reference.role !== "pose"
  ))
  // 人物 × 服装按组合拆任务：每组图只用一位人物与一套服装，避免多张身份/服装
  // 参考混进同一张图的提示词让模型自行猜测。单个组合时行为与从前一致。
  const splitPoses = draft.poseOutput === "separate" && groups.length > 1
  const comboLabelled = persons.length > 1 || garments.length > 1
  const build = (person: StylingReference | null, garment: StylingReference | null, group: StylingReference[] | null): StylingTask => {
    const poseRefs = group ?? groups.flat()
    const references = stylingReferencesInOrder([
      ...(person ? [person] : []),
      ...(garment ? [garment] : []),
      ...shared,
      ...poseRefs,
    ])
    const combined = !group && groups.length > 1
    const label = [
      comboLabelled ? [person?.label, garment?.label].filter(Boolean).join(" × ") : "",
      group ? [group[0].label, group[0].angle].filter(Boolean).join(" · ") : combined ? "组合姿势" : "",
    ].filter(Boolean).join(" · ") || (draft.mode === "try-on" ? "试穿" : "生图")
    return { label, references, prompt: stylingPrompt(draft, references, combined) }
  }
  const tasks: StylingTask[] = []
  const personList: (StylingReference | null)[] = persons.length ? persons : [null]
  const garmentList: (StylingReference | null)[] = garments.length ? garments : [null]
  for (const person of personList) {
    for (const garment of garmentList) {
      if (splitPoses) for (const group of groups) tasks.push(build(person, garment, group))
      else tasks.push(build(person, garment, null))
    }
  }
  return tasks
}

export function stylingInputIssue(draft: StylingDraft): string | null {
  if (draft.mode === "try-on") {
    if (!draft.references.some((reference) => reference.role === "person")) return "试穿需要人物参考图"
    if (!draft.references.some((reference) => reference.role === "garment")) return "试穿需要服装参考图"
  }
  if (!draft.references.length && !draft.notes.trim()) return "请选择参考素材或填写提示词"
  return null
}
