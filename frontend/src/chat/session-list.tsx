import { useMemo } from "react"
import "./session-list.css"

/**
 * 会话列表：三处对话（创作空间 / 导演台助手 / 画布助手）共用的时间格式、
 * 排序与下拉条目。创作空间侧栏保留自己的行结构（图标、更多菜单、选中态），
 * 但时间文案与排序走同一套，避免三处各写一份「刚刚 / N 分钟前」。
 */

/** 相对时间：刚刚 / N 分钟前 / N 小时前 / MM/DD。非法输入返回空串。 */
export function formatSessionTime(value: string | null | undefined): string {
  if (!value) return ""
  const time = new Date(value).getTime()
  if (!Number.isFinite(time)) return ""
  const diff = Date.now() - time
  if (diff < 60_000) return "刚刚"
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
  return new Date(value).toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" })
}

type Sortable = { updated_at?: string | null }

/** 按最近更新倒序；时间缺失或非法时排到末尾，不抛错。 */
export function sortSessionsByUpdated<T extends Sortable>(sessions: readonly T[]): T[] {
  const stamp = (item: T) => {
    const time = new Date(item.updated_at || "").getTime()
    return Number.isFinite(time) ? time : 0
  }
  return [...sessions].sort((left, right) => stamp(right) - stamp(left))
}

/** 下拉里的会话条目：标题 + 一行小字（工程归属 / 最近更新）。 */
export function SessionMenuItem({ title, subtitle, active }: {
  title: string
  subtitle?: string
  active?: boolean
}) {
  return <span className="chat-session-item" data-active={active ? "true" : undefined}>
    <strong title={title}>{title}</strong>
    {subtitle ? <small>{subtitle}</small> : null}
  </span>
}

/** 把会话数组映射成 antd menu.items，排序与空态集中在这里。 */
export function buildSessionMenuItems<T extends { id: string; title: string; updated_at?: string | null }>(
  sessions: readonly T[],
  describe: (session: T) => string,
  emptyLabel: string,
) {
  const sorted = sortSessionsByUpdated(sessions)
  if (!sorted.length) return [{ key: "empty", label: emptyLabel, disabled: true }]
  return sorted.map((session) => ({
    key: session.id,
    label: <SessionMenuItem title={session.title} subtitle={describe(session)} />,
  }))
}

/** 供页面复用的稳定顺序（避免每次渲染重排）。 */
export function useSortedSessions<T extends Sortable>(sessions: readonly T[]): T[] {
  return useMemo(() => sortSessionsByUpdated(sessions), [sessions])
}