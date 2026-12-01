import { PATHS, type GenerateMediaType } from "../paths"

/** 按账号记录最近使用的生成类型；只影响进入站点的默认落点，不改变显式路由。 */
export const LAST_GENERATE_MEDIA_STORAGE_PREFIX = "zly-last-generate-media:"

export function lastGenerateMediaKey(userId: string | null | undefined): string {
  return `${LAST_GENERATE_MEDIA_STORAGE_PREFIX}${userId ?? ""}`
}

export function readLastGenerateMedia(userId: string | null | undefined): GenerateMediaType | null {
  if (!userId) return null
  try {
    const value = globalThis.localStorage?.getItem(lastGenerateMediaKey(userId))
    return value === "image" || value === "video" ? value : null
  } catch {
    return null
  }
}

export function rememberGenerateMedia(userId: string | null | undefined, mediaType: GenerateMediaType): void {
  if (!userId) return
  try {
    globalThis.localStorage?.setItem(lastGenerateMediaKey(userId), mediaType)
  } catch {
    // 隐私模式或存储被禁用：只影响下次默认落点，保持当前页面可用。
  }
}

export function initialGeneratePath(userId: string | null | undefined): string {
  return readLastGenerateMedia(userId) === "image" ? PATHS.generateImage : PATHS.generateVideo
}
