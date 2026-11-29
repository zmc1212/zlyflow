import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Alert,
  AutoComplete,
  Button,
  Collapse,
  Divider,
  InputNumber,
  Space,
  Switch,
  Table,
  Tag,
  message,
} from "antd"
import type { TableColumnsType } from "antd"
import { Activity, Gauge, Plus, RefreshCw, Save, Settings2 } from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { ApiRequestError, apiErrorMessage, jsonMutation, requestJson } from "../api"

type PoolKind = "video" | "llm"

type ProviderLimitPool = {
  pool: string
  kind: PoolKind
  label: string
  models: string[]
}

type ProviderLimitPolicy = {
  pool: string
  kind: PoolKind
  model: string
  enabled: boolean
  submit_rpm: number | null
  submit_rps: number | null
  max_inflight: number | null
  poll_rps: number | null
  poll_interval_seconds: number | null
  rpm: number | null
  tpm: number | null
  max_concurrency: number | null
  updated_at: string | null
}

type ProviderLimitRuntime = {
  pool: string
  kind: PoolKind
  model: string
  waiting: number
  inflight: number
  rpm: number
  poll_rps: number
  tpm: number
  upstream_429: number
  local_limited: number
  p95_wait_seconds: number | null
  success_rate: number | null
}

type ProviderLimitsResponse = {
  pools: ProviderLimitPool[]
  policies: ProviderLimitPolicy[]
  runtime: ProviderLimitRuntime[]
}

type PolicyDraft = ProviderLimitPolicy & {
  rowKey: string
}

type VideoLimitField = "submit_rpm" | "submit_rps" | "max_inflight" | "poll_rps" | "poll_interval_seconds"
type LlmLimitField = "rpm" | "tpm" | "max_concurrency"

const LIMITS_ENDPOINT = "/api/admin/providers/limits"
let newRuleCounter = 0

function policyKey(pool: string, kind: PoolKind, model: string) {
  return `${kind}:${pool}::${model || "__pool__"}`
}

function newRuleKey(pool: string, kind: PoolKind) {
  newRuleCounter += 1
  return `new:${kind}:${pool}:${newRuleCounter}`
}

function displayNumber(value: number | null | undefined, suffix = "") {
  if (value === null || value === undefined) return "—"
  return `${value}${suffix}`
}

function displayPercent(value: number | null | undefined) {
  if (value === null || value === undefined) return "—"
  return `${value.toFixed(1)}%`
}

function displayUpdatedAt(value: string | null) {
  if (!value) return "尚未保存"
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false })
}

function emptyPolicy(pool: ProviderLimitPool): ProviderLimitPolicy {
  return {
    pool: pool.pool,
    kind: pool.kind,
    model: "",
    enabled: false,
    submit_rpm: null,
    submit_rps: null,
    max_inflight: null,
    poll_rps: null,
    poll_interval_seconds: null,
    rpm: null,
    tpm: null,
    max_concurrency: null,
    updated_at: null,
  }
}

function draftFromPolicy(policy: ProviderLimitPolicy): PolicyDraft {
  return { ...policy, rowKey: policyKey(policy.pool, policy.kind, policy.model) }
}

function rowsFromResponse(data: ProviderLimitsResponse) {
  const rows: ProviderLimitPolicy[] = [...data.policies]
  for (const pool of data.pools) {
    if (!data.policies.some((policy) => policy.pool === pool.pool && policy.kind === pool.kind && policy.model === "")) {
      rows.push(emptyPolicy(pool))
    }
  }
  return rows
}

function policyPayload(draft: PolicyDraft) {
  const base = {
    pool: draft.pool,
    kind: draft.kind,
    model: draft.model.trim(),
    enabled: draft.enabled,
  }
  if (draft.kind === "video") {
    return {
      ...base,
      submit_rpm: draft.submit_rpm,
      submit_rps: draft.submit_rps,
      max_inflight: draft.max_inflight,
      poll_rps: draft.poll_rps,
      poll_interval_seconds: draft.poll_interval_seconds,
    }
  }
  return {
    ...base,
    rpm: draft.rpm,
    tpm: draft.tpm,
    max_concurrency: draft.max_concurrency,
  }
}

