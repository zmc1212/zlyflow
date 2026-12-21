import type { WorkspacePackageFile, WorkspaceResource } from "./api"

export type ResourceKind = "skill" | "expert"
export type ResourceScope = "全部" | "平台" | "收藏" | "我的"
export type ResourceSource = "builtin" | "platform" | "personal"

const CATEGORY_COVERS: Record<string, string> = {
  写作: "script",
  文案: "prompt",
  策划: "planning",
  研究: "review",
  翻译: "workflow",
  代码: "director",
  分析: "editing",
  学习: "shortvideo",
  产品: "assets",
}

export const resourceSourceLabels: Record<ResourceSource, string> = { builtin: "内置", platform: "平台", personal: "个人" }

export function resourceSource(resource: Pick<WorkspaceResource, "builtin" | "platform">): ResourceSource {
  return resource.builtin ? "builtin" : resource.platform ? "platform" : "personal"
}

export function resourceCover(category: string) {
  return `/assistant-covers/${CATEGORY_COVERS[category.trim()] || "default"}.webp`
}

export const UNCATEGORIZED = "未分类"

export function resourceCategory(resource: Pick<WorkspaceResource, "category">) {
  return (resource.category || "").trim() || UNCATEGORIZED
}

export function resourceCategories(resources: WorkspaceResource[], kind: ResourceKind) {
  return [...new Set(resources.filter(resource => resource.resource_type === kind).map(resourceCategory))]
}

export function filterResources(resources: WorkspaceResource[], kind: ResourceKind, category = "全部", scope: ResourceScope = "全部", search = "") {
  const query = search.trim().toLowerCase()
  return resources.filter(resource => resource.resource_type === kind
    && (category === "全部" || resourceCategory(resource) === category)
    && (scope === "全部" || (scope === "平台" ? !!resource.platform : scope === "收藏" ? !!resource.favorite : !resource.builtin && !resource.platform))
    && (!query || `${resource.name} ${resource.description} ${resourceCategory(resource)}`.toLowerCase().includes(query)))
}

export function packageSummary(files: WorkspacePackageFile[] = []) {
  return {
    total: files.length,
    text: files.filter(file => file.kind === "text").length,
    binary: files.filter(file => file.kind !== "entry" && file.kind !== "text").length,
    entry: files.find(file => file.kind === "entry"),
  }
}

export function formatFileSize(bytes: number) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B"
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
