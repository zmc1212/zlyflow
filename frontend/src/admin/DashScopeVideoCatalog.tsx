import { useMemo, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Alert, Button, Input, Space, Switch, Table, Tag, Tooltip, message } from "antd"
import { RefreshCw } from "lucide-react"
import { jsonMutation, requestJson } from "../api"

type PriceItem = { type?: string; price?: string | number; price_name?: string; price_unit?: string }
type DashScopeCapabilities = { workflows?: string[]; modes?: string[]; max_references?: number | null }
type DashScopeSource = {
  model?: string
  name?: string
  description?: string
  provider?: string
  capabilities?: string[]
  inference_provider?: string
  prices?: Array<{ prices?: PriceItem[] }> | PriceItem[]
  [key: string]: unknown
}

export type DashScopeVideoModel = {
  model: string
  model_id?: string
  builtin?: boolean
  display_name?: string | null
  template_key?: string | null
  template_known?: boolean
  dynamic_toggle_allowed?: boolean
  capabilities?: DashScopeCapabilities | null
  source?: DashScopeSource | null
  enabled?: boolean
  status?: string | null
  is_missing?: boolean
  authorized?: boolean | null
  last_seen_at?: string | null
}

type CatalogResponse = {
  models?: DashScopeVideoModel[]
  items?: DashScopeVideoModel[]
  total?: number
  workspace_key?: string
  latest_sync?: { fetched_at?: string | null; model_count?: number; authorized_count?: number; status?: string | null } | null
  message?: string | null
}

type Props = { csrfToken: string; providerKey: string; available: boolean }

function modelRows(value: CatalogResponse | DashScopeVideoModel[] | undefined): DashScopeVideoModel[] {
  if (Array.isArray(value)) return value
  return value?.models ?? value?.items ?? []
}

function authState(row: DashScopeVideoModel): boolean | null {
  if (typeof row.authorized === "boolean") return row.authorized
  return null
}

function statusState(row: DashScopeVideoModel): "enabled" | "ready" | "pending" | "retired" | "unauthorized" {
  const status = String(row.status ?? "").toLowerCase()
  if (row.is_missing || status === "missing") return "retired"
  if (row.template_known === false || status === "unknown_template") return "pending"
  if (authState(row) === false) return "unauthorized"
  return row.enabled ? "enabled" : "ready"
}

function priceLines(row: DashScopeVideoModel): string[] {
  const source = row.source?.prices ?? []
  const prices = source.flatMap((item) => Array.isArray((item as { prices?: PriceItem[] }).prices) ? (item as { prices: PriceItem[] }).prices : [item as PriceItem])
  return prices
    .filter((item) => item && item.price !== undefined && item.price !== null)
    .map((item) => `${item.price_name || item.type || "价格"}：${item.price}${item.price_unit ? ` ${item.price_unit}` : ""}`)
}

function priceText(row: DashScopeVideoModel): string {
  const lines = priceLines(row)
  if (!lines.length) return "未返回价格"
  return lines.slice(0, 3).join(" · ") + (lines.length > 3 ? ` · 还有 ${lines.length - 3} 项` : "")
}

function formatSyncTime(value?: string | null): string {
  if (!value) return ""
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false })
}

function statusTag(row: DashScopeVideoModel) {
  const state = statusState(row)
  const values = {
    enabled: ["green", "已启用"],
    ready: ["blue", "可启用"],
    pending: ["orange", "待适配"],
    retired: ["default", "退役/下架"],
    unauthorized: ["default", "不可用"],
  } as const
  const [color, label] = values[state]
  return <Tag color={color}>{label}</Tag>
}

