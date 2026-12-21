import { useMemo, useState, type ReactNode } from "react"
import { Button, Modal, Tooltip } from "antd"
import { Check, Copy, Download, Maximize2 } from "lucide-react"
import { copyPlainText, downloadTextFile, markdownTableToCsv } from "../canvas/assistant/message-actions"
import "./table-block.css"

/**
 * Markdown 表格卡片：inset 底 + 悬浮出现「复制 Markdown / 下载 CSV / 全屏」工具条。
 * 创作空间与画布助手共用；样式用 `--director-*` → `--studio-*` 的降级链，两处宿主都能取到值。
 *
 * 原始表格源码从 react-markdown 的 hast 节点 position 偏移量截取，因此凡是传了
 * `node.position` 的渲染器都能直接用。
 */

export type MarkdownPosition = {
  position?: { start?: { offset?: number | null }; end?: { offset?: number | null } } | null
}

export function TableBlock({ source, node, children, renderPreview, popupClassName }: {
  /** 整段消息 Markdown（用于按偏移量截取本表格源码）。 */
  source: string
  node?: MarkdownPosition
  children?: ReactNode
  /** 全屏预览时如何渲染这段表格源码；不传则按纯文本 Markdown 渲染。 */
  renderPreview?: (raw: string) => ReactNode
  /** 弹层需要跟随宿主 token 作用域时传入（如导演台的 `director-assistant-tooltip`）。 */
  popupClassName?: string
}) {
  const [previewing, setPreviewing] = useState(false)
  const [copied, setCopied] = useState(false)
  const raw = useMemo(() => {
    const start = node?.position?.start?.offset
    const end = node?.position?.end?.offset
    if (typeof start !== "number" || typeof end !== "number") return null
    const slice = source.slice(start, end)
    return slice.includes("|") ? slice : null
  }, [source, node])

  const tooltipProps = popupClassName ? { classNames: { root: popupClassName } } : {}

  async function copyTable() {
    if (!raw) return
    if (await copyPlainText(raw)) {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    }
  }

  function downloadCsv() {
    if (!raw) return
    // \uFEFF BOM 让 Excel 直接双击打开时正确识别中文。
    downloadTextFile("表格.csv", `\uFEFF${markdownTableToCsv(raw)}`, "text/csv;charset=utf-8")
  }

  return <div className="chat-table-block">
    <div className="chat-table-toolbar" role="toolbar" aria-label="表格操作">
      <Tooltip {...tooltipProps} title={copied ? "已复制" : "复制表格 Markdown"}>
        <Button type="text" size="small" aria-label="复制表格" disabled={!raw} icon={copied ? <Check size={13} /> : <Copy size={13} />} onClick={() => void copyTable()} />
      </Tooltip>
      <Tooltip {...tooltipProps} title="下载 CSV">
        <Button type="text" size="small" aria-label="下载表格 CSV" disabled={!raw} icon={<Download size={13} />} onClick={downloadCsv} />
      </Tooltip>
      <Tooltip {...tooltipProps} title="全屏查看">
        <Button type="text" size="small" aria-label="全屏查看表格" disabled={!raw} icon={<Maximize2 size={13} />} onClick={() => setPreviewing(true)} />
      </Tooltip>
    </div>
    <table>{children}</table>
    <Modal title="表格预览" open={previewing} onCancel={() => setPreviewing(false)} footer={null} width={760} centered zIndex={1200}
      className="chat-table-modal" styles={{ body: { maxHeight: "calc(100vh - 160px)", overflowY: "auto" } }}>
      {raw ? <div className="chat-table-preview">{renderPreview ? renderPreview(raw) : <pre>{raw}</pre>}</div> : null}
    </Modal>
  </div>
}