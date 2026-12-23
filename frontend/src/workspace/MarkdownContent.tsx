import { createContext, isValidElement, memo, useContext, useEffect, useState, type ReactNode } from "react"
import Markdown from "react-markdown"
import remarkGfm from "remark-gfm"
import remarkMath from "remark-math"
import rehypeKatex from "rehype-katex"
import rehypeHighlight from "rehype-highlight"
import { Check, Copy, Download, FileText } from "lucide-react"
import "katex/dist/katex.min.css"
import { formatFileSize } from "../chat/attachments"
import { downloadTextFile } from "../chat/clipboard"
import { TableBlock } from "../chat/table-block"

const MarkdownSourceContext = createContext("")

const CODE_LANGUAGES: Record<string, { ext: string; mime: string }> = {
  csv: { ext: "csv", mime: "text/csv;charset=utf-8" },
  tsv: { ext: "tsv", mime: "text/tab-separated-values;charset=utf-8" },
  json: { ext: "json", mime: "application/json;charset=utf-8" },
  jsonl: { ext: "jsonl", mime: "application/x-ndjson;charset=utf-8" },
  markdown: { ext: "md", mime: "text/markdown;charset=utf-8" },
  md: { ext: "md", mime: "text/markdown;charset=utf-8" },
  html: { ext: "html", mime: "text/html;charset=utf-8" },
  xml: { ext: "xml", mime: "application/xml;charset=utf-8" },
  owl: { ext: "owl", mime: "application/rdf+xml;charset=utf-8" },
  yaml: { ext: "yaml", mime: "text/yaml;charset=utf-8" },
  yml: { ext: "yaml", mime: "text/yaml;charset=utf-8" },
  sql: { ext: "sql", mime: "application/sql;charset=utf-8" },
  python: { ext: "py", mime: "text/x-python;charset=utf-8" },
  py: { ext: "py", mime: "text/x-python;charset=utf-8" },
  javascript: { ext: "js", mime: "text/javascript;charset=utf-8" },
  js: { ext: "js", mime: "text/javascript;charset=utf-8" },
  typescript: { ext: "ts", mime: "text/typescript;charset=utf-8" },
  ts: { ext: "ts", mime: "text/typescript;charset=utf-8" },
  jsx: { ext: "jsx", mime: "text/javascript;charset=utf-8" },
  tsx: { ext: "tsx", mime: "text/typescript;charset=utf-8" },
  css: { ext: "css", mime: "text/css;charset=utf-8" },
  bash: { ext: "sh", mime: "text/x-shellscript;charset=utf-8" },
  shell: { ext: "sh", mime: "text/x-shellscript;charset=utf-8" },
  sh: { ext: "sh", mime: "text/x-shellscript;charset=utf-8" },
  mermaid: { ext: "mmd", mime: "text/plain;charset=utf-8" },
  text: { ext: "txt", mime: "text/plain;charset=utf-8" },
  txt: { ext: "txt", mime: "text/plain;charset=utf-8" },
}

const FILENAME_PATTERN = /([A-Za-z0-9\u4e00-\u9fa5][A-Za-z0-9._\-\u4e00-\u9fa5]*\.(?:csv|tsv|jsonl|json|md|markdown|txt|py|jsx|tsx|js|ts|html|css|xml|yaml|yml|sql|owl|svg|sh|mmd))(?![A-Za-z0-9])/gi

/** 这些语言的代码块按「生成的文件」呈现为文件卡，而不是直接展开源码。 */
const FILE_LANGUAGES = new Set(["csv", "tsv", "json", "jsonl", "xml", "owl", "yaml", "yml", "sql", "md", "markdown", "html", "txt"])

function fileSpec(language: string) {
  return CODE_LANGUAGES[language.toLowerCase()] || { ext: "txt", mime: "text/plain;charset=utf-8" }
}

