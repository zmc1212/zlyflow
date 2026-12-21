/**
 * 运行事件流订阅：三处对话共用的唯一 EventSource 实现。
 *
 * 协议（三处一致）：`text` / `snapshot` 携带归并数据，`status` 携带阶段文案，
 * `done` / `terminal` 表示终态。连接中断时不清空现场，只提示「正在恢复」，
 * 并按固定间隔兜底读一次详情，避免事件丢失后界面卡在「正在回复」。
 */

export type RunStreamStatusEvent = { label?: string }

export type RunStreamOptions<TEvent> = {
  /** 例如 `${WORKSPACE_API}/runs/${run.id}/events`。 */
  url: string
  onEvent: (event: TEvent) => void
  onStatus: (label: string) => void
  /** 终态回调：只触发一次，页面在这里重读详情并复位阶段文案。 */
  onFinish: () => void
  /** 连接中断时的提示（不终止订阅，EventSource 会自行重连）。 */
  onRecovering: () => void
  /** 兜底轮询：连接未恢复时按间隔调用一次。 */
  onFallback: () => void
  fallbackMs?: number
}

/**
 * 订阅运行事件流，返回取消订阅函数（清理时先标记已结束，再关连接、清定时器）。
 * 放在普通函数而非 hook 里，页面 useEffect 只留三五行，也便于用假 EventSource 测试。
 */
export function subscribeRunStream<TEvent>({
  url,
  onEvent,
  onStatus,
  onFinish,
  onRecovering,
  onFallback,
  fallbackMs = 5000,
}: RunStreamOptions<TEvent>): () => void {
  const source = new EventSource(url)
  let finished = false
  const finish = () => {
    if (finished) return
    finished = true
    source.close()
    onFinish()
  }
  const readEvent = (event: MessageEvent) => onEvent(JSON.parse(event.data) as TEvent)
  source.addEventListener("text", readEvent)
  source.addEventListener("snapshot", readEvent)
  source.addEventListener("status", (event) => onStatus(String(JSON.parse((event as MessageEvent).data)?.label ?? "")))
  source.addEventListener("done", finish)
  source.addEventListener("terminal", finish)
  source.onerror = () => { if (!finished) onRecovering() }
  const timer = setInterval(() => {
    if (!finished && source.readyState !== EventSource.OPEN) onFallback()
  }, fallbackMs)
  return () => {
    finished = true
    source.close()
    clearInterval(timer)
  }
}