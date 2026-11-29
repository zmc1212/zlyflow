// 画布助手消息与表格块的复制/下载动作。
// 纯函数（表格解析、CSV 转换、正文拼接、时间展示）与 DOM 动作（剪贴板、文件下载）
// 同文件维护；vitest 在 node 环境只覆盖纯函数，DOM 函数体内部才触碰浏览器 API。
import type { MessagePart } from "./api"

/** 解析 GFM 管道表格源码为单元格矩阵：跳过对齐分隔行（---），`\|` 还原为字面竖线。 */
export function markdownTableRows(raw: string): string[][] {
  const rows: string[][] = []
  for (const line of raw.split(/\r?\n/)) {
    if (!line.includes("|")) continue
    const body = line.trim().replace(/^\|/, "").replace(/\|\s*$/, "")
    // 按未转义的竖线切分（兼容 ES2018 lookbehind 之外的写法成本高，桌面端现代浏览器均支持）。
    const cells = body.split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, "|"))
    if (cells.every(cell => /^:?-+:?$/.test(cell) || cell === "")) continue
    if (cells.some(cell => cell)) rows.push(cells)
  }
  return rows
}

/** 表格源码转 CSV（RFC 4180：\r\n 行尾、引号转义）；配合下载时的 \uFEFF BOM 让 Excel 正确识别中文。 */
export function markdownTableToCsv(raw: string): string {
  return markdownTableRows(raw)
    .map(row => row.map(cell => (/[",\n\r]/.test(cell) ? `"${cell.replace(/"/g, '""')}"` : cell)).join(","))
    .join("\r\n")
}

/** 拼接一条消息里所有非空 Markdown 正文（复制回复用；问题卡/方案卡等结构化 part 不参与）。 */
export function concatMessageMarkdown(parts: MessagePart[]): string {
  return parts
    .filter((part): part is Extract<MessagePart, { type: "markdown" }> => part.type === "markdown" && !!part.text.trim())
    .map(part => part.text)
    .join("\n\n")
}

/** 消息时间戳：当天只显示 HH:mm，跨天补日期；created_at 缺失或非法返回空串（后端为 UTC ISO，Date 直接解析）。 */
export function formatMessageTime(iso: string | null | undefined): string {
  if (!iso) return ""
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ""
  const time = date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
  const now = new Date()
  return date.toDateString() === now.toDateString() ? time : `${date.getMonth() + 1}/${date.getDate()} ${time}`
}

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

/** 触发浏览器下载一个文本文件（CSV/Markdown 共用）。 */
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

export type SessionUsageTotals = {
  /** 含 usage 的回复条数 */
  replies: number
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  total_tokens: number
  /** 模型请求次数（后端逐次累计；缺省按 1 计） */
  requests: number
  /** 任一回复带积分才累计，否则 null（隐藏该行） */
  unit_credits: number | null
  cost_cny: number | null
  /** actual=全部实付；estimated=全部估算；mixed=两种口径并存 */
  cost_basis: "actual" | "estimated" | "mixed" | null
}

/** 聚合会话内全部 usage part（每条助手回复一条，后端 _merge_usage 已含多步工具循环的累计）；无用量数据返回 null。 */
export function aggregateSessionUsage(messages: { parts?: MessagePart[] }[]): SessionUsageTotals | null {
  let totals: SessionUsageTotals | null = null
  for (const message of messages) {
    for (const part of message.parts || []) {
      if (part.type !== "usage") continue
      const usage = part.usage
      if (!totals) totals = { replies: 0, prompt_tokens: 0, completion_tokens: 0, cached_tokens: 0, total_tokens: 0, requests: 0, unit_credits: null, cost_cny: null, cost_basis: null }
      totals.replies += 1
      totals.prompt_tokens += usage.prompt_tokens || 0
      totals.completion_tokens += usage.completion_tokens || 0
      totals.cached_tokens += usage.cached_tokens || 0
      totals.total_tokens += usage.total_tokens || (usage.prompt_tokens || 0) + (usage.completion_tokens || 0)
      totals.requests += usage.requests || 1
      if (typeof usage.unit_credits === "number") totals.unit_credits = (totals.unit_credits || 0) + usage.unit_credits
      if (typeof usage.cost_cny === "number") {
        totals.cost_cny = (totals.cost_cny || 0) + usage.cost_cny
        const basis: "actual" | "estimated" = usage.cost_basis === "actual" ? "actual" : "estimated"
        totals.cost_basis = totals.cost_basis && totals.cost_basis !== basis ? "mixed" : basis
      }
    }
  }
  return totals
}
