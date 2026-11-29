import { Alert, Button, Collapse, Dropdown, Empty, Image, Input, Modal, Progress, Segmented, Select, Tooltip, type MenuProps } from "antd"
import { Check, Download, ImagePlus, Images, MoreHorizontal, Plus, Repeat, Shirt, Sparkles, X } from "lucide-react"
import { useMemo, useRef, useState } from "react"
import AssetPickerModal from "../../tools/AssetPickerModal"
import { fileFromReferenceBlob } from "../../reference-assets"
import { uploadCanvasMedia } from "../canvas-api"
import { CanvasCreditEstimate } from "../CanvasCreditEstimate"
import { GeneratorOptionField } from "../CanvasGeneratorInspector"
import {
  cancelCanvasJob, canvasJobStatusLabel, generatorDefaultOptionValues, generatorOptionValues, generatorParameterFields,
  isCanvasJobActive, serializeGeneratorOptionValues,
  type CanvasGeneratorLive, type CanvasJob, type CanvasJobResult, type CanvasWorkflowMode,
} from "../canvas-generation"
import { importStylingCatalogReference, type StylingCatalogSelection } from "./reference-catalog"
import PoseWearOutfitPicker from "./PoseWearOutfitPicker"
import StylingReferencePicker from "./StylingReferencePicker"
import { downloadStylingBoard } from "./styling-board"
import { stylingImageWorkflows, stylingWorkflowIssue, submitStylingTasks } from "./styling-generation"
import {
  addStylingReferences, newStylingReferenceId, planStylingTasks, STYLING_EXTRA_ROLES, STYLING_ROLE_LABELS, STYLING_ROLES, STYLING_STYLES,
  stylingInputIssue, stylingPoseGroups, stylingReferencesInOrder,
  type StylingDraft, type StylingReference, type StylingRole, type StylingStyle, type StylingTask,
} from "./styling-model"

export type StylingCanvasImage = Pick<StylingReference, "label" | "url" | "previewUrl"> & { id: string }
type SourceTarget = { role: StylingRole; replace?: StylingReference }
type CatalogTarget = { roles: readonly StylingRole[]; replace?: StylingReference; source: "builtin" | "posewear" }

type Props = {
  title: string
  draft: StylingDraft
  update: (change: (draft: StylingDraft) => StylingDraft) => void
  csrfToken: string
  modes: CanvasWorkflowMode[]
  modesLoading: boolean
  images: StylingCanvasImage[]
  liveJobs: Record<string, CanvasGeneratorLive>
  onJobSubmitted: (job: CanvasJob, label: string) => void
  onJobUpdate: (job: CanvasJob) => void
  onInsertResult: (result: CanvasJobResult, jobId: string) => void
  onClose: () => void
}

function referenceDetails(reference: StylingReference) {
  return [reference.angle, reference.representation === "line" ? "线稿" : reference.representation === "depth" ? "深度图" : ""]
    .filter(Boolean).join(" · ")
}

function failureText(failure: unknown, fallback: string) {
  return failure instanceof Error ? failure.message : fallback
}

