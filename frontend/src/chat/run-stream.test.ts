import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { subscribeRunStream } from "./run-stream"

/** 最小可用的 EventSource 替身：只记录监听器、readyState 与 close 次数。 */
class FakeEventSource {
  static OPEN = 1
  static instances: FakeEventSource[] = []
  readyState = 1
  closed = false
  private listeners = new Map<string, ((event: MessageEvent) => void)[]>()
  onerror: (() => void) | null = null
  constructor(public url: string) { FakeEventSource.instances.push(this) }
  addEventListener(type: string, listener: (event: MessageEvent) => void) {
    const list = this.listeners.get(type) || []
    list.push(listener)
    this.listeners.set(type, list)
  }
  close() { this.closed = true }
  emit(type: string, data?: unknown) {
    for (const listener of this.listeners.get(type) || []) listener({ data: JSON.stringify(data) } as MessageEvent)
  }
}

beforeEach(() => {
  FakeEventSource.instances = []
  vi.stubGlobal("EventSource", FakeEventSource)
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

function setup() {
  const onEvent = vi.fn()
  const onStatus = vi.fn()
  const onFinish = vi.fn()
  const onRecovering = vi.fn()
  const onFallback = vi.fn()
  const stop = subscribeRunStream({ url: "/api/x/runs/r1/events", onEvent, onStatus, onFinish, onRecovering, onFallback })
  return { onEvent, onStatus, onFinish, onRecovering, onFallback, stop }
}

describe("subscribeRunStream", () => {
  it("text 与 snapshot 共用归并回调，status 只传文案", () => {
    const { onEvent, onStatus } = setup()
    const source = FakeEventSource.instances[0]
    source.emit("text", { index: 0, text: "半截" })
    source.emit("snapshot", { parts: [] })
    source.emit("status", { label: "正在调用模型" })
    expect(onEvent.mock.calls).toEqual([[{ index: 0, text: "半截" }], [{ parts: [] }]])
    expect(onStatus).toHaveBeenCalledWith("正在调用模型")
  })

  it("done 只结束一次并关闭连接，之后重复终态不再回调", () => {
    const { onFinish, stop } = setup()
    const source = FakeEventSource.instances[0]
    source.emit("done")
    source.emit("terminal")
    expect(onFinish).toHaveBeenCalledTimes(1)
    expect(source.closed).toBe(true)
    stop()
    expect(source.closed).toBe(true)
  })

  it("连接中断只提示恢复，不结束订阅", () => {
    const { onRecovering, onFinish } = setup()
    const source = FakeEventSource.instances[0]
    source.onerror?.()
    expect(onRecovering).toHaveBeenCalledTimes(1)
    expect(onFinish).not.toHaveBeenCalled()
    source.emit("done")
    source.onerror?.()
    expect(onRecovering).toHaveBeenCalledTimes(1)
  })

  it("连接未恢复时按间隔兜底，恢复后不再触发", () => {
    vi.useFakeTimers()
    const { onFallback } = setup()
    const source = FakeEventSource.instances[0]
    source.readyState = 0
    vi.advanceTimersByTime(5000)
    expect(onFallback).toHaveBeenCalledTimes(1)
    source.readyState = FakeEventSource.OPEN
    vi.advanceTimersByTime(10000)
    expect(onFallback).toHaveBeenCalledTimes(1)
  })

  it("取消订阅后清掉定时器与连接", () => {
    vi.useFakeTimers()
    const { onFallback, stop } = setup()
    stop()
    vi.advanceTimersByTime(20000)
    expect(onFallback).not.toHaveBeenCalled()
  })
})