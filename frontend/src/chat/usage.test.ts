import { describe, expect, it } from "vitest"
import { aggregateSessionUsage, cacheHitRate, formatMessageTime } from "./usage"

describe("formatMessageTime", () => {
  it("非法与空值返回空串", () => {
    expect(formatMessageTime(null)).toBe("")
    expect(formatMessageTime(undefined)).toBe("")
    expect(formatMessageTime("not-a-date")).toBe("")
  })

  it("当天只显示时分", () => {
    const now = new Date()
    const iso = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 9, 5).toISOString()
    expect(formatMessageTime(iso)).toBe("09:05")
  })

  it("跨天补月日", () => {
    const iso = new Date(2025, 0, 2, 6, 30).toISOString()
    expect(formatMessageTime(iso)).toBe("1/2 06:30")
  })
})

describe("aggregateSessionUsage", () => {
  it("没有用量时返回 null", () => {
    expect(aggregateSessionUsage([{ parts: [{ type: "markdown" }] }, {}])).toBeNull()
  })

  it("累加 tokens、缓存、请求次数与积分", () => {
    const totals = aggregateSessionUsage([
      { parts: [{ type: "usage", usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120, cached_tokens: 40, requests: 1, unit_credits: 2 } }] },
      { parts: [{ type: "markdown" }, { type: "usage", usage: { prompt_tokens: 50, completion_tokens: 10, cached_tokens: 0, requests: 2, unit_credits: 3 } }] },
    ])
    expect(totals).toEqual({
      replies: 2, prompt_tokens: 150, completion_tokens: 30, cached_tokens: 40,
      total_tokens: 180, requests: 3, unit_credits: 5, cost_cny: null, cost_basis: null,
    })
  })

  it("缺少 total_tokens 时按输入加输出补齐，费用口径混合标 mixed", () => {
    const totals = aggregateSessionUsage([
      { parts: [{ type: "usage", usage: { prompt_tokens: 10, completion_tokens: 5, cost_cny: 0.01, cost_basis: "actual" } }] },
      { parts: [{ type: "usage", usage: { prompt_tokens: 10, completion_tokens: 5, cost_cny: 0.02, cost_basis: "estimated" } }] },
    ])
    expect(totals?.total_tokens).toBe(30)
    expect(totals?.requests).toBe(2)
    expect(totals?.cost_cny).toBeCloseTo(0.03)
    expect(totals?.cost_basis).toBe("mixed")
  })
})

describe("cacheHitRate", () => {
  it("无输入或无缓存时不给百分比", () => {
    expect(cacheHitRate({ prompt_tokens: 0, cached_tokens: 10 })).toBeNull()
    expect(cacheHitRate({ prompt_tokens: 100, cached_tokens: 0 })).toBeNull()
  })

  it("四舍五入到整数", () => {
    expect(cacheHitRate({ prompt_tokens: 300, cached_tokens: 100 })).toBe(33)
    expect(cacheHitRate({ prompt_tokens: 200, cached_tokens: 150 })).toBe(75)
  })
})