import { describe, expect, it } from "vitest"
import { parsePoseWearOutfitLink, poseWearOutfitCatalogId, readPoseWearOutfitImage } from "./posewear-catalog"

const outfit = { collection: "costume", id: "SPR-0011" } as const
const officialImage = "https://posewear.pages.dev/c/m/SPR-0011.webp"
const detail = (contentUrl: string) => `<script type="application/ld+json">${JSON.stringify({
  "@graph": [
    { "@type": "ImageObject", name: "大衣 + 绿色短裙裤", contentUrl },
    { "@type": "WebPage" },
  ],
})}</script><img src="/related-outfit.webp">`

describe("PoseWear 单件服装导入", () => {
  it.each([
    "https://posewear.pages.dev/#costume/SPR-0011",
    "https://posewear.pages.dev/#workbench/costume/SPR-0011",
    "https://posewear.pages.dev/costume/SPR-0011/",
    "https://posewear.pages.dev/en/costume/SPR-0011/",
    "https://posewear.pages.dev/c/t/SPR-0011.webp",
  ])("resolves one item from %s", (link) => {
    expect(parsePoseWearOutfitLink(link)).toEqual(outfit)
  })

  it("keeps anime and live-action IDs separate", () => {
    const anime = parsePoseWearOutfitLink("https://posewear.pages.dev/a/m/SPR-0011.webp")
    expect(poseWearOutfitCatalogId(anime)).toBe("posewear-anime-SPR-0011")
    expect(poseWearOutfitCatalogId(outfit)).toBe("posewear-costume-SPR-0011")
  })

  it.each([
    "https://posewear.pages.dev/#costume",
    "https://posewear.pages.dev/#pose/P001",
    "https://example.com/costume/SPR-0011/",
    "https://posewear.pages.dev.example.com/#costume/SPR-0011",
    "https://username:other@posewear.pages.dev/#costume/SPR-0011",
  ])("rejects a catalog or unrelated origin %s", (link) => {
    expect(() => parsePoseWearOutfitLink(link)).toThrow("单件服装")
  })

  it("uses exactly the primary image and title from the item's own details", () => {
    expect(readPoseWearOutfitImage(detail(officialImage), outfit)).toEqual({
      imageUrl: officialImage,
      label: "大衣 + 绿色短裙裤",
    })
    expect(() => readPoseWearOutfitImage(detail("https://posewear.pages.dev/c/m/SPR-0012.webp"), outfit)).toThrow("这件服装")
    expect(() => readPoseWearOutfitImage(detail("https://example.com/c/m/SPR-0011.webp"), outfit)).toThrow("这件服装")
  })
})
