/**
 * 对话消息的复制与下载：三处对话共用（创作空间 / 导演台助手 / 画布助手）。
 * 纯 DOM 动作，node 环境（vitest）下调用会安全返回。
 */

/** 剪贴板写入；非安全源（局域网 http 下 navigator.clipboard 不存在）回落 execCommand。返回是否成功。 */
export async function copyPlainText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch { /* 权限被拒时走回落 */ }
  try {
    if (typeof document === "undefined") return false
    const area = document.createElement("textarea")
    area.value = text
    area.setAttribute("readonly", "")
    area.style.position = "fixed"
    area.style.opacity = "0"
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand("copy")
    area.remove()
    return ok
  } catch {
    return false
  }
}

/** 触发浏览器下载一个文本文件（CSV / Markdown 共用）。 */
export function downloadTextFile(filename: string, content: string, mime: string): void {
  if (typeof document === "undefined" || typeof Blob === "undefined") return
  const url = URL.createObjectURL(new Blob([content], { type: mime }))
  const anchor = document.createElement("a")
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}