export default function DashScopeVideoCatalog({ csrfToken, providerKey, available }: Props) {
  const queryClient = useQueryClient()
  const [keyword, setKeyword] = useState("")
  const query = useQuery({
    queryKey: ["cloud-video-model-catalog", providerKey],
    queryFn: () => requestJson<CatalogResponse>("/api/admin/providers/cloud-video/dashscope/models"),
    enabled: providerKey === "dashscope",
  })
  const sync = useMutation({
    mutationFn: () => requestJson<CatalogResponse>(
      "/api/admin/providers/cloud-video/dashscope/models/sync",
      jsonMutation(csrfToken, {}, "POST"),
    ),
    onSuccess: (data) => {
      queryClient.setQueryData(["cloud-video-model-catalog", providerKey], data)
      void queryClient.invalidateQueries({ queryKey: ["modes"] })
      void queryClient.invalidateQueries({ queryKey: ["pricing"] })
      message.success(`已同步 ${modelRows(data).length} 个百炼视频模型`)
    },
  })
  const toggle = useMutation({
    mutationFn: ({ model, enabled }: { model: string; enabled: boolean }) => requestJson<DashScopeVideoModel>(
      "/api/admin/providers/cloud-video/dashscope/models",
      jsonMutation(csrfToken, { model_id: model, enabled }, "PUT"),
    ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["cloud-video-model-catalog", providerKey] })
      void queryClient.invalidateQueries({ queryKey: ["modes"] })
      void queryClient.invalidateQueries({ queryKey: ["pricing"] })
    },
  })

  const rows = modelRows(query.data)
  const filteredRows = useMemo(() => {
    const needle = keyword.trim().toLocaleLowerCase()
    if (!needle) return rows
    return rows.filter((row) => `${row.model} ${row.display_name ?? ""} ${row.source?.provider ?? ""} ${row.source?.description ?? ""}`.toLocaleLowerCase().includes(needle))
  }, [keyword, rows])
  const enabledCount = rows.filter((row) => statusState(row) === "enabled").length
  const adaptedCount = rows.filter((row) => statusState(row) !== "pending" && statusState(row) !== "retired").length
  const authCount = rows.filter((row) => authState(row) === true).length

  if (providerKey !== "dashscope") return null

  return (
    <section className="mt-6 rounded-2xl border border-[color:var(--studio-border)] bg-[var(--studio-surface)] p-6 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-[color:var(--studio-text)]">百炼视频模型目录</h3>
          <p className="mt-1 max-w-[760px] text-xs leading-5 text-[color:var(--studio-text-muted)]">
            从当前业务空间同步官方视频模型。目录会保留模型能力、授权状态和官方价格，只有已适配的模型可以启用到创作页。
          </p>
        </div>
        <Button type="primary" icon={<RefreshCw size={14} />} loading={sync.isPending} disabled={!available} onClick={() => sync.mutate()}>
          同步百炼模型
        </Button>
      </div>
      {!available ? <Alert className="mt-4" type="warning" showIcon message="请先保存并测试百炼配置，再同步模型目录。" /> : null}
      {sync.error ? <Alert className="mt-4" type="error" showIcon message={sync.error.message} /> : null}
      {query.error ? <Alert className="mt-4" type="error" showIcon message={query.error.message} /> : null}
      <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-[color:var(--studio-text-muted)]">
        <Tag>共 {rows.length} 个</Tag>
        <Tag color="green">已启用 {enabledCount}</Tag>
        <Tag color="blue">已适配 {adaptedCount}</Tag>
        <Tag color={authCount ? "green" : "default"}>已授权 {authCount}</Tag>
        {query.data?.latest_sync?.fetched_at ? <span>同步于 {formatSyncTime(query.data.latest_sync.fetched_at)}</span> : null}
      </div>
      <Input.Search className="mt-4 max-w-[420px]" allowClear value={keyword} onChange={(event) => setKeyword(event.target.value)} placeholder="搜索模型 ID、名称或提供方" />
      <Table<DashScopeVideoModel>
        className="mt-4"
        rowKey="model"
        size="small"
        loading={query.isLoading}
        dataSource={filteredRows}
        scroll={{ x: 920 }}
        pagination={{ pageSize: 10, showSizeChanger: false, showTotal: (total) => `共 ${total} 个` }}
        columns={[
          {
            title: "模型",
            dataIndex: "model",
            width: 260,
            render: (value: string, row) => <div><div className="font-mono text-xs text-[color:var(--studio-text)]">{value}</div><div className="mt-0.5 flex flex-wrap items-center gap-1 text-xs text-[color:var(--studio-text-secondary)]"><span>{row.display_name || row.source?.name || row.source?.provider || ""}</span>{row.builtin ? <Tag color="purple">内置 · 不可动态切换</Tag> : row.template_known ? <Tag color="purple">已适配模板</Tag> : null}</div></div>,
          },
          {
            title: "能力",
            key: "capabilities",
            width: 150,
            render: (_, row) => <Space size={2} wrap>{statusTag(row)}{row.capabilities?.modes?.length ? row.capabilities.modes.slice(0, 3).map((mode) => <Tag key={mode} color="cyan">{mode}</Tag>) : null}</Space>,
          },
          {
            title: "授权",
            key: "authorization",
            width: 120,
            render: (_, row) => {
              const authorized = authState(row)
              return authorized === true ? <Tag color="green">已授权</Tag> : authorized === false ? <Tag color="red">无推理授权</Tag> : <Tag>授权未确认</Tag>
            },
          },
          {
            title: "官方价格",
            key: "prices",
            width: 250,
            render: (_, row) => {
              const lines = priceLines(row)
              const summary = priceText(row)
              const content = lines.length ? <div className="grid gap-1">{lines.map((line) => <div key={line}>{line}</div>)}</div> : null
              return content ? <Tooltip title={content} placement="topLeft"><span className="cursor-help text-xs leading-5 text-[color:var(--studio-text-secondary)]">{summary}</span></Tooltip> : <span className="text-xs leading-5 text-[color:var(--studio-text-secondary)]">{summary}</span>
            },
          },
          {
            title: "启用",
            key: "enabled",
            width: 88,
            render: (_, row) => {
              const enabled = Boolean(row.enabled)
              const canEnable = row.dynamic_toggle_allowed !== false && statusState(row) === "ready"
              return <Switch size="small" checked={enabled} disabled={Boolean(row.builtin) || (!enabled && !canEnable) || toggle.isPending} onChange={(next) => toggle.mutate({ model: row.model, enabled: next })} />
            },
          },
        ]}
      />
    </section>
  )
}
