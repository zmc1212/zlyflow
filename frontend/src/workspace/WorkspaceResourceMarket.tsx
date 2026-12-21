import { useEffect, useRef, useState } from "react"
import { Alert, Button, Collapse, Dropdown, Empty, Form, Input, Modal, Popconfirm, Select, Space, Tabs, Tag, message } from "antd"
import type { MenuProps } from "antd"
import { BookOpen, Check, Copy, Download, FileArchive, FileText, FolderUp, MoreHorizontal, Pencil, Plus, Search, Star, Trash2, Upload as UploadIcon, Wand2, X, Zap } from "lucide-react"
import { WORKSPACE_API, workspaceErrorDetail, workspaceMutate, workspaceUpload, type WorkspaceKnowledgeLibrary, type WorkspacePackageFile, type WorkspaceResource } from "./api"
import { filterResources, formatFileSize, packageSummary, resourceCategories, resourceCategory, resourceCover, resourceSource, resourceSourceLabels, UNCATEGORIZED, type ResourceKind, type ResourceScope } from "./resource-market"
import "./workspace-tools.css"

export type WorkspaceResourceDraft = Partial<WorkspaceResource> & {
  package_token?: string
  package_files?: WorkspacePackageFile[]
  ignored_files?: string[]
  scope?: "personal" | "platform"
}

const SCOPES: { label: string; value: ResourceScope }[] = [
  { label: "全部来源", value: "全部" },
  { label: "平台资源", value: "平台" },
  { label: "我的收藏", value: "收藏" },
  { label: "个人资源", value: "我的" },
]

const FILE_KIND_LABELS: Record<string, string> = { entry: "入口", text: "文本", binary: "素材" }

