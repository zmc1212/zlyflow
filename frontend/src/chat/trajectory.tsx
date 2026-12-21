import { useCallback, useEffect, useRef, useState } from "react"
import { Alert, Button, Drawer, Empty, Spin, Tag, Tooltip } from "antd"
import { Activity, RefreshCw } from "lucide-react"
import "./trajectory.css"

/**
 * 运行轨迹抽屉：三处对话（创作空间 / 导演台助手 / 画布助手）共用。
 *
 * 数据形状由后端统一为 `{ session, events, checkpoint, event_count }`，
 * 事件内容按 kind 分派渲染；字段做兼容读取，因为三个服务记录的 payload
 * 命名不完全一致（如 tool_result 的 name/arguments 与 tool/args）。
 */

export type ChatTraceEvent = {
  seq: number
  run_id: string
  kind: string
  payload: Record<string, any>
  created_at: string
}

export type ChatTraceCheckpoint = {
  summary: string
  covered_sequence: number
  covered_message_ids?: string[]
  tokens_before?: number
  tokens_after?: number
  method?: string
  created_at?: string
  event_seq?: number
}

export type ChatTraceData = {
  session: { id: string; title?: string }
  events: ChatTraceEvent[]
  checkpoint: ChatTraceCheckpoint | null
  event_count: number
}

export const TRACE_KIND_LABELS: Record<string, string> = {
  session_created: "会话创建",
  user_message: "用户消息",
  run_queued: "已排队",
  run_started: "开始运行",
  run_phase: "运行阶段",
  knowledge_prefetch: "知识库预检索",
  compaction: "上下文压缩",
  context_assembled: "上下文装配",
  context_delta: "上下文增量",
  model_response: "模型响应",
  assistant_message: "助手消息",
  tool_call: "工具调用",
  tool_result: "工具结果",
  citations: "引用来源",
  question: "问题卡",
  format_error: "格式错误",
  format_repair: "格式修复",
  run_finished: "运行结束",
  session_forked: "会话分支",
  session_fork_created: "已创建分支",
  subagent_started: "子代理启动",
  subagent_result: "子代理结果",
  image_described: "读取图片",
  message_feedback: "消息反馈",
}

const KIND_COLORS: Record<string, string> = {
  session_created: "default",
  user_message: "blue",
  run_queued: "default",
  run_started: "cyan",
  run_phase: "default",
  knowledge_prefetch: "geekblue",
  compaction: "purple",
  context_assembled: "cyan",
  context_delta: "default",
  model_response: "blue",
  assistant_message: "green",
  tool_call: "gold",
  tool_result: "gold",
  citations: "geekblue",
  question: "purple",
  format_error: "red",
  format_repair: "orange",
  run_finished: "green",
  session_forked: "purple",
  session_fork_created: "purple",
  subagent_started: "geekblue",
  subagent_result: "geekblue",
  image_described: "cyan",
  message_feedback: "green",
}

function forkModeLabel(mode: string): string {
  if (mode === "replay") return "重放"
  if (mode === "edit") return "编辑"
  return "分支"
}

function statusColor(status: string): string {
  if (status === "succeeded") return "green"
  if (status === "failed") return "red"
  if (status === "cancelled") return "orange"
  if (status === "interrupted") return "gold"
  return "default"
}

function usageText(usage: any): string {
  if (!usage || typeof usage !== "object") return ""
  const parts: string[] = []
  if (usage.total_tokens) parts.push(`${Number(usage.total_tokens).toLocaleString()} tokens`)
  if (usage.cost_cny) parts.push(`¥${Number(usage.cost_cny).toFixed(4)}`)
  if (usage.estimated) parts.push("估算")
  return parts.join(" · ")
}

function CheckpointCard({ checkpoint }: { checkpoint: ChatTraceCheckpoint }) {
  return <section className="chat-trace-checkpoint">
    <div className="chat-trace-checkpoint-head">
      <strong>当前压缩检查点</strong>
      <Tag color="purple">{checkpoint.method === "model" ? "模型摘要" : "自动降级摘要"}</Tag>
    </div>
    <p>{checkpoint.summary}</p>
    <small>
      覆盖到消息序号 {checkpoint.covered_sequence}
      {checkpoint.tokens_before ? ` · ${checkpoint.tokens_before.toLocaleString()} → ${(checkpoint.tokens_after || 0).toLocaleString()} tokens` : ""}
      {checkpoint.covered_message_ids?.length ? ` · ${checkpoint.covered_message_ids.length} 条消息` : ""}
    </small>
  </section>
}

