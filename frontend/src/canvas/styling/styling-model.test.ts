import { describe, expect, it } from "vitest"
import { createStylingNode, parseCanvasContent, serializeCanvasDraft } from "../canvas-model"
import type { CanvasWorkflowMode } from "../canvas-generation"
import { stylingWorkflowIssue } from "./styling-generation"
import { catalogReferencePrompts, filterStylingCatalog, stylingCatalogVariants } from "./reference-catalog"
import {
  addStylingReferences, EMPTY_STYLING_DRAFT, planStylingTasks, readStylingDraft, stylingInputIssue,
  type StylingReference,
} from "./styling-model"

function ref(id: string, role: StylingReference["role"], data: Partial<StylingReference> = {}): StylingReference {
  return { id, role, url: `/api/canvas/media/files/${id}.webp`, label: id, ...data }
}

const person = ref("person", "person")
const outfit = ref("outfit", "garment")
const pose = ref("pose-line", "pose", { poseGroup: "turn-side", representation: "line", angle: "侧面" })
const depth = ref("pose-depth", "pose", { poseGroup: "turn-side", representation: "depth", angle: "侧面" })
const overhead = ref("pose-above", "pose", { poseGroup: "turn-above", angle: "俯拍" })
const lighting = ref("lighting", "lighting")

describe("造型工作台", () => {
  it("reuses shared slots and only groups line and depth at the same angle", () => {
    const tasks = planStylingTasks({
      ...EMPTY_STYLING_DRAFT, mode: "try-on", references: [lighting, person, pose, depth, outfit, overhead],
    })
    expect(tasks.map((task) => task.references.map((item) => item.id))).toEqual([
      ["person", "outfit", "pose-line", "pose-depth", "lighting"],
      ["person", "outfit", "pose-above", "lighting"],
    ])
    expect(tasks[0].prompt).toContain("<Picture 5> 光影参考")
    expect(tasks[1].prompt).toContain("<Picture 4> 光影参考")
    expect(tasks[1].prompt).not.toContain("<Picture 5>")
  })

  it("splits multiple persons and garments into one task per combination", () => {
    const personB = ref("person-b", "person", { label: "人物乙" })
    const outfitB = ref("outfit-b", "garment", { label: "服装乙" })
    const tasks = planStylingTasks({
      ...EMPTY_STYLING_DRAFT, mode: "try-on",
      references: [person, personB, outfit, outfitB, pose, depth],
    })
    expect(tasks).toHaveLength(4)
    expect(tasks.map((task) => task.label)).toEqual([
      "person × outfit", "person × 服装乙", "人物乙 × outfit", "人物乙 × 服装乙",
    ])
    for (const task of tasks) {
      expect(task.references.filter((item) => item.role === "person")).toHaveLength(1)
      expect(task.references.filter((item) => item.role === "garment")).toHaveLength(1)
      expect(stylingInputIssue({ ...EMPTY_STYLING_DRAFT, mode: "try-on", references: task.references })).toBeNull()
    }
    expect(tasks[0].prompt).toContain("<Picture 1> 人物身份参考")
    expect(tasks[0].prompt).toContain("<Picture 2> 服装参考")
    // 单人物 + 多服装同样按组合拆分
    const solo = planStylingTasks({ ...EMPTY_STYLING_DRAFT, references: [person, outfit, outfitB] })
    expect(solo).toHaveLength(2)
    expect(solo[0].references.map((item) => item.id)).toEqual(["person", "outfit"])
  })

  it("sends a combined, ordered prompt without losing custom instructions", () => {
    const [task] = planStylingTasks({
      ...EMPTY_STYLING_DRAFT, notes: "Backlit window.", language: "en", style: "film", poseOutput: "combined",
      references: [person, outfit, pose, overhead],
    })
    expect(task.references).toHaveLength(4)
    expect(task.prompt).toContain("separate panels within one image")
    expect(task.prompt).toContain("<Picture 2> Outfit reference")
    expect(task.prompt.endsWith("Backlit window.")).toBe(true)
  })

  it("writes the selected asset description into the prompt", () => {
    const [task] = planStylingTasks({
      ...EMPTY_STYLING_DRAFT,
      references: [
        { ...outfit, promptZh: "外穿大衣，下身配象牙白短裙。" },
        { ...depth, promptZh: "自然站姿" },
      ],
    })
    expect(task.prompt).toContain("<Picture 1> 服装参考")
    expect(task.prompt).toContain("参考描述：外穿大衣，下身配象牙白短裙")
    expect(task.prompt).toContain("<Picture 2> 姿势与机位参考")
    expect(task.prompt).toContain("参考描述：自然站姿，深度图")
  })

  it("builds bilingual catalog prompts with angle and pose representation", () => {
    const entry = {
      id: "posewear-pose-P001", role: "pose" as const, title: "自然站姿", promptZh: "自然站姿。",
      promptEn: "natural standing pose.", source: "PoseWear", sourceUrl: "", variants: [],
    }
    expect(catalogReferencePrompts(entry, {
      id: "侧面-depth", image: "/image.webp", thumbnail: "/thumb.webp",
      angle: "侧面", angleEn: "side view", representation: "depth",
    })).toEqual({
      promptZh: "自然站姿，侧面，深度图",
      promptEn: "natural standing pose, side view, depth map",
    })
    expect(catalogReferencePrompts(entry, {
      id: "正面-line", image: "/image.webp", thumbnail: "/thumb.webp", angle: "正面", representation: "line",
    })).toEqual({ promptZh: "自然站姿，姿势线稿", promptEn: "natural standing pose, pose sketch" })
  })

  it("retains a slot's position when switching views and ignores duplicate imports", () => {
    const a = { ...pose, catalogId: "turn", variantId: "side-line" }
    const b = { ...overhead, catalogId: "turn", variantId: "above-line" }
    expect(addStylingReferences([person, a], [{ ...a, id: "repeat", url: "/new-upload" }])).toEqual([person, a])
    expect(addStylingReferences([person, a, outfit], [b], a.id)).toEqual([person, { ...b, id: a.id }, outfit])
  })

  it("checks the selected task's reference count against registry capabilities", () => {
    const mode: CanvasWorkflowMode = { id: "edit", name: "多图编辑", media_type: "image", min_references: 1, max_references: 3 }
    const refs = [person, outfit, pose, overhead]
    expect(stylingWorkflowIssue(mode, planStylingTasks({ ...EMPTY_STYLING_DRAFT, references: refs }))).toBeNull()
    expect(stylingWorkflowIssue(mode, planStylingTasks({ ...EMPTY_STYLING_DRAFT, references: refs, poseOutput: "combined" }))).toContain("有 4 张")
    expect(stylingInputIssue({ ...EMPTY_STYLING_DRAFT, mode: "try-on", references: [person] })).toBe("试穿需要服装参考图")
  })

  it("round-trips a scheme with its job IDs inside a version 2 canvas draft", () => {
    const draft = { ...EMPTY_STYLING_DRAFT, references: [person, pose], jobs: [{ id: "job-1", label: "侧面" }] }
    const created = createStylingNode({ x: 12, y: 34 }, "窗边造型", draft)
    const parsed = parseCanvasContent(serializeCanvasDraft([created], []))
    expect(parsed.nodes[0].type).toBe("styling")
    expect(parsed.nodes[0].data.styling).toEqual(draft)
    expect(readStylingDraft({ references: [{ ...person, role: "broken" }], jobs: [null] })).toEqual(EMPTY_STYLING_DRAFT)
  })
})