export default function WorkspaceResourceMarket({ open, tab, resources, knowledge, csrfToken, canManagePlatform, selectedVersions, onClose, onRefresh, onSelect, onOpenKnowledge }: {
  open: boolean
  tab: ResourceKind
  resources: WorkspaceResource[]
  knowledge: WorkspaceKnowledgeLibrary[]
  csrfToken: string
  canManagePlatform?: boolean
  selectedVersions: Record<ResourceKind, string | null | undefined>
  onClose: () => void
  onRefresh: () => Promise<void>
  onSelect: (resource: WorkspaceResource) => void
  onOpenKnowledge: () => void
}) {
  const [kind, setKind] = useState<ResourceKind>(tab)
  const [search, setSearch] = useState("")
  const [category, setCategory] = useState("全部")
  const [scope, setScope] = useState<ResourceScope>("全部")
  const [editor, setEditor] = useState<WorkspaceResourceDraft | null>(null)
  const [saving, setSaving] = useState(false)
  const [importing, setImporting] = useState(false)
  const [form] = Form.useForm()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const zipInputRef = useRef<HTMLInputElement>(null)
  const folderInputRef = useRef<HTMLInputElement>(null)
  const noun = kind === "skill" ? "Skill" : "专家"
  const selectedVersionId = selectedVersions[kind]
  const categories = resourceCategories(resources, kind)
  const visible = filterResources(resources, kind, category, scope, search)
  const mine = filterResources(resources, kind, "全部", "我的")
  const total = resources.filter(resource => resource.resource_type === kind).length
  const summary = packageSummary(editor?.package_files)

  useEffect(() => {
    if (!open) return
    setKind(tab)
    setCategory("全部")
  }, [open, tab])

  useEffect(() => {
    const input = folderInputRef.current
    if (!input) return
    input.setAttribute("webkitdirectory", "")
    input.setAttribute("directory", "")
  }, [])

  function edit(draft: WorkspaceResourceDraft) {
    setEditor(draft)
    form.setFieldsValue({
      resource_type: kind, name: "", category: "", description: "", instructions: "", scope: "personal", ...draft,
    })
  }

  async function save() {
    try {
      const values = await form.validateFields()
      setSaving(true)
      const update = !!editor?.id && !!editor.manageable
      await workspaceMutate(csrfToken, update ? `/resources/${editor!.id}` : "/resources", {
        resource_type: values.resource_type,
        name: values.name,
        category: values.category?.trim() || UNCATEGORIZED,
        description: values.description || "",
        instructions: values.instructions,
        scope: values.scope || (editor?.platform ? "platform" : "personal"),
        version: editor?.version,
        references: editor?.references || {},
        package_token: editor?.package_token,
      }, update ? "PUT" : "POST")
      await onRefresh()
      setEditor(null)
      message.success(editor?.id ? "已保存资源" : "已创建资源")
    } catch (error) {
      if (!(error && typeof error === "object" && "errorFields" in error)) message.error(workspaceErrorDetail(error, "保存失败"))
    } finally {
      setSaving(false)
    }
  }

  async function remove(resource: WorkspaceResource) {
    try { await workspaceMutate(csrfToken, `/resources/${resource.id}`, undefined, "DELETE"); await onRefresh() }
    catch (error) { message.error(workspaceErrorDetail(error, "删除失败")) }
  }

  async function toggleFavorite(resource: WorkspaceResource) {
    try { await workspaceMutate(csrfToken, `/resources/${resource.id}/favorite`, { enabled: !resource.favorite }, "PUT"); await onRefresh() }
    catch (error) { message.error(workspaceErrorDetail(error, "收藏失败")) }
  }

  async function duplicate(resource: WorkspaceResource) {
    try {
      await workspaceMutate(csrfToken, `/resources/${resource.id}/duplicate`, undefined, "POST")
      await onRefresh()
      message.success("已复制为个人资源")
    } catch (error) { message.error(workspaceErrorDetail(error, "复制失败")) }
  }

  async function previewImport(files: File[], paths?: string[]) {
    if (!files.length) return
    setImporting(true)
    try {
      const preview = paths
        ? await workspaceUpload<WorkspaceResourceDraft>(csrfToken, "/resources/import-package", files, paths)
        : await workspaceUpload<WorkspaceResourceDraft>(csrfToken, "/resources/import-preview", files[0])
      edit({
        resource_type: preview.resource_type === "expert" ? "expert" : "skill",
        name: preview.name || "导入的 Skill",
        description: preview.description || "",
        category: (preview.category || "").trim(),
        instructions: preview.instructions || "",
        references: preview.references || {},
        package_token: preview.package_token,
        package_files: preview.package_files || [],
        ignored_files: preview.ignored_files || [],
        scope: "personal",
      })
    } catch (error) {
      message.error(workspaceErrorDetail(error, "导入失败"))
    } finally {
      setImporting(false)
    }
  }

  const importMenu: MenuProps = {
    items: [
      { key: "markdown", label: "单个 SKILL.md", icon: <FileText size={14} /> },
      { key: "zip", label: "ZIP 压缩包", icon: <FileArchive size={14} /> },
      { key: "folder", label: "选择整个文件夹", icon: <FolderUp size={14} /> },
    ],
    onClick: ({ key }) => {
      if (key === "markdown") fileInputRef.current?.click()
      if (key === "zip") zipInputRef.current?.click()
      if (key === "folder") folderInputRef.current?.click()
    },
  }

  function resourceMenu(resource: WorkspaceResource): MenuProps {
    return {
      items: [
        { key: "export", label: "导出资源", icon: <Download size={14} /> },
        { key: "duplicate", label: "复制为个人资源", icon: <Copy size={14} /> },
        ...(resource.manageable ? [{ type: "divider" as const }, { key: "edit", label: "编辑资源", icon: <Pencil size={14} /> }] : []),
      ],
      onClick: ({ key, domEvent }) => {
        domEvent.stopPropagation()
        if (key === "export") window.location.assign(`${WORKSPACE_API}/resources/${resource.id}/export`)
        if (key === "duplicate") void duplicate(resource)
        if (key === "edit") edit(resource)
      },
    }
  }

  return <>
    <input
      ref={fileInputRef} type="file" hidden accept=".md,.markdown"
      onChange={event => { const files = Array.from(event.target.files || []); event.target.value = ""; void previewImport(files) }}
    />
    <input
      ref={zipInputRef} type="file" hidden accept=".zip"
      onChange={event => { const files = Array.from(event.target.files || []); event.target.value = ""; void previewImport(files) }}
    />
    <input
      ref={folderInputRef} type="file" hidden multiple
      onChange={event => {
        const files = Array.from(event.target.files || [])
        event.target.value = ""
        void previewImport(files, files.map(file => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name))
      }}
    />
    <Modal open={open} onCancel={onClose} footer={null} width={1280} className="workspace-market" destroyOnHidden closable={false} zIndex={1200} centered styles={{ body: { padding: 0 } }}>
      <div className="workspace-market-shell">
        <header className="workspace-market-head">
          <Tabs className="workspace-market-kind" activeKey={kind} onChange={value => { setKind(value as ResourceKind); setCategory("全部") }} items={[
            { key: "expert", label: <span><Wand2 size={15} />专家</span> },
            { key: "skill", label: <span><Zap size={15} />Skill</span> },
          ]} />
          <div className="workspace-market-head-right">
            <Button type="text" className="workspace-market-knowledge" icon={<BookOpen size={15} />} onClick={onOpenKnowledge}>
              知识库<span className="workspace-market-knowledge-count">{knowledge.length}</span>
            </Button>
            <span>{total} 个{noun}</span>
            <Button type="text" aria-label="关闭资源市场" icon={<X size={18} />} onClick={onClose} />
          </div>
        </header>
        <Tabs className="workspace-market-categories" activeKey={category} onChange={setCategory} items={["全部", ...categories].map(name => ({ key: name, label: name }))} tabBarExtraContent={<div className="workspace-market-search">
          <Input size="small" allowClear prefix={<Search size={14} />} placeholder={`搜索${noun}名称或能力`} value={search} onChange={event => setSearch(event.target.value)} />
          <Select size="small" aria-label="资源来源" value={scope} onChange={value => setScope(value)} options={SCOPES} />
        </div>} />
        <div className="workspace-market-body">
          <section className="workspace-market-results">
            <div className="workspace-market-grid">
              {visible.map(resource => {
                const selected = resource.version_id === selectedVersionId
                const source = resourceSource(resource)
                return <article className="workspace-resource-card" data-selected={selected ? "true" : undefined} key={resource.id}>
                  <div className="workspace-resource-cover is-card">
                    <img src={resourceCover(resource.category)} alt="" loading="lazy" draggable={false} />
                    <span className="workspace-cover-scrim" aria-hidden="true" />
                    <Tag className="workspace-cover-source" data-source={source}>{resourceSourceLabels[source]}</Tag>
                    <Button
                      className="workspace-cover-star" type="text" size="small"
                      data-favorite={resource.favorite ? "true" : undefined}
                      aria-label={resource.favorite ? "取消收藏" : "收藏资源"}
                      icon={<Star size={13} fill={resource.favorite ? "currentColor" : "none"} />}
                      onClick={event => { event.stopPropagation(); void toggleFavorite(resource) }}
                    />
                    <div className="workspace-cover-caption">
                      <span>{resource.resource_type === "skill" ? "Skill" : "Expert"} · {resourceCategory(resource)}</span>
                      <strong>{resource.name}</strong>
                    </div>
                  </div>
                  <div className="workspace-resource-body">
                    <div className="workspace-resource-heading"><h3 title={resource.name}>{resource.name}</h3></div>
                    <p>{resource.description || "自定义创作方法与专业视角"}</p>
                    <div className="workspace-resource-foot">
                      <span className="workspace-resource-meta">{resourceCategory(resource)} · v{resource.version}</span>
                      <Space size={2}>
                        <Dropdown menu={resourceMenu(resource)} trigger={["click"]} placement="bottomRight">
                          <Button type="text" size="small" aria-label={`${resource.name} 更多操作`} icon={<MoreHorizontal size={15} />} />
                        </Dropdown>
                        {resource.manageable && <Popconfirm title={resource.platform ? "删除这个平台资源？所有账号将不再看到它，历史会话仍可引用原版本。" : "删除这个资源？历史会话仍可引用原版本。"} onConfirm={() => remove(resource)}>
                          <Button type="text" size="small" danger aria-label="删除资源" icon={<Trash2 size={14} />} />
                        </Popconfirm>}
                        <Button
                          size="small" className="workspace-resource-use" type={selected ? "default" : "primary"}
                          icon={selected ? <Check size={13} /> : undefined}
                          onClick={() => { onSelect(resource); onClose() }}
                        >{selected ? "使用中" : "选用"}</Button>
                      </Space>
                    </div>
                  </div>
                </article>
              })}
            </div>
            {!visible.length && <Empty description="没有符合条件的资源，可以调整分类、来源或搜索词" />}
          </section>
          <aside className="workspace-market-side">
            <div className="workspace-market-side-head">
              <div><strong>我的{noun}</strong><small>个人资源 · 点击直接选用</small></div>
              <Space size={6}>
                <Button size="small" icon={<Plus size={13} />} onClick={() => edit({ resource_type: kind })}>新建</Button>
                <Dropdown menu={importMenu} trigger={["click"]} placement="bottomRight">
                  <Button size="small" loading={importing} icon={<UploadIcon size={13} />}>导入</Button>
                </Dropdown>
              </Space>
            </div>
            <div className="workspace-market-side-list">
              {mine.map(resource => <div className={`workspace-market-side-row${resource.version_id === selectedVersionId ? " is-selected" : ""}`} key={resource.id}>
                <Button type="text" className="workspace-market-side-pick" onClick={() => { onSelect(resource); onClose() }}>
                  <span className="workspace-resource-cover is-picker"><img src={resourceCover(resource.category)} alt="" loading="eager" draggable={false} /></span>
                  <span><strong>{resource.name}</strong><small>{resourceSourceLabels[resourceSource(resource)]} · {resourceCategory(resource)}</small></span>
                </Button>
                <Button
                  type="text" size="small" className="workspace-market-side-star"
                  data-favorite={resource.favorite ? "true" : undefined}
                  aria-label={resource.favorite ? "取消收藏" : "收藏资源"}
                  icon={<Star size={13} fill={resource.favorite ? "currentColor" : "none"} />}
                  onClick={() => void toggleFavorite(resource)}
                />
              </div>)}
              {!mine.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有个人资源，可以新建或导入 Skill 包" />}
            </div>
            <div className="workspace-market-side-foot">导入支持单个 SKILL.md、ZIP 压缩包或整个文件夹；二进制素材保留在包内，导出时原样还原。</div>
          </aside>
        </div>
      </div>
    </Modal>
    <Modal
      title={editor?.platform ? "编辑平台资源" : editor?.id ? "编辑个人资源" : "新建创作资源"}
      open={!!editor} onCancel={() => { if (!saving) setEditor(null) }} onOk={save}
      confirmLoading={saving} okText={editor?.id ? "保存资源" : "创建资源"} cancelText="取消"
      width={780} forceRender zIndex={1300}
    >
      {!!editor?.ignored_files?.length && <Alert
        type="info" showIcon
        title="以下文件不在入口 SKILL.md 的目录内，已忽略"
        description={editor.ignored_files.join("、")}
      />}
      {!!summary.total && <Collapse
        className="workspace-editor-references"
        items={[{
          key: "files",
          label: `包内文件（${summary.total}）· 文本 ${summary.text} · 素材 ${summary.binary}`,
          children: <>
            <p className="workspace-package-note">
              入口文件：{summary.entry?.path || "SKILL.md"}。文本参考会随资源提供给模型，素材文件保留在包内并随导出还原。
            </p>
            <ul className="workspace-package-list">
              {(editor?.package_files || []).map(file => <li key={file.path}>
                <span className="workspace-package-path" title={file.path}>{file.path}</span>
                <span className="workspace-package-kind" data-kind={file.kind}>{FILE_KIND_LABELS[file.kind] || file.kind}</span>
                <span className="workspace-package-size">{formatFileSize(file.size)}{file.omitted ? " · 未入参考" : ""}</span>
              </li>)}
            </ul>
          </>,
        }]}
      />}
      <Form name="workspace-resource-editor" form={form} layout="vertical">
        <Form.Item name="resource_type" label="类型">
          <Select options={[{ label: "Skill", value: "skill" }, { label: "专家", value: "expert" }]} />
        </Form.Item>
        {!editor?.id && canManagePlatform && <Form.Item name="scope" label="资源范围" extra="平台资源对所有账号可见，仅管理员可编辑或删除。">
          <Select options={[{ label: "个人", value: "personal" }, { label: "平台", value: "platform" }]} />
        </Form.Item>}
        <Form.Item name="name" label="名称" rules={[{ required: true, whitespace: true, message: "请输入名称" }]}><Input maxLength={100} /></Form.Item>
        <Form.Item name="category" label="分类"><Input maxLength={30} placeholder="写作 / 文案 / 策划 / 研究 / 翻译 / 代码 / 分析 / 学习 / 产品" /></Form.Item>
        <Form.Item name="description" label="简介"><Input.TextArea rows={2} maxLength={500} /></Form.Item>
        <Form.Item name="instructions" label="创作指令" extra="描述适用任务、工作方法、引导步骤及交付要求。" rules={[{ required: true, whitespace: true, message: "请输入创作指令" }]}>
          <Input.TextArea rows={12} maxLength={100000} />
        </Form.Item>
        {!!Object.keys(editor?.references || {}).length && <Collapse
          className="workspace-editor-references"
          items={[{
            key: "references",
            label: `参考资料（${Object.keys(editor?.references || {}).length}）`,
            children: Object.entries(editor?.references || {}).map(([name, text]) => <details key={name}>
              <summary>{name}</summary>
              <pre className="workspace-reference-text">{text}</pre>
            </details>),
          }]}
        />}
      </Form>
    </Modal>
  </>
}
