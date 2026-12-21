import { isValidElement, memo, useEffect, useState, type ReactNode } from "react"
import Markdown from "react-markdown"
import remarkGfm from "remark-gfm"
import remarkMath from "remark-math"
import rehypeKatex from "rehype-katex"
import rehypeHighlight from "rehype-highlight"
import { Check, Copy } from "lucide-react"
import "katex/dist/katex.min.css"
import { TableBlock } from "../chat/table-block"

function textOf(node: ReactNode): string {
  if (node === null || node === undefined || typeof node === "boolean") return ""
  if (typeof node === "string" || typeof node === "number") return String(node)
  if (Array.isArray(node)) return node.map(textOf).join("")
  if (isValidElement(node)) return textOf((node.props as { children?: ReactNode }).children)
  return ""
}

function languageOf(node: ReactNode): string {
  if (!isValidElement(node)) return ""
  const className = String((node.props as { className?: string }).className || "")
  const match = /language-([\w-]+)/.exec(className)
  return match ? match[1] : ""
}

function CopyButton({ text, label = "复制" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  const copy = () => {
    if (!text) return
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    }).catch(() => {})
  }
  return <button type="button" onClick={copy} aria-label={copied ? "已复制" : label}>
    {copied ? <Check size={12} /> : <Copy size={12} />}
    {copied ? "已复制" : label}
  </button>
}

function MermaidBlock({ code }: { code: string }) {
  const [svg, setSvg] = useState("")
  const [failed, setFailed] = useState(false)
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme || "dark")
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(document.documentElement.dataset.theme || "dark"))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] })
    return () => observer.disconnect()
  }, [])
  useEffect(() => {
    let active = true
    setFailed(false)
    setSvg("")
    import("mermaid").then(async ({ default: mermaid }) => {
      mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        theme: theme === "light" ? "neutral" : "dark",
        fontFamily: "inherit",
      })
      try {
        const suffix = typeof crypto.randomUUID === "function"
          ? crypto.randomUUID().replace(/-/g, "")
          : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`
        const rendered = await mermaid.render(`mermaid-${suffix}`, code)
        if (active) setSvg(rendered.svg)
      } catch {
        if (active) setFailed(true)
      }
    }).catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [code, theme])
  return <div className="workspace-mermaid-block">
    <div className="workspace-code-head"><span>mermaid</span><CopyButton text={code} /></div>
    {failed
      ? <div className="workspace-mermaid-error">图表渲染失败，已保留源码。<pre>{code}</pre></div>
      : <div className="workspace-mermaid" dangerouslySetInnerHTML={{ __html: svg }} />}
  </div>
}

function CodeBlock({ node, children, ...props }: any) {
  const text = textOf(children)
  const language = languageOf(children)
  if (language === "mermaid") return <MermaidBlock code={text} />
  return <div className="workspace-code-block">
    <div className="workspace-code-head">
      <span>{language || "code"}</span>
      <CopyButton text={text} />
    </div>
    <pre {...props}>{children}</pre>
  </div>
}

function ExternalLink({ node, href, children, ...props }: any) {
  const external = typeof href === "string" && /^https?:\/\//i.test(href)
  return <a
    {...props}
    href={href}
    {...(external ? { target: "_blank", rel: "noreferrer noopener" } : {})}
  >{children}</a>
}

function SafeImage({ node, src, alt, title, ...props }: any) {
  if (typeof src !== "string" || !/^https:\/\//i.test(src)) {
    return <span className="workspace-markdown-image-fallback">{alt || "图片"}</span>
  }
  return <img
    {...props}
    src={src}
    alt={alt || ""}
    title={title}
    loading="lazy"
    referrerPolicy="no-referrer"
  />
}

const BASE_COMPONENTS = { pre: CodeBlock, a: ExternalLink, img: SafeImage }

function MarkdownBody({ text, withTableCards = false }: { text: string; withTableCards?: boolean }) {
  const components = withTableCards
    ? { ...BASE_COMPONENTS, table: ({ node, children }: any) => <TableBlock source={text} node={node} renderPreview={(raw) => <MarkdownBody text={raw} />}>{children}</TableBlock> }
    : BASE_COMPONENTS
  return <Markdown
    remarkPlugins={[remarkGfm, remarkMath]}
    rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }], [rehypeHighlight, { detect: false, ignoreMissing: true }]]}
    skipHtml
    components={components}
  >{text}</Markdown>
}

function MarkdownContent({ text }: { text: string }) {
  // 表格升级为卡片（复制 Markdown / 下载 CSV / 全屏），与画布助手同一件成品。
  return <MarkdownBody text={text} withTableCards />
}

// 流式输出时父组件会高频更新；历史消息正文不变，跳过它们的 Markdown 重新解析与高亮。
export default memo(MarkdownContent)