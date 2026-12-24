import { describe, expect, it } from "vitest"
import { assistantMarkdown, mergeWorkspaceEvent, type WorkspaceDetail, type WorkspaceMessage } from "./api"

function message(id: string, parts: WorkspaceMessage["parts"]): WorkspaceMessage {
  return {
    id, session_id: "ws-1", role: "assistant", run_id: "wsrun-1", sequence: 2,
    parts, selections: { skill_id: null, expert_id: null, knowledge_ids: [], model_id: "model-a", web_search: false },
    status: "running", version: 1, created_at: "now", updated_at: "now",
  } as WorkspaceMessage
}

function detail(parts: WorkspaceMessage["parts"]): WorkspaceDetail {
  return { session: { id: "ws-1" } as WorkspaceDetail["session"], messages: [message("msg-1", parts)], run: null }
}

describe("workspace streaming merge", () => {
  it("replaces a known part by index", () => {
    const merged = mergeWorkspaceEvent(detail([{ type: "markdown", text: "a" }]), { index: 0, text: "ab" }, "msg-1")
    expect(merged.messages[0].parts).toEqual([{ type: "markdown", text: "ab" }])
  })

  it("pads skipped indexes so the parts array never holds holes", () => {
    const merged = mergeWorkspaceEvent(detail([{ type: "markdown", text: "a" }]), { message_id: "msg-1", index: 3, text: "d" }, "msg-1")
    const parts = merged.messages[0].parts
    expect(parts).toHaveLength(4)
    expect(parts.every(part => part && typeof part.type === "string")).toBe(true)
    expect(parts[3]).toEqual({ type: "markdown", text: "d" })
  })

  it("ignores indexes that were already filled without dropping text", () => {
    const merged = mergeWorkspaceEvent(
      detail([{ type: "markdown", text: "a" }, { type: "tool", name: "knowledge_search", status: "succeeded" } as never]),
      { message_id: "msg-1", index: 1, text: "b" },
      "msg-1",
    )
    expect(merged.messages[0].parts).toHaveLength(2)
    expect(merged.messages[0].parts[1]).toEqual({ type: "markdown", text: "b" })
  })

  it("leaves other messages untouched", () => {
    const merged = mergeWorkspaceEvent(detail([{ type: "markdown", text: "a" }]), { message_id: "other", index: 0, text: "x" }, "msg-fallback")
    expect(merged.messages[0].parts).toEqual([{ type: "markdown", text: "a" }])
  })

  it("keeps generated image parts through snapshot merge", () => {
    const imagePart = {
      type: "image" as const,
      url: "https://cdn.example.com/a.png",
      prompt: "一只橘猫",
      aspect_ratio: "16:9",
    }
    const merged = mergeWorkspaceEvent(
      detail([{ type: "markdown", text: "a" }]),
      { message_id: "msg-1", parts: [{ type: "markdown", text: "图片已生成。" }, imagePart] },
      "msg-1",
    )
    expect(merged.messages[0].parts[1]).toEqual(imagePart)
  })

  it("includes generated image prompt when exporting markdown", () => {
    const text = assistantMarkdown([message("msg-1", [
      { type: "markdown", text: "图片已生成。" },
      { type: "image", url: "https://cdn.example.com/a.png", prompt: "一只橘猫" },
    ])])
    expect(text).toContain("生成图片：一只橘猫")
  })
})