import { uploadCanvasMedia } from "../canvas-api"
import { fetchCanvasReferenceFile } from "../canvas-generation"
import { newStylingReferenceId, type StylingReference } from "./styling-model"

const POSEWEAR_ORIGIN = "https://posewear.pages.dev"
const POSEWEAR_IMAGE_ORIGIN = "https://pwimg.0vo.pro"
export const POSEWEAR_COSTUME_URL = `${POSEWEAR_ORIGIN}/#costume`

const ITEM_ID = "([A-Za-z0-9][A-Za-z0-9_-]{0,63})"
const SHARE_ROUTE = new RegExp(`^#(?:workbench/)?(costume|anime)/${ITEM_ID}/?$`)
const DETAIL_ROUTE = new RegExp(`^/(?:en/)?(costume|anime)/${ITEM_ID}/?$`)
const DISPLAY_IMAGE_ROUTE = new RegExp(`^/([ca])/(?:t|m|i)/${ITEM_ID}\\.(?:webp|png|jpe?g)$`, "i")
const ORIGINAL_IMAGE_ROUTE = new RegExp(`^/o/([ca])/${ITEM_ID}\\.(?:webp|png|jpe?g)$`, "i")

export type PoseWearOutfit = {
  collection: "costume" | "anime"
  id: string
}

function imageIdentity(url: URL): PoseWearOutfit | null {
  const match = url.origin === POSEWEAR_ORIGIN ? url.pathname.match(DISPLAY_IMAGE_ROUTE)
    : url.origin === POSEWEAR_IMAGE_ORIGIN ? url.pathname.match(ORIGINAL_IMAGE_ROUTE) : null
  if (!match || url.username || url.password) return null
  return { collection: match[1].toLowerCase() === "c" ? "costume" : "anime", id: match[2] }
}

export function parsePoseWearOutfitLink(input: string): PoseWearOutfit {
  try {
    const url = new URL(input.trim())
    if (!url.username && !url.password) {
      if (url.origin === POSEWEAR_ORIGIN) {
        const match = (url.pathname === "/" ? url.hash.match(SHARE_ROUTE) : null) ?? url.pathname.match(DETAIL_ROUTE)
        if (match) return { collection: match[1] === "anime" ? "anime" : "costume", id: match[2] }
      }
      const picture = imageIdentity(url)
      if (picture) return picture
    }
  } catch {
    // The user sees the same guidance for malformed URLs and unsupported paths.
  }
  throw new Error("请粘贴 PoseWear 单件服装的分享链接或图片地址")
}

export function poseWearOutfitCatalogId({ collection, id }: PoseWearOutfit) {
  return `posewear-${collection}-${id}`
}

export function readPoseWearOutfitImage(html: string, outfit: PoseWearOutfit): { imageUrl: string; label: string } {
  // Read one item's published ImageObject without parsing or loading the related images in its HTML.
  const ld = html.match(/<script\s+type=["']application\/ld\+json["'][^>]*>([\s\S]*?)<\/script>/i)?.[1]
  if (ld) {
    try {
      const graph = JSON.parse(ld)?.["@graph"]
      if (Array.isArray(graph)) {
        for (const entry of graph) {
          if (entry?.["@type"] !== "ImageObject" || typeof entry.contentUrl !== "string") continue
          const url = new URL(entry.contentUrl)
          const identity = imageIdentity(url)
          if (identity?.collection !== outfit.collection || identity.id !== outfit.id) continue
          return {
            imageUrl: url.href,
            label: typeof entry.name === "string" && entry.name.trim() ? entry.name.trim().slice(0, 200) : outfit.id,
          }
        }
      }
    } catch {
      // An invalid or changed detail page must not be imported as a picture.
    }
  }
  throw new Error("原站详情没有这件服装的可用图片，请从原站保存该图后本地上传")
}

export async function importPoseWearOutfit(csrfToken: string, outfit: PoseWearOutfit): Promise<StylingReference> {
  const detail = `${POSEWEAR_ORIGIN}/${outfit.collection}/${encodeURIComponent(outfit.id)}/`
  let response: Response
  try {
    response = await fetch(detail, { credentials: "omit", redirect: "error", signal: AbortSignal.timeout(15_000) })
  } catch {
    throw new Error("无法连接 PoseWear，请检查网络或从本地上传这张图")
  }
  if (!response.ok) throw new Error(`PoseWear 服装详情读取失败（HTTP ${response.status}）`)
  const { imageUrl, label } = readPoseWearOutfitImage(await response.text(), outfit)
  const file = await fetchCanvasReferenceFile(imageUrl, 1)
  const uploaded = await uploadCanvasMedia(csrfToken, file)
  return {
    id: newStylingReferenceId(),
    role: "garment",
    label,
    url: uploaded.url,
    catalogId: poseWearOutfitCatalogId(outfit),
    variantId: "default",
  }
}