function metricFieldLabel(field: VideoLimitField | LlmLimitField) {
  const labels: Record<VideoLimitField | LlmLimitField, string> = {
    submit_rpm: "提交 RPM",
    submit_rps: "提交 RPS",
    max_inflight: "最大在途任务",
    poll_rps: "轮询 RPS",
    poll_interval_seconds: "轮询间隔",
    rpm: "RPM",
    tpm: "TPM",
    max_concurrency: "最大并发",
  }
  return labels[field]
}

function metricFieldUnit(field: VideoLimitField | LlmLimitField) {
  const units: Record<VideoLimitField | LlmLimitField, string> = {
    submit_rpm: "请求/分钟",
    submit_rps: "请求/秒",
    max_inflight: "任务",
    poll_rps: "请求/秒",
    poll_interval_seconds: "秒",
    rpm: "请求/分钟",
    tpm: "Token/分钟",
    max_concurrency: "请求",
  }
  return units[field]
}

function NumberLimitInput({
  field,
  value,
  onChange,
}: {
  field: VideoLimitField | LlmLimitField
  value: number | null
  onChange: (value: number | null) => void
}) {
  return (
    <label className="block min-w-0">
      <span className="mb-1 flex items-baseline justify-between gap-2 text-[11px] font-medium text-[var(--studio-text-secondary)]">
        <span>{metricFieldLabel(field)}</span>
        <span className="font-normal text-[var(--studio-text-muted)]">{metricFieldUnit(field)}</span>
      </span>
      <InputNumber
        className="w-full"
        min={1}
        precision={0}
        value={value ?? undefined}
        placeholder="未设置"
        onChange={(next) => onChange(typeof next === "number" && Number.isFinite(next) ? next : null)}
        aria-label={metricFieldLabel(field)}
      />
    </label>
  )
}

function policyFields(kind: PoolKind): Array<VideoLimitField | LlmLimitField> {
  return kind === "video"
    ? ["submit_rpm", "submit_rps", "max_inflight", "poll_rps", "poll_interval_seconds"]
    : ["rpm", "tpm", "max_concurrency"]
}

function kindLabel(kind: PoolKind) {
  return kind === "video" ? "视频" : "LLM"
}

function poolHeadingLabel(pool: ProviderLimitPool) {
  return `${pool.label} · ${kindLabel(pool.kind)}`
}

const runtimeColumns: TableColumnsType<ProviderLimitRuntime> = [
  {
    title: "模型",
    dataIndex: "model",
    key: "model",
    render: (value: string) => <span className="font-mono text-xs">{value || "全池"}</span>,
  },
  { title: "排队", dataIndex: "waiting", key: "waiting", align: "right" },
  { title: "在途", dataIndex: "inflight", key: "inflight", align: "right" },
  { title: "RPM", dataIndex: "rpm", key: "rpm", align: "right" },
  { title: "轮询 RPS", dataIndex: "poll_rps", key: "poll_rps", align: "right" },
  { title: "TPM", dataIndex: "tpm", key: "tpm", align: "right" },
  { title: "上游 429", dataIndex: "upstream_429", key: "upstream_429", align: "right" },
  { title: "本地限流", dataIndex: "local_limited", key: "local_limited", align: "right" },
  {
    title: "P95 等待",
    dataIndex: "p95_wait_seconds",
    key: "p95_wait_seconds",
    align: "right",
    render: (value: number | null) => displayNumber(value, value === null ? "" : " 秒"),
  },
  {
    title: "成功率",
    dataIndex: "success_rate",
    key: "success_rate",
    align: "right",
    render: (value: number | null) => displayPercent(value),
  },
]

