import { describe, expect, it, vi } from "vitest"
import { composerKeyDown } from "./composer-keydown"

function keyEvent(init: { key?: string; shiftKey?: boolean; altKey?: boolean; isComposing?: boolean; keyCode?: number }) {
  return {
    key: init.key ?? "Enter",
    shiftKey: init.shiftKey ?? false,
    altKey: init.altKey ?? false,
    nativeEvent: { isComposing: init.isComposing ?? false, keyCode: init.keyCode ?? 13 },
    preventDefault: vi.fn(),
  } as never
}

describe("composerKeyDown", () => {
  it("回车提交并阻止默认换行", () => {
    const submit = vi.fn()
    const event = keyEvent({})
    composerKeyDown(submit)(event)
    expect(submit).toHaveBeenCalledTimes(1)
    expect((event as unknown as { preventDefault: ReturnType<typeof vi.fn> }).preventDefault).toHaveBeenCalled()
  })

  it("Shift / Alt + 回车是换行，不提交", () => {
    const submit = vi.fn()
    composerKeyDown(submit)(keyEvent({ shiftKey: true }))
    composerKeyDown(submit)(keyEvent({ altKey: true }))
    expect(submit).not.toHaveBeenCalled()
  })

  it("输入法组合与 keyCode 229 都不提交（拼音选字误发防护）", () => {
    const submit = vi.fn()
    composerKeyDown(submit)(keyEvent({ isComposing: true }))
    composerKeyDown(submit)(keyEvent({ keyCode: 229 }))
    expect(submit).not.toHaveBeenCalled()
  })

  it("忙碌时不提交，但仍拦掉换行", () => {
    const submit = vi.fn()
    const event = keyEvent({})
    composerKeyDown(submit, () => true)(event)
    expect(submit).not.toHaveBeenCalled()
    expect((event as unknown as { preventDefault: ReturnType<typeof vi.fn> }).preventDefault).toHaveBeenCalled()
  })

  it("非回车键完全交给浏览器", () => {
    const submit = vi.fn()
    const event = keyEvent({ key: "a" })
    composerKeyDown(submit)(event)
    expect(submit).not.toHaveBeenCalled()
    expect((event as unknown as { preventDefault: ReturnType<typeof vi.fn> }).preventDefault).not.toHaveBeenCalled()
  })
})