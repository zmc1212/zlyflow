import { useEffect, useState } from "react"
import { Alert, Button, Empty, Input, Modal, Popconfirm, Space, Tag, Upload, message } from "antd"
import { FileText, Plus, RefreshCw, Trash2, Upload as UploadIcon } from "lucide-react"
import { workspaceErrorDetail, workspaceMutate, workspaceUpload, type WorkspaceKnowledgeLibrary } from "./api"
import "./workspace-tools.css"

const STATUS_LABELS: Record<string, string> = { ready: "就绪", parsing: "正在解析", failed: "解析失败" }

export default function WorkspaceKnowledgeManager({ open, libraries, csrfToken, onClose, onRefresh }: {
  open: boolean
  libraries: WorkspaceKnowledgeLibrary[]
  csrfToken: string
  onClose: () => void
  onRefresh: () => Promise<void>
}) {
  const [name, setName] = useState("")
  const [creating, setCreating] = useState(false)
  const [uploading, setUploading] = useState<string | null>(null)
  const parsing = libraries.some(library => library.documents.some(document => document.status === "parsing"))

  useEffect(() => {
    if (!open || !parsing) return
    const timer = window.setInterval(() => { void onRefresh() }, 2500)
    return () => window.clearInterval(timer)
  }, [open, parsing, onRefresh])

  async function mutate(path: string, value?: unknown, method?: string) {
    try {
      await workspaceMutate(csrfToken, path, value, method)
      await onRefresh()
    } catch (error) {
      message.error(workspaceErrorDetail(error, "操作失败"))
    }
  }

  async function create() {
    if (!name.trim()) return
    setCreating(true)
    try {
      await workspaceMutate(csrfToken, "/knowledge", { name: name.trim() })
      setName("")
      await onRefresh()
    } catch (error) {
      message.error(workspaceErrorDetail(error, "创建失败"))
    } finally {
      setCreating(false)
    }
  }

  async function upload(kid: string, file: File) {
    setUploading(kid)
    try {
      await workspaceUpload(csrfToken, `/knowledge/${kid}/documents`, file)
      await onRefresh()
    } catch (error) {
      message.error(workspaceErrorDetail(error, "上传失败"))
    } finally {
      setUploading(null)
    }
    return Upload.LIST_IGNORE
  }

  return <Modal
    title="知识库管理" open={open} onCancel={onClose} footer={null} width={880}
    className="workspace-knowledge-manager" zIndex={1200} centered
    styles={{ body: { maxHeight: "70vh", overflowY: "auto" } }}
  >
    <p className="workspace-secondary">
      导入设定、原作或制作规范，创作空间会检索所选资料并展示原文出处。支持 20MB 以内的 TXT、Markdown、DOCX 和文字型 PDF。
    </p>
    <div className="workspace-knowledge-create">
      <Input
        aria-label="知识库名称" placeholder="新知识库名称" maxLength={100}
        value={name} onChange={event => setName(event.target.value)} onPressEnter={() => { void create() }}
      />
      <Button type="primary" loading={creating} disabled={!name.trim()} onClick={create} icon={<Plus size={15} />}>新建知识库</Button>
    </div>
    {!libraries.length && <Empty description="创建知识库后导入第一份资料" />}
    {libraries.map(library => {
      const documents = library.documents.length
      const parsingCount = library.documents.filter(document => document.status === "parsing").length
      return <section className="workspace-knowledge-library" key={library.id}>
        <div className="workspace-knowledge-head">
          <div>
            <h3>{library.name}{library.builtin && <Tag>内置示例</Tag>}</h3>
            {library.description && <p>{library.description}</p>}
            <p className="workspace-knowledge-meta">{documents} 份资料{parsingCount ? ` · ${parsingCount} 份解析中` : ""}</p>
          </div>
          {!library.builtin && <Space>
            <Upload accept=".txt,.md,.docx,.pdf" showUploadList={false} beforeUpload={file => upload(library.id, file)}>
              <Button loading={uploading === library.id} icon={<UploadIcon size={14} />}>导入资料</Button>
            </Upload>
            <Popconfirm title="删除知识库？历史会话的引用仍会保留。" onConfirm={() => mutate(`/knowledge/${library.id}`, undefined, "DELETE")}>
              <Button type="text" danger aria-label="删除知识库" icon={<Trash2 size={15} />} />
            </Popconfirm>
          </Space>}
        </div>
        {!documents && <p className="workspace-knowledge-empty">还没有资料，导入后即可在创作空间工具栏选择。</p>}
        {library.documents.map(document => <div className="workspace-document-row" key={document.id}>
          <FileText size={17} />
          <div>
            <strong title={document.filename}>{document.filename}</strong>
            <span>{STATUS_LABELS[document.status] || document.status}{document.chunk_count ? ` · ${document.chunk_count} 个片段` : ""}</span>
            {document.error && <Alert type="error" showIcon title={document.error} />}
          </div>
          {!library.builtin && <Space>
            {document.status === "failed" && <Button size="small" icon={<RefreshCw size={13} />} onClick={() => mutate(`/knowledge/documents/${document.id}/retry`)}>重试</Button>}
            <Popconfirm title="移除此资料？" onConfirm={() => mutate(`/knowledge/documents/${document.id}`, undefined, "DELETE")}>
              <Button type="text" danger disabled={document.status === "parsing"} aria-label="移除资料" icon={<Trash2 size={14} />} />
            </Popconfirm>
          </Space>}
        </div>)}
      </section>
    })}
  </Modal>
}
