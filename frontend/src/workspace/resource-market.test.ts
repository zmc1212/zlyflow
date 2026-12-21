import { describe, expect, it } from "vitest"
import type { WorkspacePackageFile, WorkspaceResource } from "./api"
import { filterResources, formatFileSize, packageSummary, resourceCategories, resourceCategory, resourceCover, resourceSource, UNCATEGORIZED } from "./resource-market"

function resource(patch: Partial<WorkspaceResource> & Pick<WorkspaceResource, "id" | "name" | "resource_type">): WorkspaceResource {
  return {
    status: "active", version: 1, created_at: "now", updated_at: "now",
    description: "", category: "写作", instructions: "", references: {},
    builtin: false, version_id: `${patch.id}-v1`, ...patch,
  } as WorkspaceResource
}

const skill = (id: string, patch: Partial<WorkspaceResource> = {}) => resource({ id, name: id, resource_type: "skill", ...patch })
const expert = (id: string, patch: Partial<WorkspaceResource> = {}) => resource({ id, name: id, resource_type: "expert", ...patch })

const resources = [
  skill("outline-platform", { name: "长篇大纲", category: "写作", platform: true, description: "章节节奏与伏笔编排" }),
  skill("copy-platform", { name: "电商文案", category: "文案", platform: true }),
  skill("research-personal", { name: "竞品研究", category: "研究", favorite: true, description: "拆解竞品卖点" }),
  skill("translate-builtin", { name: "中英翻译", category: "翻译", builtin: true }),
  skill("code-personal", { name: "脚本助手", category: "代码" }),
  skill("imported-uncategorized", { name: "导入的周报助手", category: "" }),
  expert("product-expert", { name: "产品评审", category: "产品", platform: true }),
]

describe("workspace resource presentation", () => {
  it("maps every product category to an existing cover art", () => {
    expect(resourceCover("写作")).toBe("/assistant-covers/script.webp")
    expect(resourceCover("文案")).toBe("/assistant-covers/prompt.webp")
    expect(resourceCover("策划")).toBe("/assistant-covers/planning.webp")
    expect(resourceCover("研究")).toBe("/assistant-covers/review.webp")
    expect(resourceCover("翻译")).toBe("/assistant-covers/workflow.webp")
    expect(resourceCover("代码")).toBe("/assistant-covers/director.webp")
    expect(resourceCover("分析")).toBe("/assistant-covers/editing.webp")
    expect(resourceCover("学习")).toBe("/assistant-covers/shortvideo.webp")
    expect(resourceCover("产品")).toBe("/assistant-covers/assets.webp")
    expect(resourceCover(" 研究 ")).toBe("/assistant-covers/review.webp")
    expect(resourceCover("未知分类")).toBe("/assistant-covers/default.webp")
    expect(resourceCover("")).toBe("/assistant-covers/default.webp")
  })
  it("labels builtin, platform and personal resources", () => {
    expect(resourceSource({ builtin: true, platform: true } as WorkspaceResource)).toBe("builtin")
    expect(resourceSource({ builtin: false, platform: true } as WorkspaceResource)).toBe("platform")
    expect(resourceSource({ builtin: false } as WorkspaceResource)).toBe("personal")
  })
  it("lists only the active kind's categories in catalog order", () => {
    expect(resourceCategories(resources, "skill")).toEqual(["写作", "文案", "研究", "翻译", "代码", UNCATEGORIZED])
    expect(resourceCategories(resources, "expert")).toEqual(["产品"])
    expect(resourceCategories([], "skill")).toEqual([])
  })
  it("shows an explicit uncategorized label instead of borrowing the scope wording", () => {
    expect(resourceCategory({ category: "" } as WorkspaceResource)).toBe("未分类")
    expect(resourceCategory({ category: " 研究 " } as WorkspaceResource)).toBe("研究")
    expect(resourceCategory({} as WorkspaceResource)).toBe("未分类")
  })
})

describe("workspace resource filtering", () => {
  it("keeps only the active kind and category", () => {
    expect(filterResources(resources, "skill").map(item => item.id)).not.toContain("product-expert")
    expect(filterResources(resources, "skill", "研究").map(item => item.id)).toEqual(["research-personal"])
    expect(filterResources(resources, "expert", "研究")).toEqual([])
  })
  it("splits platform, favorite and personal scopes", () => {
    expect(filterResources(resources, "skill", "全部", "平台").map(item => item.id)).toEqual(["outline-platform", "copy-platform"])
    expect(filterResources(resources, "skill", "全部", "收藏").map(item => item.id)).toEqual(["research-personal"])
    expect(filterResources(resources, "skill", "全部", "我的").map(item => item.id)).toEqual(["research-personal", "code-personal", "imported-uncategorized"])
  })
  it("searches name, description and category without case sensitivity", () => {
    expect(filterResources(resources, "skill", "全部", "全部", "伏笔").map(item => item.id)).toEqual(["outline-platform"])
    expect(filterResources(resources, "skill", "全部", "全部", "竞品").map(item => item.id)).toEqual(["research-personal"])
    expect(filterResources(resources, "skill", "全部", "全部", " 文案 ").map(item => item.id)).toEqual(["copy-platform"])
    expect(filterResources(resources, "skill", "全部", "全部", "不存在的词")).toEqual([])
  })
  it("combines category, scope and search", () => {
    expect(filterResources(resources, "skill", "研究", "我的", "竞品").map(item => item.id)).toEqual(["research-personal"])
    expect(filterResources(resources, "skill", "研究", "平台", "竞品")).toEqual([])
  })
  it("finds resources that were imported without a category", () => {
    expect(filterResources(resources, "skill", UNCATEGORIZED).map(item => item.id)).toEqual(["imported-uncategorized"])
    expect(filterResources(resources, "skill", "全部", "我的").map(item => item.id)).toContain("imported-uncategorized")
  })
})

describe("skill package manifest summary", () => {
  const files: WorkspacePackageFile[] = [
    { path: "SKILL.md", size: 2048, kind: "entry" },
    { path: "references/style.md", size: 512, kind: "text" },
    { path: "references/long.md", size: 900000, kind: "text", omitted: true },
    { path: "assets/cover.png", size: 40960, kind: "binary" },
  ]
  it("counts files by kind and picks the entry file", () => {
    const summary = packageSummary(files)
    expect(summary.total).toBe(4)
    expect(summary.text).toBe(2)
    expect(summary.binary).toBe(1)
    expect(summary.entry?.path).toBe("SKILL.md")
  })
  it("treats unknown kinds as pack assets and tolerates empty manifests", () => {
    expect(packageSummary([{ path: "data/raw.bin", size: 3, kind: "unknown" }]).binary).toBe(1)
    expect(packageSummary()).toEqual({ total: 0, text: 0, binary: 0, entry: undefined })
  })
  it("formats file sizes for the manifest list", () => {
    expect(formatFileSize(0)).toBe("0 B")
    expect(formatFileSize(512)).toBe("512 B")
    expect(formatFileSize(2048)).toBe("2.0 KB")
    expect(formatFileSize(5 * 1024 * 1024)).toBe("5.0 MB")
  })
})