function PolicyRow({
  pool,
  draft,
  saving,
  onChange,
  onSave,
  onRemove,
}: {
  pool: ProviderLimitPool
  draft: PolicyDraft
  saving: boolean
  onChange: (patch: Partial<PolicyDraft>) => void
  onSave: () => void
  onRemove: () => void
}) {
  const fields = policyFields(pool.kind)
  const modelOptions = pool.models.map((model) => ({ value: model, label: model }))
  const isNewModelRule = draft.rowKey.startsWith("new:")

  return (
    <div className="rounded-xl border border-[var(--studio-border)] bg-[var(--studio-surface-raised)] p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          {isNewModelRule ? (
            <AutoComplete
              className="w-full max-w-[420px]"
              value={draft.model}
              options={modelOptions}
              onChange={(value) => onChange({ model: value })}
              placeholder="从模型目录选择或输入模型 ID"
              filterOption={(input, option) => String(option?.value ?? "").toLowerCase().includes(input.toLowerCase())}
              allowClear
              aria-label={`${poolHeadingLabel(pool)} 模型规则`}
            />
          ) : (
            <div className="flex items-center gap-2">
              <Tag color="blue" className="!m-0">{draft.model ? "模型规则" : "全池规则"}</Tag>
              {draft.model ? <code className="break-all text-xs text-[var(--studio-text)]">{draft.model}</code> : null}
            </div>
          )}
          <p className="mt-1.5 text-[11px] text-[var(--studio-text-muted)]">
            {isNewModelRule ? "填写模型 ID 后即可保存。" : displayUpdatedAt(draft.updated_at)}
          </p>
        </div>
        <Space size={8}>
          <span className="text-xs font-medium text-[var(--studio-text-secondary)]">{draft.enabled ? "已启用" : "已停用"}</span>
          <Switch checked={draft.enabled} onChange={(checked) => onChange({ enabled: checked })} aria-label={`${poolHeadingLabel(pool)} ${draft.model || "全池"} 规则开关`} />
          <Button
            type="primary"
            size="small"
            icon={<Save size={13} />}
            loading={saving}
            disabled={isNewModelRule && !draft.model.trim()}
            onClick={onSave}
          >
            保存规则
          </Button>
          {isNewModelRule ? <Button size="small" onClick={onRemove}>移除</Button> : null}
        </Space>
      </div>

      <div className={`mt-4 grid gap-3 ${fields.length >= 5 ? "md:grid-cols-3 xl:grid-cols-5" : "md:grid-cols-3"}`}>
        {fields.map((field) => (
          <NumberLimitInput
            key={field}
            field={field}
            value={draft[field] as number | null}
            onChange={(value) => onChange({ [field]: value } as Partial<PolicyDraft>)}
          />
        ))}
      </div>
    </div>
  )
}

function PoolCard({
  pool,
  rows,
  runtime,
  savingKey,
  onAddModel,
  onChange,
  onSave,
  onRemove,
}: {
  pool: ProviderLimitPool
  rows: PolicyDraft[]
  runtime: ProviderLimitRuntime[]
  savingKey?: string
  onAddModel: () => void
  onChange: (rowKey: string, patch: Partial<PolicyDraft>) => void
  onSave: (draft: PolicyDraft) => void
  onRemove: (rowKey: string) => void
}) {
  const poolKey = `${pool.kind}:${pool.pool}`
  const poolTitle = poolHeadingLabel(pool)
  const [expanded, setExpanded] = useState(pool.pool === "dashscope")

  return (
    <section className="overflow-hidden rounded-2xl border border-[var(--studio-border)] bg-[var(--studio-surface)] shadow-sm">
      <Collapse
        bordered={false}
        activeKey={expanded ? [poolKey] : []}
        onChange={(key) => setExpanded(key.length > 0)}
        className="provider-limits-collapse !bg-transparent"
        items={[{
          key: poolKey,
          label: (
            <div className="flex min-w-0 items-center gap-3 py-1">
              <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-[var(--studio-primary-soft)] text-[var(--studio-accent-text)]">
                {pool.kind === "video" ? <Activity size={18} /> : <Gauge size={18} />}
              </span>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-semibold text-[var(--studio-text)]">{poolTitle}</h2>
                  <Tag color={pool.kind === "video" ? "cyan" : "purple"} className="!m-0">{pool.kind === "video" ? "视频池" : "LLM 池"}</Tag>
                </div>
                <p className="mt-1 text-[11px] font-normal text-[var(--studio-text-muted)]">池标识 <code className="rounded bg-[var(--studio-hover)] px-1">{pool.pool}</code> · {pool.models.length ? `${pool.models.length} 个已知模型` : "模型目录未提供，可手动输入模型 ID"}</p>
              </div>
            </div>
          ),
          extra: (
            <span onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
              <Button size="small" icon={<Plus size={14} />} onClick={() => { setExpanded(true); onAddModel() }}>
                添加模型规则
              </Button>
            </span>
          ),
          children: (
            <div className="px-1 pb-1 pt-2">
              <p className="mb-4 text-xs leading-5 text-[var(--studio-text-muted)]">
                模型规则用于更细粒度控制，并与全池上限同时生效；添加模型规则不会自动放大该供应商池的总配额。
              </p>
              <div className="space-y-3">
                {rows.map((draft) => (
                  <PolicyRow
                    key={draft.rowKey}
                    pool={pool}
                    draft={draft}
                    saving={savingKey === draft.rowKey}
                    onChange={(patch) => onChange(draft.rowKey, patch)}
                    onSave={() => onSave(draft)}
                    onRemove={() => onRemove(draft.rowKey)}
                  />
                ))}
              </div>

              <Divider className="!my-5" />
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2 text-xs font-semibold text-[var(--studio-text)]">
                  <Settings2 size={14} className="text-[var(--studio-accent-text)]" />
                  运行中的队列与限流指标
                </div>
                <span className="text-[11px] text-[var(--studio-text-muted)]">RPM / TPM 统计最近 60 秒，轮询 RPS 统计最近 1 秒，429、本地限流、P95 等待和成功率统计最近 15 分钟</span>
              </div>
              <div className="mt-3 overflow-hidden rounded-xl border border-[var(--studio-border)]">
                <Table
                  size="small"
                  columns={runtimeColumns}
                  dataSource={runtime}
                  rowKey={(row) => `${row.kind}:${row.pool}:${row.model || "__pool__"}`}
                  pagination={false}
                  scroll={{ x: 980 }}
                  locale={{ emptyText: "暂无运行指标，任务开始后会显示队列和限流数据" }}
                />
              </div>
            </div>
          ),
        }]}
      />
    </section>
  )
}

