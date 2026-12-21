import { FileText, Paperclip, X } from "lucide-react"
import "./attachments.css"

/**
 * 对话附件：待发送条、消息内附件卡、工具栏按钮。三处对话共用。
 * 文本类显示文件名与大小，图片显示缩略图；服务端的图片描述在消息里以文字块呈现。
 */

export type ChatAttachment = {
  id: string
  name: string
  size: number
  kind: string
  preview?: string
  url: string
}

export function formatFileSize(size: number): string {
  const value = Number(size) || 0
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

/** 待发送的附件条（输入卡上方）。 */
export function AttachmentRail({ items, onRemove }: {
  items: ChatAttachment[]
  onRemove: (id: string) => void
}) {
  if (!items.length) return null
  return <div className="chat-attach-rail">
    {items.map((item) => <span className="chat-attach-chip" key={item.id}>
      {item.kind === "image"
        ? <img src={item.url} alt={item.name} className="chat-attach-chip-thumb" />
        : <Paperclip size={13} />}
      <span className="chat-attach-chip-name" title={item.name}>{item.name}</span>
      <small>{formatFileSize(item.size)}</small>
      <button type="button" aria-label={`移除附件 ${item.name}`} onClick={() => onRemove(item.id)}>
        <X size={12} />
      </button>
    </span>)}
  </div>
}

/** 消息内的附件卡；图片给缩略图，文本类给文件名与字数。 */
export function AttachmentCard({ attachment }: { attachment: ChatAttachment }) {
  const isImage = attachment.kind === "image"
  return <a
    className="chat-attach-card"
    href={attachment.url}
    target="_blank"
    rel="noreferrer"
    title={attachment.name}
  >
    {isImage
      ? <img src={attachment.url} alt={attachment.name} className="chat-attach-card-thumb" />
      : <span className="chat-attach-card-icon"><FileText size={15} /></span>}
    <span className="chat-attach-card-body">
      <strong>{attachment.name}</strong>
      <small>{isImage ? "图片" : "文本"} · {formatFileSize(attachment.size)}</small>
    </span>
  </a>
}