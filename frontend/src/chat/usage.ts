/**
 * 对话用量与时间：三处对话共用的纯函数。
 *
 * 用量是消息里的 `usage` part（每轮一条），会话级汇总按消息顺序累加：
 * tokens、缓存命中、模型请求次数、平台积分与费用。费用来源分
 * `actual`（上游真实账单）/`estimated`（按价目估算），混在一起时标 `mixed`。
 */

export type ChatUsage = {
  prompt_tokens: number
  completion_tokens: number
  /** 上游未报总数时由调用方按输入 + 输出补齐。 */
  total_tokens?: number
  cached_tokens?: number
  cache_creation_tokens?: number
  requests?: number
  cost_cny?: number
  cost_basis?: "actual" | "estimated" | string
  unit_credits?: number
}

export type SessionUsageTotals = {
  replies: number
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  total_tokens: number
  requests: number
  unit_credits: number | null
  cost_cny: number | null
  cost_basis: "actual" | "estimated" | "mixed" | null
}

/** 消息时间戳：当天只显示 HH:mm，跨天补日期；缺失或非法返回空串（后端为 UTC ISO）。 */
export function formatMessageTime(iso: string | null | undefined): string {
  if (!iso) return ""
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ""
  const time = date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
  const today = new Date()
  const sameDay = date.getFullYear() === today.getFullYear()
    && date.getMonth() === today.getMonth()
    && date.getDate() === today.getDate()
  if (sameDay) return time
  return `${date.getMonth() + 1}/${date.getDate()} ${time}`
}

/** 汇总会话内所有 usage part；没有用量时不返回空壳，调用方据此隐藏统计入口。 */
/** 入参只要求「有 parts 且能手到 usage 段」，其余 part 字段原样忽略。 */
export type ChatUsageCarrier = { parts?: readonly { type: string; usage?: ChatUsage; [key: string]: unknown }[] }

export function aggregateSessionUsage(messages: readonly ChatUsageCarrier[]): SessionUsageTotals | null {
  let totals: SessionUsageTotals | null = null
  for (const message of messages) {
    for (const part of message.parts || []) {
      if (part.type !== "usage" || !part.usage) continue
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

/** 缓存命中率（整数百分比）；输入为 0 或无缓存时返回 null，调用方不显示该段。 */
export function cacheHitRate(usage: Pick<ChatUsage, "prompt_tokens" | "cached_tokens">): number | null {
  if (!usage.prompt_tokens || !usage.cached_tokens) return null
  return Math.round((usage.cached_tokens / usage.prompt_tokens) * 100)
}