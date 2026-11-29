import { describe, expect, it } from "vitest"
import { aggregateSessionUsage, concatMessageMarkdown, formatMessageTime, markdownTableRows, markdownTableToCsv } from "./message-actions"

describe("markdownTableRows", () => {
  it("解析标准三列表格并跳过对齐分隔行", () => {
    const raw = "| 镜头 | 画面 | 文案 |\n| --- | :---: | ---: |\n| 枝头鲜红 | 满枝鲜红 | 一树鲜红 |"
    expect(markdownTableRows(raw)).toEqual([
      ["镜头", "画面", "文案"],
      ["枝头鲜红", "满枝鲜红", "一树鲜红"],
    ])
  })

  it("转义竖线还原为字面字符，不会被当列切分", () => {
    const raw = "| a\\|b | c |\n| --- | --- |\n| x | y |"
    expect(markdownTableRows(raw)).toEqual([["a|b", "c"], ["x", "y"]])
  })

  it("容忍 CRLF、首尾空格与无首竖线的行", () => {
    const raw = "| a | b |\r\n| --- | --- |\r\n  1 | 2  "
    expect(markdownTableRows(raw)).toEqual([["a", "b"], ["1", "2"]])
  })

  it("全空行不产出", () => {
    expect(markdownTableRows("|  |  |\n| --- | --- |")).toEqual([])
    expect(markdownTableRows("没有表格的文本")).toEqual([])
  })
})

describe("markdownTableToCsv", () => {
  it("普通单元格直出，\\r\\n 行尾", () => {
    expect(markdownTableToCsv("| a | b |\n| --- | --- |\n| 1 | 2 |")).toBe("a,b\r\n1,2")
  })

  it("含逗号/引号/换行的单元格按 RFC 4180 加引号转义", () => {
    expect(markdownTableToCsv("| a |\n| --- |\n| x,\"y\" |\n| 多\\|行 |")).toBe('a\r\n"x,""y"""\r\n多|行')
  })
})

describe("concatMessageMarkdown", () => {
  it("拼接全部非空 markdown part，空段落与结构化 part 不参与", () => {
    expect(concatMessageMarkdown([
      { type: "markdown", text: "第一段" },
      { type: "markdown", text: "   " },
      { type: "tool", name: "canvas_read", label: "读取画布", status: "succeeded" },
      { type: "markdown", text: "第二段" },
    ])).toBe("第一段\n\n第二段")
  })
})

describe("formatMessageTime", () => {
  it("缺失或非法时间返回空串", () => {
    expect(formatMessageTime("")).toBe("")
    expect(formatMessageTime(undefined)).toBe("")
    expect(formatMessageTime("not-a-date")).toBe("")
  })
  it("UTC ISO（+00:00）能解析出时间", () => {
    expect(formatMessageTime("2026-11-28T03:56:00+00:00")).toMatch(/^\d{2}:\d{2}$|^\d{1,2}\/\d{1,2} \d{2}:\d{2}$/)
  })
})

describe("aggregateSessionUsage", () => {
  const usagePart = (usage: Record<string, unknown>) => ({ type: "usage", usage }) as never

  it("无 usage 时返回 null（隐藏用量入口）", () => {
    expect(aggregateSessionUsage([])).toBeNull()
    expect(aggregateSessionUsage([{ parts: [{ type: "markdown", text: "x" }] }])).toBeNull()
    expect(aggregateSessionUsage([{ parts: [] }, {}])).toBeNull()
  })

  it("跨消息聚合 tokens/请求数，requests 缺省按 1", () => {
    const totals = aggregateSessionUsage([
      { parts: [{ type: "markdown", text: "a" }, usagePart({ prompt_tokens: 1000, completion_tokens: 200, total_tokens: 1200, cached_tokens: 300, requests: 2 })] },
      { parts: [{ type: "markdown", text: "b" }, usagePart({ prompt_tokens: 500, completion_tokens: 100, total_tokens: 600 })] },
    ])
    expect(totals).toEqual({
      replies: 2, prompt_tokens: 1500, completion_tokens: 300, cached_tokens: 300, total_tokens: 1800,
      requests: 3, unit_credits: null, cost_cny: null, cost_basis: null,
    })
  })

  it("积分与费用按存在项累计；口径混合标记 mixed", () => {
    const totals = aggregateSessionUsage([
      { parts: [usagePart({ prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, unit_credits: 2, cost_cny: 0.01, cost_basis: "estimated" })] },
      { parts: [usagePart({ prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, unit_credits: 3, cost_cny: 0.02, cost_basis: "actual" })] },
    ])
    expect(totals?.unit_credits).toBe(5)
    expect(totals?.cost_cny).toBeCloseTo(0.03)
    expect(totals?.cost_basis).toBe("mixed")
  })

  it("某条缺积分不影响其余累计；全缺时为 null", () => {
    const totals = aggregateSessionUsage([
      { parts: [usagePart({ prompt_tokens: 1, completion_tokens: 1, total_tokens: 2, unit_credits: 2 })] },
      { parts: [usagePart({ prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 })] },
    ])
    expect(totals?.unit_credits).toBe(2)
    expect(aggregateSessionUsage([{ parts: [usagePart({ prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 })] }])?.unit_credits).toBeNull()
  })
})