describe("参考图库目录", () => {
  it("includes the general outfit catalog and searchable scene and furniture collections", () => {
    expect(filterStylingCatalog("garment", "line").length).toBeGreaterThanOrEqual(452)
    expect(filterStylingCatalog("garment", "line", "现代日常").length).toBeGreaterThan(4)
    expect(filterStylingCatalog("scene", "line", "", "客厅").length).toBeGreaterThan(0)
    expect(filterStylingCatalog("furniture", "line", "", "沙发").length).toBeGreaterThan(0)
  })

  it("only lists poses with depth views in depth mode and keeps prior variant IDs", () => {
    const depthEntries = filterStylingCatalog("pose", "depth")
    expect(depthEntries.every((entry) => stylingCatalogVariants(entry, "depth").length > 0)).toBe(true)
    expect(depthEntries.reduce((count, entry) => count + stylingCatalogVariants(entry, "depth").length, 0)).toBeGreaterThanOrEqual(373)
    const savedPose = depthEntries.find((entry) => entry.id === "shisei-pose-P001")!
    const line = stylingCatalogVariants(savedPose, "line").find((view) => view.id === "front-line")!
    const depth = stylingCatalogVariants(savedPose, "depth").find((view) => view.id === "front-depth")!
    expect(line.poseGroup).toBe(depth.poseGroup)
    expect(depth.image).toContain("/depth/w900/")
  })
})
