import type { ReactNode } from "react"

/**
 * 消息脚注：时间、用量/元信息与操作组。三处对话共用同一结构，
 * 外观差异只通过 class 传入（`workspace-message-foot` / `chat-message-foot`），
 * 保证 P1 抽取时 DOM 与原来逐字节一致。
 */
export function MessageFoot({ className, time, dateTime, meta, actions, actionsClassName }: {
  className: string
  /** 空串不渲染 `<time>`；调用方自行决定是「总是显示」还是「有时显示」。 */
  time: string
  dateTime?: string
  meta?: ReactNode
  actions?: ReactNode
  actionsClassName?: string
}) {
  return <footer className={className}>
    {time ? <time dateTime={dateTime}>{time}</time> : null}
    {meta}
    {actions ? <span className={actionsClassName}>{actions}</span> : null}
  </footer>
}