/** 只在代码块紧邻的上一段说明文字里找文件名（如「文件一：suzhou_kesi_triples.csv」），避免误用更早提到的文件。 */
function filenameNearBlock(source: string, node: any): string {
  const offset = node?.position?.start?.offset
  if (typeof offset !== "number") return ""
  const lines = source.slice(0, offset).split("\n")
  let inFence = false
  for (const line of lines) if (/^\s*(?:```|~~~)/.test(line)) inFence = !inFence
  let index = lines.length - 1
  if (inFence) {
    while (index >= 0 && !/^\s*(?:```|~~~)/.test(lines[index])) index -= 1
    index -= 1
  }
  while (index >= 0 && !lines[index].trim()) index -= 1
  if (index < 0 || /^\s*(?:```|~~~)/.test(lines[index])) return ""
  const paragraph: string[] = []
  while (index >= 0 && lines[index].trim() && !/^\s*(?:```|~~~)/.test(lines[index])) {
    paragraph.unshift(lines[index])
    index -= 1
  }
  let found = ""
  for (const match of paragraph.join("\n").matchAll(FILENAME_PATTERN)) found = match[1]
  return found
}

function downloadCodeFile(filename: string, text: string, language: string) {
  if (!text) return
  const spec = fileSpec(language)
  const bom = spec.ext === "csv" || spec.ext === "tsv" ? "\uFEFF" : ""
  downloadTextFile(filename, `${bom}${text}`, spec.mime)
}

function DownloadButton({ filename, text, language }: { filename: string; text: string; language: string }) {
  return <button type="button" onClick={() => downloadCodeFile(filename, text, language)} disabled={!text} aria-label={`下载 ${filename}`}>
    <Download size={12} />
    下载
  </button>
}

/** 生成文件卡：像 Codex 一样只显示文件图标、文件名、类型与大小，点击即下载。 */
function FileCard({ filename, text, language }: { filename: string; text: string; language: string }) {
  const spec = fileSpec(language)
  const ext = (filename.includes(".") ? filename.split(".").pop() || spec.ext : spec.ext).toUpperCase()
  const size = new TextEncoder().encode(text).length
  return <button
    type="button" className="workspace-file-card"
    onClick={() => downloadCodeFile(filename, text, language)}
    disabled={!text} title={`点击下载 ${filename}`} aria-label={`下载文件 ${filename}`}
  >
    <span className="workspace-file-icon"><FileText size={19} /><em>{ext.slice(0, 4)}</em></span>
    <span className="workspace-file-body">
      <strong>{filename}</strong>
      <small>{ext} 文件 · {formatFileSize(size)}</small>
    </span>
    <span className="workspace-file-action"><Download size={14} />下载</span>
  </button>
}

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
    <div className="workspace-code-head">
      <span>mermaid</span>
      <div className="workspace-code-actions">
        <DownloadButton filename="图表.mmd" text={code} language="mermaid" />
        <CopyButton text={code} />
      </div>
    </div>
    {failed
      ? <div className="workspace-mermaid-error">图表渲染失败，已保留源码。<pre>{code}</pre></div>
      : <div className="workspace-mermaid" dangerouslySetInnerHTML={{ __html: svg }} />}
  </div>
}

function CodeBlock({ node, children, ...props }: any) {
  const text = textOf(children)
  const language = languageOf(children)
  const source = useContext(MarkdownSourceContext)
  if (language === "mermaid") return <MermaidBlock code={text} />
  const lower = language.toLowerCase()
  const mentionedFilename = filenameNearBlock(source, node)
  if (mentionedFilename || FILE_LANGUAGES.has(lower)) {
    const spec = fileSpec(lower)
    return <FileCard filename={mentionedFilename || `导出.${spec.ext}`} text={text} language={lower} />
  }
  return <div className="workspace-code-block">
    <div className="workspace-code-head">
      <span>{language || "code"}</span>
      <div className="workspace-code-actions">
        <DownloadButton filename={mentionedFilename || `导出.${fileSpec(lower).ext}`} text={text} language={language} />
        <CopyButton text={text} />
      </div>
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
  return <MarkdownSourceContext.Provider value={text}>
    <Markdown
      remarkPlugins={[remarkGfm, remarkMath]}
      rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }], [rehypeHighlight, { detect: false, ignoreMissing: true }]]}
      skipHtml
      components={components}
    >{text}</Markdown>
  </MarkdownSourceContext.Provider>
}

function MarkdownContent({ text }: { text: string }) {
  // 表格升级为卡片（复制 Markdown / 下载 CSV / 全屏），与画布助手同一件成品。
  return <MarkdownBody text={text} withTableCards />
}

// 流式输出时父组件会高频更新；历史消息正文不变，跳过它们的 Markdown 重新解析与高亮。
export default memo(MarkdownContent)