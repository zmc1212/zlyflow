import { formatCny } from "../credits/credits"
import { cacheHitRate, type SessionUsageTotals } from "./usage"
import "./usage-stats.css"

/**
 * 会话用量卡：累计回复轮数、模型请求次数、tokens、缓存命中、积分与费用。
 * 创作空间与画布助手共用（导演台后续可直接接）。颜色走 --director-* → --studio-* 降级链。
 */
export function UsageStatsCard({ usage }: { usage: SessionUsageTotals }) {
  const cacheRatio = cacheHitRate(usage)
  return <div className="chat-usage-stats">
    <strong>会话用量</strong>
    <p>累计 {usage.replies} 轮回复 · {usage.requests} 次模型请求</p>
    <div className="chat-usage-row">
      <span>输入 tokens</span>
      <b>
        {usage.prompt_tokens.toLocaleString("zh-CN")}
        {cacheRatio !== null && usage.cached_tokens > 0 && <small>缓存 {usage.cached_tokens.toLocaleString("zh-CN")} · {cacheRatio}%</small>}
      </b>
    </div>
    <div className="chat-usage-row"><span>输出 tokens</span><b>{usage.completion_tokens.toLocaleString("zh-CN")}</b></div>
    <div className="chat-usage-row"><span>合计 tokens</span><b>{usage.total_tokens.toLocaleString("zh-CN")}</b></div>
    {usage.unit_credits !== null && <div className="chat-usage-row"><span>平台积分</span><b>{usage.unit_credits.toLocaleString("zh-CN")} 积分</b></div>}
    {usage.cost_cny !== null && <div className="chat-usage-row">
      <span>费用</span>
      <b>{usage.cost_basis === "actual" ? formatCny(usage.cost_cny) : `≈${formatCny(usage.cost_cny)}（${usage.cost_basis === "mixed" ? "含估算" : "估算"}）`}</b>
    </div>}
    <p>单轮明细见各条回复底部的用量行。</p>
  </div>
}