import { afterEach, describe, expect, it, vi } from "vitest"
import {
  catalogEmptyGuidance, catalogReferencePrompts, catalogSourceForReference, filterCatalogEntries,
  loadStylingCatalog, readStylingCatalog, resetStylingCatalogCache,
} from "./reference-catalog"

afterEach(() => {
  resetStylingCatalogCache()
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

  it("按原服装系列筛选，引用所选视图的中英文描述", () => {
    const entries = readStylingCatalog([{
      id: "ZLY-COSTUME-1", role: "garment", title: "大衣", category: "春季", collection: "写实服装",
      promptZh: "通用服装描述",
      variants: [{
        id: "ZLY-COSTUME-1-side", image: "/api/styling/assets/zly-styling-library/images/costume/a.webp",
        angle: "侧面", angleEn: "side", promptZh: "竹节纹斜裁大衣", promptEn: "slub-weave bias-cut coat",
      }],
    }])
    expect(filterCatalogEntries(entries, "garment", "line", "春季", "ZLY-COSTUME-1", "写实服装")).toEqual(entries)
    expect(filterCatalogEntries(entries, "garment", "line", "春季", "", "动画服装")).toEqual([])
    expect(catalogReferencePrompts(entries[0], entries[0].variants[0])).toEqual({
      promptZh: "竹节纹斜裁大衣，侧面", promptEn: "slub-weave bias-cut coat, side",
    })
    expect(catalogSourceForReference()).toBe("zly")
    expect(catalogSourceForReference(entries[0].id)).toBe("zly")
    expect(catalogSourceForReference("posewear-pose-P1")).toBe("posewear")
  })
})

describe("loadStylingCatalog", () => {
  it("透传 available 与 root 并解析条目", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      source: "PoseWear", count: 1, root: "D:/assets", available: false,
      entries: [{
        id: "posewear-hair-H1", role: "hair", title: "短发",
        variants: [{ id: "default", image: "/api/styling/assets/posewear-hair/i/H1.webp" }],
      }],
    }), { status: 200 })))
    const load = await loadStylingCatalog("posewear")
    expect(load.available).toBe(false)
    expect(load.root).toBe("D:/assets")
    expect(load.entries).toHaveLength(1)
    expect(load.entries[0].role).toBe("hair")
  })

  it("同一页面分别缓存平台图库与原图库", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      source: "PoseWear", count: 0, root: "", available: true, entries: [],
    }), { status: 200 }))
    vi.stubGlobal("fetch", fetchMock)
    await loadStylingCatalog("zly")
    await loadStylingCatalog("posewear")
    await loadStylingCatalog("zly")
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/styling/catalog?source=zly", { credentials: "include" })
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/styling/catalog?source=posewear", { credentials: "include" })
  })

  it("401 提示重新登录且失败请求不缓存", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("unauthorized", { status: 401 })))
    await expect(loadStylingCatalog("zly")).rejects.toThrow("登录已过期")
    await expect(loadStylingCatalog("zly")).rejects.toThrow("登录已过期")
  })
})

describe("catalogEmptyGuidance", () => {
  it("目录缺失时提示环境变量配置", () => {
    const message = catalogEmptyGuidance("zly", { available: false, root: "D:/assets" })
    expect(message).toContain("未找到ZLY 图库")
    expect(message).toContain("D:/assets")
    expect(message).toContain("ZLY_AI_VIDEO_STUDIO_STYLING_ASSETS_DIR")
  })

  it("目录存在但没有素材时给出通用提示", () => {
    expect(catalogEmptyGuidance("posewear", { available: true, root: "" })).toContain("catalog.csv")
  })
})