function ContextLayers({ payload }: { payload: Record<string, any> }) {
  const layers: any[] = Array.isArray(payload.layers) ? payload.layers : []
  return <>
    <div className="chat-trace-meta">
      <span>预算 {Number(payload.budget_tokens || 0).toLocaleString()} tokens</span>
      <span>实际 {Number(payload.total_tokens || 0).toLocaleString()}</span>
      {payload.pinned_tokens ? <span>固定提示 {Number(payload.pinned_tokens).toLocaleString()}</span> : null}
      {payload.available_tokens ? <span>历史可用 {Number(payload.available_tokens).toLocaleString()}</span> : null}
      {payload.checkpoint_event_seq ? <Tag color="purple">检查点 #{payload.checkpoint_event_seq}</Tag> : null}
      {payload.native ? <Tag color="cyan">原生工具</Tag> : null}
      {payload.supervisor ? <Tag color="geekblue">子代理</Tag> : null}
      {payload.decisions ? <Tag color="gold">{payload.decisions} 条已确认决策</Tag> : null}
    </div>
    <div className="chat-trace-layers">
      {layers.map((layer) => <details className="chat-trace-layer" key={layer.name}>
        <summary>
          <strong>{layer.label || layer.name}</strong>
          <span>{Number(layer.tokens || 0).toLocaleString()} tokens</span>
          {layer.pinned ? <Tag>固定</Tag> : null}
          {layer.truncated ? <Tag color="warning">已裁剪</Tag> : null}
          {layer.count ? <span>{layer.count} 条</span> : null}
        </summary>
        <p className="chat-trace-preview">{layer.preview}</p>
        {layer.message_ids?.length ? <small>消息 ID：{layer.message_ids.slice(0, 12).join("、")}{layer.message_ids.length > 12 ? " …" : ""}</small> : null}
        {layer.citation_ids?.length ? <small>引用片段：{layer.citation_ids.join("、")}</small> : null}
        {layer.tool_names?.length ? <small>工具：{layer.tool_names.join("、")}</small> : null}
      </details>)}
    </div>
    {payload.dropped_message_ids?.length ? <p className="chat-trace-warning">
      为满足上下文预算，本轮移除了 {payload.dropped_message_ids.length} 条较早历史；原文仍保留在轨迹和消息表中。
    </p> : null}
  </>
}

function EventBody({ event }: { event: ChatTraceEvent }) {
  const payload = event.payload || {}
  if (event.kind === "context_assembled") return <ContextLayers payload={payload} />
  if (event.kind === "compaction") return <>
    <p className="chat-trace-summary">{payload.summary}</p>
    <div className="chat-trace-meta">
      <span>覆盖到消息序号 {payload.covered_sequence}</span>
      <span>{Number(payload.tokens_before || 0).toLocaleString()} → {Number(payload.tokens_after || 0).toLocaleString()} tokens</span>
      <Tag color="purple">{payload.method === "model" ? "模型摘要" : "自动降级摘要"}</Tag>
      {usageText(payload.usage) ? <span>{usageText(payload.usage)}</span> : null}
    </div>
  </>
  if (event.kind === "tool_call") return <>
    <div className="chat-trace-meta"><Tag color="gold">{payload.name || payload.tool}</Tag></div>
    <pre>{JSON.stringify(payload.arguments || payload.args || {}, null, 2)}</pre>
  </>
  if (event.kind === "tool_result") {
    // 创作空间记 {ok, name, chars, preview}；导演台/画布记 {status, tool, result_chars}。
    const ok = typeof payload.ok === "boolean" ? payload.ok : payload.status !== "failed"
    return <>
      <div className="chat-trace-meta">
        <Tag color={ok ? "green" : "red"}>{ok ? "成功" : "失败"}</Tag>
        <Tag color="gold">{payload.name || payload.tool}</Tag>
        <span>{Number(payload.chars ?? payload.result_chars ?? 0).toLocaleString()} 字符</span>
        {payload.truncated ? <Tag color="warning">已截断</Tag> : null}
      </div>
      {payload.error ? <Alert type="error" showIcon title={payload.error} /> : null}
      {payload.preview ? <pre>{payload.preview}</pre> : null}
      {payload.args || payload.arguments ? <pre>{JSON.stringify(payload.args || payload.arguments, null, 2)}</pre> : null}
    </>
  }
  if (event.kind === "model_response") return <>
    <div className="chat-trace-meta">
      {payload.model ? <Tag color="blue">{payload.model}</Tag> : null}
      {payload.native ? <Tag color="cyan">原生工具</Tag> : null}
      {payload.degraded ? <Tag color="orange">能力降级</Tag> : null}
      {usageText(payload.usage) ? <span>{usageText(payload.usage)}</span> : null}
      {payload.search_count ? <span>联网结果 {payload.search_count}</span> : null}
      {payload.tool_calls ? <Tag color="gold">{payload.tool_calls} 个工具调用</Tag> : null}
      <span>{Number(payload.raw_chars ?? payload.chars ?? 0).toLocaleString()} 字符</span>
    </div>
    {payload.raw_preview ? <pre>{payload.raw_preview}</pre> : null}
  </>
  if (event.kind === "assistant_message") return <>
    <div className="chat-trace-meta">
      <span>{Number(payload.chars || 0).toLocaleString()} 字符</span>
      {payload.question ? <Tag color="purple">含问题卡</Tag> : null}
      {payload.tool_calls?.length ? <Tag color="gold">{payload.tool_calls.length} 个工具调用</Tag> : null}
    </div>
    <pre>{payload.preview}</pre>
  </>
  if (event.kind === "run_phase") return <div className="chat-trace-meta"><Tag>{payload.phase}</Tag></div>
  if (event.kind === "run_finished") return <>
    <div className="chat-trace-meta">
      <Tag color={statusColor(payload.status)}>{payload.status}</Tag>
      {payload.phase ? <Tag>{payload.phase}</Tag> : null}
      {payload.retryable ? <Tag color="orange">可重试</Tag> : null}
      {usageText(payload.usage) ? <span>{usageText(payload.usage)}</span> : null}
      {payload.parts?.length ? <span>{payload.parts.join(" / ")}</span> : null}
    </div>
    {payload.error ? <Alert type={payload.status === "failed" ? "error" : "warning"} showIcon title={payload.error} /> : null}
  </>
  if (event.kind === "user_message") return <pre>{payload.text}</pre>
  if (event.kind === "knowledge_prefetch") return <div className="chat-trace-meta">
    <span>命中 {payload.count || 0} 个片段</span>
    {payload.citation_ids?.length ? <small>{payload.citation_ids.join("、")}</small> : null}
  </div>
  if (event.kind === "citations") return <div className="chat-trace-meta">
    <span>{Array.isArray(payload.items) ? payload.items.length : 0} 处引用</span>
  </div>
  if (event.kind === "question") return <div className="chat-trace-meta"><strong>{payload.question?.title}</strong></div>
  if (event.kind === "format_error") return <Alert type="error" showIcon title={payload.error} />
  if (event.kind === "format_repair") return <div className="chat-trace-meta">
    <Tag color={payload.success ? "green" : "red"}>{payload.success ? "修复成功" : "修复失败"}</Tag>
    {payload.error ? <span>{payload.error}</span> : null}
  </div>
  if (event.kind === "context_delta") return <div className="chat-trace-meta">
    <span>{Number(payload.tokens || 0).toLocaleString()} tokens</span>
    <span>{payload.message_count} 条消息</span>
    {payload.tool_names?.length ? <span>{payload.tool_names.join("、")}</span> : null}
  </div>
  if (event.kind === "session_forked") return <div className="chat-trace-meta">
    <Tag color="purple">{forkModeLabel(String(payload.mode || ""))}</Tag>
    <span>来源会话 {String(payload.source_session_id || "").slice(0, 18)}</span>
    <span>分支到消息序号 {payload.fork_sequence}</span>
    {payload.copied_message_ids?.length ? <span>复制 {payload.copied_message_ids.length} 条消息</span> : null}
  </div>
  if (event.kind === "session_fork_created") return <div className="chat-trace-meta">
    <Tag color="purple">{forkModeLabel(String(payload.mode || ""))}</Tag>
    <span>新会话 {String(payload.new_session_id || "").slice(0, 18)}</span>
    <span>分支到消息序号 {payload.fork_sequence}</span>
  </div>
  if (event.kind === "image_described") return <div className="chat-trace-meta">
    <Tag color={payload.status === "succeeded" ? "green" : "red"}>{payload.status === "succeeded" ? "已读取" : "未读取"}</Tag>
    <span>{payload.name || "图片"}</span>
    {payload.cached ? <Tag>缓存</Tag> : null}
    {payload.chars ? <span>{Number(payload.chars).toLocaleString()} 字</span> : null}
    {payload.reason ? <span>{payload.reason}</span> : null}
  </div>
  if (event.kind === "message_feedback") return <div className="chat-trace-meta">
    <Tag color={payload.value === "up" ? "green" : payload.value === "down" ? "red" : "default"}>
      {payload.value === "up" ? "有帮助" : payload.value === "down" ? "没帮助" : "已取消评价"}
    </Tag>
  </div>
  if (event.kind === "subagent_started") return <>
    <div className="chat-trace-meta">
      <Tag color="geekblue">{payload.role || "子代理"}</Tag>
      {payload.model ? <span>{payload.model}</span> : null}
    </div>
    <p className="chat-trace-summary">{payload.task}</p>
  </>
  if (event.kind === "subagent_result") return <>
    <div className="chat-trace-meta">
      <Tag color={payload.ok ? "green" : "red"}>{payload.ok ? "完成" : "失败"}</Tag>
      {payload.role ? <Tag color="geekblue">{payload.role}</Tag> : null}
      <span>{Number(payload.chars || 0).toLocaleString()} 字符</span>
      {usageText(payload.usage) ? <span>{usageText(payload.usage)}</span> : null}
    </div>
    {payload.error ? <Alert type="error" showIcon title={payload.error} /> : <pre>{payload.preview}</pre>}
  </>
  if (event.kind === "session_created") return <div className="chat-trace-meta">
    <Tag>{payload.selections?.model_id || "未选模型"}</Tag>
    {Object.values(payload.resource_names || {}).filter(Boolean).map((name: any) => <span key={String(name)}>{String(name)}</span>)}
  </div>
  if (event.kind === "run_queued" || event.kind === "run_started") return <div className="chat-trace-meta">
    <Tag>{payload.model || payload.selections?.model_id || "模型"}</Tag>
    {payload.selections?.knowledge_ids?.length ? <span>知识库 {payload.selections.knowledge_ids.length} 个</span> : null}
    {payload.selections?.skill_id ? <span>已选 Skill</span> : null}
    {payload.selections?.expert_id ? <span>已选专家</span> : null}
  </div>
  return <pre>{JSON.stringify(payload, null, 2)}</pre>
}

export default function ChatTrajectory({ open, onClose, load, title = "运行轨迹", emptyHint }: {
  open: boolean
  onClose: () => void
  /** 每次打开与点刷新时调用；错误由组件展示。 */
  load: () => Promise<ChatTraceData>
  title?: string
  emptyHint?: string
}) {
  const [data, setData] = useState<ChatTraceData | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState("")
  // 调用方通常传内联箭头函数；用 ref 持有最新加载器，避免父组件每次重渲染都重置并重拉轨迹。
  const loadRef = useRef(load)
  loadRef.current = load
  const ticket = useRef(0)

  const reload = useCallback(async () => {
    const current = ++ticket.current
    setLoading(true)
    setError("")
    try {
      const next = await loadRef.current()
      if (current === ticket.current) setData(next)
    } catch (caught) {
      if (current === ticket.current) setError(caught instanceof Error && caught.message ? caught.message : "读取运行轨迹失败")
    } finally {
      if (current === ticket.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    setData(null)
    void reload()
    return () => { ticket.current += 1 }
  }, [open, reload])

  return <Drawer
    open={open}
    onClose={onClose}
    size={780}
    className="chat-trace-drawer"
    title={<span className="chat-trace-title"><Activity size={17} />{title}</span>}
    extra={<Tooltip title="刷新轨迹"><Button type="text" size="small" icon={<RefreshCw size={14} />} onClick={() => void reload()} loading={loading}>刷新</Button></Tooltip>}
  >
    {loading && !data ? <div className="chat-trace-loading"><Spin size="small" /> 正在读取轨迹…</div> : null}
    {error ? <Alert type="error" showIcon title={error} /> : null}
    {!loading && !error && data && !data.events.length ? <Empty description={emptyHint || "还没有运行事件，发送一条消息后即可查看"} /> : null}
    {data ? <div className="chat-trace">
      <div className="chat-trace-summary-card">
        <div><strong>模型可见即已记录</strong><small>{data.event_count} 个事件 · 当前显示 {data.events.length} 个</small></div>
        {data.checkpoint ? <Tag color="purple">已压缩</Tag> : <Tag>未压缩</Tag>}
      </div>
      {data.checkpoint ? <CheckpointCard checkpoint={data.checkpoint} /> : null}
      <div className="chat-trace-list">
        {data.events.map((event) => <article className="chat-trace-event" data-kind={event.kind} key={`${event.run_id}-${event.seq}`}>
          <header className="chat-trace-event-head">
            <span className="chat-trace-seq">#{event.seq}</span>
            <Tag color={KIND_COLORS[event.kind] || "default"}>{TRACE_KIND_LABELS[event.kind] || event.kind}</Tag>
            <time>{new Date(event.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
            {event.run_id ? <code>{event.run_id.slice(0, 12)}</code> : null}
          </header>
          <div className="chat-trace-event-body"><EventBody event={event} /></div>
        </article>)}
      </div>
    </div> : null}
  </Drawer>
}