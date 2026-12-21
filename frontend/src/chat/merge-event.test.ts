import { describe, expect, it } from "vitest"
import { mergeChatEvent } from "./merge-event"

type Part = { type: "markdown"; text: string } | { type: "tool"; name: string; label: string; status: string } | { type: "question"; id: string }
type Message = { id: string; parts: Part[] }
type Detail = { messages: Message[]; run: { id: string; message_id: string } | null }

const markdown = (text: string): Part => ({ type: "markdown", text })
const detail = (parts: Part[], extra: Partial<Message> = {}): Detail => ({
  messages: [{ id: "m1", parts, ...extra }],
  run: { id: "r1", message_id: "m1" },
})

describe("mergeChatEvent", () => {
  it("按 index 替换文本段", () => {
    const next = mergeChatEvent(detail([markdown("a")]), { index: 0, text: "ab" }, "m1", markdown)
    expect(next.messages[0].parts).toEqual([markdown("ab")])
  })

  it("跳号索引补齐空段落，数组不留空洞", () => {
    const parts = mergeChatEvent(detail([markdown("a")]), { index: 3, text: "d" }, "m1", markdown).messages[0].parts
    expect(parts).toHaveLength(4)
    expect(parts.every(Boolean)).toBe(true)
    expect(parts[3]).toEqual(markdown("d"))
  })

  it("已填过的索引被正文覆盖也不丢结构", () => {
    const parts = mergeChatEvent(
      detail([markdown("a"), { type: "tool", name: "search", label: "检索", status: "succeeded" }]),
      { index: 1, text: "b" },
      "m1",
      markdown,
    ).messages[0].parts
    expect(parts).toHaveLength(2)
    expect(parts[1]).toEqual(markdown("b"))
  })

  it("快照整体替换并过滤空项", () => {
    const parts = mergeChatEvent(
      detail([markdown("x")]),
      { parts: [markdown("完整"), null, { type: "question", id: "q" }] as unknown as Part[] },
      "m1",
      markdown,
    ).messages[0].parts
    expect(parts).toEqual([markdown("完整"), { type: "question", id: "q" }])
  })

  it("event.message_id 优先，其他消息与 run 引用不变", () => {
    const source = detail([markdown("a")])
    source.messages.push({ id: "m2", parts: [markdown("keep")] })
    const next = mergeChatEvent(source, { message_id: "m2", index: 0, text: "changed" }, "m1", markdown)
    expect(next.messages[0].parts).toEqual([markdown("a")])
    expect(next.messages[1].parts).toEqual([markdown("changed")])
    expect(next.run).toBe(source.run)
  })

  it("没有 index 也没有 parts 时原样返回消息", () => {
    const source = detail([markdown("a")])
    expect(mergeChatEvent(source, { message_id: "m1" }, "m1", markdown).messages[0]).toEqual(source.messages[0])
  })
})