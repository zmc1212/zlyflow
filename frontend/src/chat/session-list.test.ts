import { describe, expect, it } from "vitest"
import { formatSessionTime, sortSessionsByUpdated } from "./session-list"

describe("formatSessionTime", () => {
  it("按距今时长给出刚刚 / 分钟 / 小时", () => {
    const now = Date.now()
    expect(formatSessionTime(new Date(now - 10_000).toISOString())).toBe("刚刚")
    expect(formatSessionTime(new Date(now - 5 * 60_000).toISOString())).toBe("5 分钟前")
    expect(formatSessionTime(new Date(now - 3 * 3_600_000).toISOString())).toBe("3 小时前")
  })

  it("跨天用两位月日，非法输入返回空串", () => {
    const old = new Date(Date.now() - 5 * 86_400_000)
    expect(formatSessionTime(old.toISOString())).toMatch(/^\d{2}\/\d{2}$/)
    expect(formatSessionTime("")).toBe("")
    expect(formatSessionTime("not-a-date")).toBe("")
    expect(formatSessionTime(null)).toBe("")
  })
})

describe("sortSessionsByUpdated", () => {
  it("按最近更新倒序，缺失时间排最后", () => {
    const sorted = sortSessionsByUpdated([
      { id: "a", updated_at: "2026-12-15T10:00:00Z" },
      { id: "b", updated_at: null },
      { id: "c", updated_at: "2026-12-16T10:00:00Z" },
    ])
    expect(sorted.map((item) => item.id)).toEqual(["c", "a", "b"])
  })

  it("不修改原数组", () => {
    const input = [{ id: "a", updated_at: "2026-12-15T10:00:00Z" }, { id: "b", updated_at: "2026-12-16T10:00:00Z" }]
    sortSessionsByUpdated(input)
    expect(input.map((item) => item.id)).toEqual(["a", "b"])
  })
})