export default function StylingWorkbench({
  title, draft, update, csrfToken, modes, modesLoading, images, liveJobs,
  onJobSubmitted, onJobUpdate, onInsertResult, onClose,
}: Props) {
  const [view, setView] = useState<"board" | "results">("board")
  const [group, setGroup] = useState(0)
  const [catalog, setCatalog] = useState<CatalogTarget | null>(null)
  const [poseWear, setPoseWear] = useState<SourceTarget | null>(null)
  const [library, setLibrary] = useState<SourceTarget | null>(null)
  const [canvas, setCanvas] = useState<SourceTarget | null>(null)
  const [canvasImage, setCanvasImage] = useState<string>()
  const [working, setWorking] = useState<"upload" | "export" | "submit" | null>(null)
  const [cancelJobId, setCancelJobId] = useState<string | null>(null)
  const [error, setError] = useState("")
  const [copied, setCopied] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)
  const uploadTarget = useRef<SourceTarget | null>(null)
  const operation = useRef(false)

  const ordered = useMemo(() => stylingReferencesInOrder(draft.references), [draft.references])
  const tasks = useMemo(() => planStylingTasks(draft), [draft])
  const poseCount = useMemo(() => stylingPoseGroups(draft.references).length, [draft.references])
  const comboHint = useMemo(() => {
    const persons = ordered.filter((reference) => reference.role === "person").length
    const garments = ordered.filter((reference) => reference.role === "garment").length
    if (persons < 2 && garments < 2) return ""
    const poseFactor = poseCount > 1 && draft.poseOutput === "separate" ? ` × ${poseCount} 个姿势组` : ""
    return `已选 ${persons} 位人物 × ${garments} 套服装：每组图只用一位人物与一套服装，按组合分别出图${poseFactor}（共 ${tasks.length} 组）。`
  }, [ordered, poseCount, draft.poseOutput, tasks.length])
  const workflows = useMemo(() => stylingImageWorkflows(modes), [modes])
  const currentGroup = Math.min(group, tasks.length - 1)
  const currentTask = tasks[currentGroup]
  const workflow = workflows.find((item) => item.id === draft.workflowId)
    ?? workflows.find((item) => item.is_default && !stylingWorkflowIssue(item, tasks))
    ?? workflows.find((item) => !stylingWorkflowIssue(item, tasks))
    ?? workflows[0] ?? null
  const values = draft.workflowId === workflow?.id ? generatorOptionValues(workflow, draft.options)
    : generatorDefaultOptionValues(workflow, "image")
  const { primary, advanced } = generatorParameterFields(workflow, values)
  const inputIssue = stylingInputIssue(draft)
  const workflowIssue = workflow ? stylingWorkflowIssue(workflow, tasks) : null
  const singleIssue = workflow ? stylingWorkflowIssue(workflow, [currentTask]) : null
  const blocked = Boolean(working || !csrfToken || !workflow || inputIssue)
  const groupPicker = tasks.length > 1 && <Select
    size="small" aria-label="当前姿势组" value={currentGroup} disabled={Boolean(working)}
    popupMatchSelectWidth={false} className="styling-group-picker"
    options={tasks.map((task, index) => ({ value: index, label: `${index + 1}. ${task.label}` }))}
    labelRender={({ value }) => `第 ${Number(value) + 1}/${tasks.length} 组`}
    onChange={setGroup} />
  const patch = (changes: Partial<StylingDraft>) => update((current) => ({ ...current, ...changes }))

  const addReferences = (references: StylingReference[], replace?: StylingReference) => {
    update((current) => ({ ...current, references: addStylingReferences(current.references, references, replace?.id) }))
    setView("board")
  }

  const importCatalog = async (choices: StylingCatalogSelection[]) => {
    const imported: StylingReference[] = []
    try {
      for (const choice of choices) {
        if (draft.references.some((item) => item.catalogId === choice.entry.id && item.variantId === choice.variant.id)) continue
        imported.push(await importStylingCatalogReference(csrfToken, choice))
      }
    } catch (failure) {
      if (imported.length) addReferences(imported, catalog?.replace)
      throw failure
    }
    if (imported.length) addReferences(imported, catalog?.replace)
  }

  const upload = async (file: File, target: SourceTarget) => {
    if (operation.current) return
    operation.current = true
    setWorking("upload")
    setError("")
    try {
      const image = await fileFromReferenceBlob(file, 1, file.type)
      const uploaded = await uploadCanvasMedia(csrfToken, image)
      addReferences([{ id: newStylingReferenceId(), role: target.role, url: uploaded.url, label: file.name.replace(/\.[^.]+$/, "") }], target.replace)
    } catch (failure) {
      setError(failureText(failure, "图片上传失败"))
    } finally {
      operation.current = false
      setWorking(null)
    }
  }

  const openCanvasSource = (target: SourceTarget) => {
    setCanvasImage(undefined)
    setCanvas(target)
  }

  const selectUpload = (target: SourceTarget) => {
    uploadTarget.current = target
    fileInput.current?.click()
  }

  const sourceMenu = (target: SourceTarget, remove = false): MenuProps => ({
    items: [
      { key: "posewear", label: "从 PoseWear 图库选择", icon: <Images size={14} /> },
      ...(target.role === "garment" ? [{ key: "posewear-link", label: "粘贴 PoseWear 服装链接" }] : []),
      { key: "gallery", label: "从参考图库选择", icon: <Images size={14} /> },
      { key: "canvas", label: "从当前画布选择" },
      { key: "library", label: "从作品库选择" },
      { key: "upload", label: "本地上传" },
      ...(remove ? [{ type: "divider" as const }, { key: "remove", label: "移除", danger: true }] : []),
    ],
    onClick: ({ key }) => {
      if (key === "posewear") setCatalog({ roles: [target.role], replace: target.replace, source: "posewear" })
      if (key === "posewear-link") setPoseWear(target)
      if (key === "gallery") setCatalog({ roles: [target.role], replace: target.replace, source: "builtin" })
      if (key === "canvas") openCanvasSource(target)
      if (key === "library") setLibrary(target)
      if (key === "upload") selectUpload(target)
      if (key === "remove" && target.replace) {
        update((current) => ({ ...current, references: current.references.filter((item) => item.id !== target.replace?.id) }))
        setView("board")
      }
    },
  })

  const referenceRow = (reference: StylingReference, extra: boolean) => (
    <div className="styling-reference-row" key={reference.id}>
      <img src={reference.previewUrl || reference.url} alt="" />
      <div>
        <strong title={reference.label}>{reference.label}</strong>
        <span>{[
          extra ? STYLING_ROLE_LABELS[reference.role] : "",
          reference.catalogId?.startsWith("posewear-") ? "PoseWear" : "",
          referenceDetails(reference),
        ].filter(Boolean).join(" · ")}</span>
      </div>
      <span className="styling-reference-actions">
        <Dropdown menu={sourceMenu({ role: reference.role, replace: reference })} trigger={["click"]} disabled={Boolean(working)}>
          <Button size="small" type="text" icon={<Repeat size={13} />} aria-label={`替换 ${reference.label}`}>替换</Button>
        </Dropdown>
        <Button size="small" type="text" icon={<X size={13} />} aria-label={`移除 ${reference.label}`} disabled={Boolean(working)}
          onClick={() => {
            update((current) => ({ ...current, references: current.references.filter((item) => item.id !== reference.id) }))
            setView("board")
          }} />
      </span>
    </div>
  )

  const submit = async (selectedTasks: StylingTask[]) => {
    if (!workflow || blocked || operation.current || stylingWorkflowIssue(workflow, selectedTasks)) return
    operation.current = true
    setWorking("submit")
    setError("")
    try {
      await submitStylingTasks({
        csrfToken, title, mode: workflow, options: serializeGeneratorOptionValues(workflow, values), tasks: selectedTasks,
        onSubmitted: (job, label) => { onJobSubmitted(job, label); setView("results") },
      })
    } catch (failure) {
      setError(failureText(failure, "生成任务提交失败"))
    } finally {
      operation.current = false
      setWorking(null)
    }
  }

  const exportBoard = async (references: readonly StylingReference[]) => {
    if (operation.current) return
    operation.current = true
    setWorking("export")
    setError("")
    try {
      await downloadStylingBoard(title, references)
    } catch (failure) {
      setError(failureText(failure, "参考拼图导出失败"))
    } finally {
      operation.current = false
      setWorking(null)
    }
  }

  const copyPrompt = async () => {
    try {
      await navigator.clipboard.writeText(currentTask.prompt)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      setError("无法自动复制，请在「发送提示词」中选中文本后复制")
    }
  }

  const cancel = async (id: string) => {
    if (cancelJobId) return
    setCancelJobId(id)
    try {
      onJobUpdate(await cancelCanvasJob(csrfToken, id))
    } catch (failure) {
      setError(failureText(failure, "停止任务失败"))
    } finally {
      setCancelJobId(null)
    }
  }

  const renderParameter = ([name, definition]: (typeof primary)[number]) => (
    <GeneratorOptionField key={name} name={name} definition={definition} value={values[name]} disabled={Boolean(working)}
      onChange={(key, value) => patch({ workflowId: workflow?.id, options: { ...values, [key]: value } })} />
  )

  return <>
    <Modal open title={<span className="styling-workbench-title"><Shirt size={20} />{title}</span>}
      centered width="min(1540px, calc(100vw - 32px))" className="styling-workbench-modal"
      footer={null} mask={{ closable: false }} keyboard={!working} closable={!working} onCancel={onClose}>
      {error && <Alert className="styling-workbench-alert" type="error" showIcon title={error} closable onClose={() => setError("")} />}
      <div className="styling-workbench">
        <aside className="styling-slots" aria-label="选择造型素材">
          {(["person", "garment", "pose"] as const).map((role) => {
            const references = ordered.filter((item) => item.role === role)
            return <section className="styling-slot" key={role}>
              <div className="styling-slot-heading">
                <h3>{STYLING_ROLE_LABELS[role]}</h3>
                {role === "garment" ? <Button type="link" size="small" disabled={Boolean(working)}
                  icon={<Plus size={14} />} onClick={() => setCatalog({ roles: [role], source: "posewear" })}>PoseWear 图库</Button>
                  : <Button type="link" size="small" aria-label={`从图库选择${STYLING_ROLE_LABELS[role]}`}
                  disabled={Boolean(working)} icon={<Plus size={14} />}
                  onClick={() => setCatalog({ roles: [role], source: "builtin" })}>从图库选</Button>}
                <Dropdown menu={sourceMenu({ role })} trigger={["click"]} disabled={Boolean(working)}>
                  <Button size="small" type="text" aria-label={`添加${STYLING_ROLE_LABELS[role]}的更多方式`} icon={<MoreHorizontal size={17} />} />
                </Dropdown>
              </div>
              {references.length ? references.map((reference) => referenceRow(reference, false))
                : <span className="styling-slot-empty">未添加{STYLING_ROLE_LABELS[role]}参考</span>}
            </section>
          })}
          <section className="styling-slot">
            <div className="styling-slot-heading"><h3>补充素材</h3>
              <Button size="small" type="link" disabled={Boolean(working)} icon={<Plus size={14} />}
                aria-label="打开 PoseWear 素材库"
                onClick={() => setCatalog({ roles: STYLING_ROLES, source: "posewear" })}>PoseWear 图库</Button>
              <Button size="small" type="link" icon={<Plus size={14} />} disabled={Boolean(working)}
                aria-label="从图库选择补充素材"
                onClick={() => setCatalog({ roles: STYLING_EXTRA_ROLES, source: "builtin" })}>从图库选</Button>
            </div>
            <div className="styling-extra-actions">
              {STYLING_EXTRA_ROLES.map((role) => <Dropdown key={role} menu={sourceMenu({ role })} trigger={["click"]} disabled={Boolean(working)}>
                <Button size="small">{STYLING_ROLE_LABELS[role]}</Button>
              </Dropdown>)}
            </div>
            {ordered.filter((item) => STYLING_EXTRA_ROLES.includes(item.role)).map((reference) => referenceRow(reference, true))}
          </section>
        </aside>

        <section className="styling-board" aria-label="造型参考与结果">
          <header>
            <Segmented aria-label="参考画板或生成结果" value={view}
              options={[{ value: "board", label: "参考画板" }, { value: "results", label: "生成结果" }]} onChange={setView} />
            {view === "board" && <div className="styling-board-actions">
              {groupPicker}
              {tasks.length > 1 && <span>{currentTask.references.length} 张</span>}
              {tasks.length > 1 ? <Dropdown trigger={["click"]} menu={{
                items: [{ key: "group", label: "导出当前姿势组" }, { key: "all", label: "导出全部素材" }],
                onClick: ({ key }) => { void exportBoard(key === "all" ? ordered : currentTask.references) },
              }}><Button size="small" icon={<Download size={14} />} disabled={Boolean(working)} loading={working === "export"}>导出拼图</Button></Dropdown>
                : <Button size="small" icon={<Download size={14} />} disabled={!ordered.length || Boolean(working)}
                  loading={working === "export"} onClick={() => void exportBoard(ordered)}>导出拼图</Button>}
            </div>}
          </header>
          <div className={`styling-board-body${view === "board" ? " is-reference-board" : ""}`}>
            {view === "board" && (currentTask.references.length ? <div className="styling-board-grid">
              {currentTask.references.map((reference, index) => <figure className="styling-board-image" key={reference.id}>
                <span className="styling-reference-number">{index + 1}</span>
                <Image src={reference.previewUrl || reference.url} alt={reference.label} />
                <figcaption><strong>{STYLING_ROLE_LABELS[reference.role]}</strong>
                  <span title={reference.label}>{referenceDetails(reference) || reference.label}</span></figcaption>
              </figure>)}
            </div> : <Empty image={<ImagePlus size={34} />} description="添加人物、服装或姿势，预览整组参考" />)}
            {view === "results" && (draft.jobs.length ? draft.jobs.map((record) => {
              const live = liveJobs[record.id]
              const active = isCanvasJobActive(live?.status)
              return <section className="styling-result-group" key={record.id}>
                <div className="styling-result-heading"><strong>{record.label}</strong>
                  <span>{live ? canvasJobStatusLabel(live.status) : "正在读取任务"}</span>
                  {active && <Button size="small" onClick={() => void cancel(record.id)} loading={cancelJobId === record.id}>停止</Button>}
                </div>
                {active && <Progress size="small" percent={Math.round(live.progress ?? 0)} />}
                {live?.error && <Alert type="warning" title={live.error} />}
                {Boolean(live?.results?.length) && <div className="styling-board-grid">
                  {live.results?.filter((result) => result.kind === "image").map((result) => <figure className="styling-board-image" key={result.url}>
                    <Image src={result.url} alt={result.label || record.label} />
                    <figcaption><Button size="small" disabled={working === "submit"}
                      icon={<Plus size={14} />} onClick={() => onInsertResult(result, record.id)}>加入画布</Button></figcaption>
                  </figure>)}
                </div>}
              </section>
            }) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本方案的生成结果会显示在这里" />)}
          </div>
        </section>

        <aside className="styling-generation" aria-label="造型生成设置">
          <div className="styling-generation-fields">
            <Segmented<StylingDraft["mode"]> block aria-label="生图模式" value={draft.mode} disabled={Boolean(working)}
              options={[{ label: "试穿", value: "try-on" }, { label: "生图", value: "generate" }]} onChange={(mode) => patch({ mode })} />
            <label className="styling-field"><span>图片模型</span>
              <Select aria-label="图片模型" popupMatchSelectWidth={false} loading={modesLoading} value={workflow?.id}
                placeholder="选择图片模型" disabled={Boolean(working)} options={workflows.map((item) => ({ value: item.id, label: item.name }))}
                onChange={(id) => patch({ workflowId: id, options: generatorDefaultOptionValues(workflows.find((item) => item.id === id), "image") })} />
            </label>
            <div className="styling-field"><span>风格</span><Select aria-label="风格" value={draft.style} disabled={Boolean(working)}
              options={[{ label: "自由风格", value: "" }, ...Object.entries(STYLING_STYLES).map(([value, item]) => ({ value, label: item.label }))]}
              onChange={(style: StylingStyle | "") => patch({ style })} /></div>
            {primary.length > 0 && <div className="styling-parameters">{primary.map(renderParameter)}</div>}
            {advanced.length > 0 && <Collapse size="small" items={[{ key: "advanced", label: "更多设置", children: advanced.map(renderParameter) }]} />}
            {comboHint && <p className="styling-combo-hint">{comboHint}</p>}
            {poseCount > 1 && <div className="styling-field"><span>多姿势出图</span><Segmented<StylingDraft["poseOutput"]> block aria-label="多姿势出图"
              value={draft.poseOutput} disabled={Boolean(working)}
              options={[{ label: "分开出", value: "separate" }, { label: "拼一张", value: "combined" }]}
              onChange={(poseOutput) => { setGroup(0); patch({ poseOutput }) }} /></div>}
            <label className="styling-field"><span>自定义提示词</span>
              <Input.TextArea value={draft.notes} placeholder="补充镜头、背景或希望保留的细节" aria-label="自定义提示词"
                autoSize={{ minRows: 2, maxRows: 5 }} maxLength={3000} disabled={Boolean(working)}
                onChange={(event) => patch({ notes: event.target.value })} />
            </label>
            <Collapse size="small" items={[{
              key: "prompt", label: "发送提示词", children: <div className="styling-field">
                <div className="styling-prompt-tools">
                  <Segmented<StylingDraft["language"]> size="small" aria-label="提示词语言" value={draft.language} disabled={Boolean(working)}
                    options={[{ label: "中文", value: "zh" }, { label: "英文", value: "en" }]}
                    onChange={(language) => patch({ language })} />
                  <Button size="small" icon={copied ? <Check size={14} /> : undefined} disabled={!currentTask.prompt}
                    onClick={() => void copyPrompt()}>{copied ? "已复制" : "复制"}</Button>
                </div>
                <Input.TextArea readOnly aria-label="发送提示词" value={currentTask.prompt} autoSize={{ minRows: 4, maxRows: 8 }} />
              </div>,
            }]} />
            {view === "results" && groupPicker}
          </div>
          <footer className="styling-generation-footer">
            {(inputIssue || workflowIssue || (!workflow && !modesLoading)) && <span className="styling-generation-hint">
              {inputIssue || workflowIssue || "当前账号暂无可用的图片模型"}
            </span>}
            {workflow && !inputIssue && !workflowIssue && <CanvasCreditEstimate mode={workflow} values={values}
              referenceCount={currentTask.references.length} referenceCounts={tasks.map((task) => task.references.length)} authenticated={Boolean(csrfToken)} />}
            <Button type="primary" block icon={<Sparkles size={15} />} loading={working === "submit"}
              disabled={blocked || Boolean(workflowIssue)} onClick={() => void submit(tasks)}>
              {tasks.length > 1 ? `生成全部 ${tasks.length} 组` : "生成"}
            </Button>
            {tasks.length > 1 && <Tooltip title={singleIssue ?? undefined}><Button block
              disabled={blocked || Boolean(singleIssue)} onClick={() => void submit([currentTask])}>只生成当前组</Button></Tooltip>}
          </footer>
        </aside>
      </div>
    </Modal>

    <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/bmp,image/avif" hidden
      onChange={(event) => {
        const file = event.target.files?.[0]
        const target = uploadTarget.current
        uploadTarget.current = null
        event.target.value = ""
        if (file && target) {
          if (target === poseWear) setPoseWear(null)
          void upload(file, target)
        }
      }} />
    {catalog && <StylingReferencePicker roles={catalog.roles} multiple={!catalog.replace} source={catalog.source}
      language={draft.language} initial={catalog.replace} onConfirm={importCatalog} onClose={() => setCatalog(null)} />}
    {poseWear && <PoseWearOutfitPicker csrfToken={csrfToken} references={draft.references}
      replaceId={poseWear.replace?.id} onImport={(reference) => addReferences([reference], poseWear.replace)}
      onUpload={() => selectUpload(poseWear)}
      onClose={() => setPoseWear(null)} />}
    {library && <AssetPickerModal open onClose={() => setLibrary(null)} onPick={(file) => { void upload(file, library) }} />}
    {canvas && <Modal open centered title={`从画布选择${STYLING_ROLE_LABELS[canvas.role]}`}
      okText="使用图片" cancelText="取消" okButtonProps={{ disabled: !canvasImage }}
      onCancel={() => setCanvas(null)} onOk={() => {
        const source = images.find((item) => item.id === canvasImage)
        if (!source) return
        addReferences([{ id: newStylingReferenceId(), role: canvas.role, label: source.label, url: source.url, previewUrl: source.previewUrl }], canvas.replace)
        setCanvas(null)
      }}>
      {images.length ? <Select className="styling-canvas-source" showSearch={{ optionFilterProp: "label" }}
        aria-label="选择画布图片" value={canvasImage} placeholder="选择一张画布图片"
        options={images.map((image) => ({ value: image.id, label: image.label, source: image }))}
        optionRender={(option) => <span className="styling-source-option">
          <img src={option.data.source.previewUrl || option.data.source.url} alt="" />{option.label}
        </span>} onChange={setCanvasImage} />
        : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前画布暂无可用图片" />}
    </Modal>}
  </>
}
