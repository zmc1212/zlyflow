// 画布助手专有的表格解析与 CSV 转换。
// 时间展示、用量聚合已收到公共层 `chat/usage`，剪贴板与下载在 `chat/clipboard`，
// 本文件只留表格相关纯函数；为兼容既有引用，仍然再导出上述公共实现。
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

export { aggregateSessionUsage, cacheHitRate, formatMessageTime, type SessionUsageTotals } from "../../chat/usage"
export { copyPlainText, downloadTextFile } from "../../chat/clipboard"
