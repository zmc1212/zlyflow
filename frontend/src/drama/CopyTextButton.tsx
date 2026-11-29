import { useState } from 'react'
import type { ReactNode } from 'react'
import { Button, Tooltip, message } from 'antd'
import { Check, Copy } from 'lucide-react'
import { copyText } from './clipboard'

/** One-click copy for a title or a block of text, shared by the project card and
 *  the Douyin collection dialog.  Keeps a short check mark after success. */
export default function CopyTextButton({ text, label, success, className = '', type = 'text', size = 'small', children }: {
  text: string
  label: string
  success?: string
  className?: string
  type?: 'text' | 'default' | 'primary'
  size?: 'small' | 'middle'
  children?: ReactNode
}) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    const ok = await copyText(text)
    if (!ok) {
      message.error(`无法复制${label}，请手动选择文本复制`)
      return
    }
    setCopied(true)
    message.success(success || `已复制${label}`)
    window.setTimeout(() => setCopied(false), 1600)
  }
  return <Tooltip title={children ? '' : `复制${label}`}>
    <Button type={type} size={size} className={className} aria-label={`复制${label}`}
      icon={copied ? <Check size={13} /> : <Copy size={13} />}
      onClick={event => { event.stopPropagation(); void copy() }}>{children}</Button>
  </Tooltip>
}
