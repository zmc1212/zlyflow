import { afterEach, describe, expect, it, vi } from "vitest"
import { catalogEmptyGuidance, loadPoseWearCatalog, readStylingCatalog, resetPoseWearCatalogCache } from "./reference-catalog"

afterEach(() => {
  resetPoseWearCatalogCache()
  vi.unstubAllGlobals()
})

describe("readStylingCatalog", () => {
  it("解析目录响应并丢弃没有变体的条目", () => {
    const entries = readStylingCatalog({
      source: "PoseWear",
      count: 2,
      entries: [
        {
          id: "posewear-costume-SPR-0001", role: "garment", title: "大衣 + 短裙", category: "春季",
          source: "PoseWear", sourceUrl: "https://posewear.pages.dev/#costume",
          promptZh: "外穿大衣，下身配短裙。", promptEn: "coat with a mini skirt",
          variants: [{
            id: "正面-default", image: "/api/styling/assets/posewear-costume/i/spring/SPR-0001.webp",
            thumbnail: "/api/styling/assets/posewear-costume/t/spring/SPR-0001.webp", angle: "正面",
          }],
        },
        { id: "posewear-bad", title: "缺图条目", role: "garment", variants: [] },
      ],
    })
    expect(entries).toHaveLength(1)
    expect(entries[0].promptZh).toBe("外穿大衣，下身配短裙。")
    expect(entries[0].promptEn).toBe("coat with a mini skirt")
    expect(entries[0].variants[0].thumbnail).toContain("/t/spring/")
  })

  it("兼容缺少 collection 与提示词的旧条目", () => {
    const entries = readStylingCatalog([{
      id: "posewear-pose-P001", role: "pose", title: "P001",
      variants: [{ id: "正面-line", image: "/api/styling/assets/posewear-poses/i/P001.webp", representation: "line" }],
    }])
    expect(entries).toHaveLength(1)
    expect(entries[0].collection).toBeUndefined()
    expect(entries[0].promptZh).toBeUndefined()
    expect(entries[0].variants[0].representation).toBe("line")
    expect(entries[0].variants[0].thumbnail).toBe("/api/styling/assets/posewear-poses/i/P001.webp")
  })
})

describe("loadPoseWearCatalog", () => {
  it("透传 available 与 root 并解析条目", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      source: "PoseWear", count: 1, root: "D:/assets", available: false,
      entries: [{
        id: "posewear-hair-H1", role: "hair", title: "短发",
        variants: [{ id: "default", image: "/api/styling/assets/posewear-hair/i/H1.webp" }],
      }],
    }), { status: 200 })))
    const load = await loadPoseWearCatalog()
    expect(load.available).toBe(false)
    expect(load.root).toBe("D:/assets")
    expect(load.entries).toHaveLength(1)
    expect(load.entries[0].role).toBe("hair")
  })

  it("同一页面内复用一次请求", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      source: "PoseWear", count: 0, root: "", available: true, entries: [],
    }), { status: 200 }))
    vi.stubGlobal("fetch", fetchMock)
    await loadPoseWearCatalog()
    await loadPoseWearCatalog()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it("401 提示重新登录且失败请求不缓存", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("unauthorized", { status: 401 })))
    await expect(loadPoseWearCatalog()).rejects.toThrow("登录已过期")
    await expect(loadPoseWearCatalog()).rejects.toThrow("登录已过期")
  })
})

describe("catalogEmptyGuidance", () => {
  it("目录缺失时提示环境变量配置", () => {
    const message = catalogEmptyGuidance({ available: false, root: "D:/assets" })
    expect(message).toContain("未找到 PoseWear 素材目录")
    expect(message).toContain("D:/assets")
    expect(message).toContain("ZLY_AI_VIDEO_STUDIO_STYLING_ASSETS_DIR")
  })

  it("目录存在但没有素材时给出通用提示", () => {
    expect(catalogEmptyGuidance({ available: true, root: "" })).toContain("catalog.csv")
  })
})