export default function ProviderLimitsSettings({ csrfToken }: { csrfToken: string }) {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ["provider-limits"],
    queryFn: () => requestJson<ProviderLimitsResponse>(LIMITS_ENDPOINT),
    staleTime: 10_000,
  })
  const [drafts, setDrafts] = useState<Record<string, PolicyDraft>>({})
  const dirtyKeys = useRef(new Set<string>())

  useEffect(() => {
    if (!query.data) return
    const serverRows = rowsFromResponse(query.data)
    setDrafts((previous) => {
      const next = { ...previous }
      for (const row of serverRows) {
        const rowKey = policyKey(row.pool, row.kind, row.model)
        if (!dirtyKeys.current.has(rowKey)) {
          next[rowKey] = draftFromPolicy(row)
        }
      }
      return next
    })
  }, [query.data])

  const updateDraft = (rowKey: string, patch: Partial<PolicyDraft>) => {
    dirtyKeys.current.add(rowKey)
    setDrafts((previous) => ({
      ...previous,
      [rowKey]: { ...previous[rowKey], ...patch },
    }))
  }

  const addModelOverride = (pool: ProviderLimitPool) => {
    const rowKey = newRuleKey(pool.pool, pool.kind)
    dirtyKeys.current.add(rowKey)
    setDrafts((previous) => ({ ...previous, [rowKey]: { ...emptyPolicy(pool), rowKey } }))
  }

  const removeDraft = (rowKey: string) => {
    dirtyKeys.current.delete(rowKey)
    setDrafts((previous) => {
      const next = { ...previous }
      delete next[rowKey]
      return next
    })
  }

  const saveMutation = useMutation({
    mutationFn: (draft: PolicyDraft) => {
      if (draft.rowKey.startsWith("new:")) {
        const model = draft.model.trim()
        if (!model) throw new Error("请先选择或输入模型 ID")
        if (query.data?.policies.some((rule) => rule.pool === draft.pool && rule.kind === draft.kind && rule.model === model)) {
          throw new Error("此模型已有规则，请在已有规则中编辑")
        }
      }
      return requestJson<ProviderLimitsResponse>(LIMITS_ENDPOINT, jsonMutation(csrfToken, policyPayload(draft), "PATCH"))
    },
    onSuccess: (data, draft) => {
      const savedPolicy = data.policies.find((policy) => policyKey(policy.pool, policy.kind, policy.model) === policyKey(draft.pool, draft.kind, draft.model.trim()))
      const savedKey = savedPolicy ? policyKey(savedPolicy.pool, savedPolicy.kind, savedPolicy.model) : draft.rowKey
      dirtyKeys.current.delete(draft.rowKey)
      dirtyKeys.current.delete(savedKey)
      setDrafts((previous) => {
        const next = { ...previous }
        if (savedKey !== draft.rowKey) delete next[draft.rowKey]
        next[savedKey] = savedPolicy ? draftFromPolicy(savedPolicy) : { ...draft, model: draft.model.trim(), rowKey: savedKey }
        return next
      })
      queryClient.setQueryData(["provider-limits"], data)
      message.success(`已保存「${draft.model.trim() || "全池"}」限流规则`)
    },
  })

  const pools = useMemo(() => [...(query.data?.pools ?? [])].sort(
    (left, right) => Number(right.pool === "dashscope") - Number(left.pool === "dashscope"),
  ), [query.data?.pools])
  const rowsByPool = useMemo(() => {
    const map = new Map<string, PolicyDraft[]>()
    for (const pool of pools) map.set(`${pool.kind}:${pool.pool}`, [])
    for (const draft of Object.values(drafts)) {
      const key = `${draft.kind}:${draft.pool}`
      if (!map.has(key)) map.set(key, [])
      map.get(key)?.push(draft)
    }
    for (const rows of map.values()) rows.sort((left, right) => Number(Boolean(left.model)) - Number(Boolean(right.model)) || left.model.localeCompare(right.model))
    return map
  }, [drafts, pools])

  const runtimeByPool = useMemo(() => {
    const map = new Map<string, ProviderLimitRuntime[]>()
    for (const row of query.data?.runtime ?? []) {
      const key = `${row.kind}:${row.pool}`
      const current = map.get(key) ?? []
      current.push(row)
      map.set(key, current)
    }
    return map
  }, [query.data?.runtime])

  const error = query.error ?? saveMutation.error
  const savingKey = saveMutation.isPending ? saveMutation.variables?.rowKey : undefined

  return (
    <main className="studio-admin-panel max-w-[1440px] px-5 py-6 lg:px-8">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-[var(--studio-border)] pb-5">
        <div className="flex items-start gap-3">
          <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-[var(--studio-primary-soft)] text-[var(--studio-accent-text)]">
            <Gauge size={22} />
          </span>
          <div>
            <h1 className="text-base font-semibold text-[var(--studio-text)]">供应商限流与并发</h1>
            <p className="mt-1 max-w-[760px] text-xs leading-5 text-[var(--studio-text-secondary)]">
              按供应商和模型设置视频与 LLM 配额，保存后即时生效。
            </p>
          </div>
        </div>
        <Button icon={<RefreshCw size={14} />} loading={query.isFetching} onClick={() => void query.refetch()}>
          刷新配置与运行状态
        </Button>
      </div>

      <Alert
        className="mt-5"
        type="info"
        showIcon
        message="RPM 不等于并发数"
        description="视频的提交频率、最大在途数和轮询频率独立计算。LLM 还受 TPM 约束。配额未知时可从较低上限起步，观察运行指标后再调整。"
      />

      {error ? <Alert className="mt-4" type="error" showIcon message={error instanceof ApiRequestError ? apiErrorMessage(error.body, error.message) : error.message} /> : null}
      {query.isLoading ? <p className="mt-8 text-sm text-[var(--studio-text-muted)]">正在读取供应商限流配置…</p> : null}
      {!query.isLoading && pools.length === 0 ? <p className="mt-8 text-sm text-[var(--studio-text-muted)]">当前没有可配置的供应商池。</p> : null}

      <div className="mt-6 space-y-6">
        {pools.map((pool) => {
          const key = `${pool.kind}:${pool.pool}`
          return (
            <PoolCard
              key={key}
              pool={pool}
              rows={rowsByPool.get(key) ?? []}
              runtime={runtimeByPool.get(key) ?? []}
              savingKey={savingKey}
              onAddModel={() => addModelOverride(pool)}
              onChange={updateDraft}
              onSave={(draft) => saveMutation.mutate(draft)}
              onRemove={removeDraft}
            />
          )
        })}
      </div>
    </main>
  )
}
