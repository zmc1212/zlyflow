import type { NodeProps } from "@xyflow/react"
import { Button } from "antd"
import { Expand, Shirt } from "lucide-react"
import { createContext, useContext } from "react"
import { canvasJobStatusLabel, isCanvasJobActive, type CanvasGeneratorLive } from "../canvas-generation"
import type { CanvasNode } from "../canvas-model"
import { CanvasMenuPort } from "../node-primitives"
import { EMPTY_STYLING_DRAFT, STYLING_ROLE_LABELS, stylingReferencesInOrder } from "./styling-model"
import "./styling.css"

export const StylingNodeContext = createContext<{
  open: (id: string) => void
  liveJobs: Record<string, CanvasGeneratorLive>
}>({ open: () => undefined, liveJobs: {} })

export function StylingCanvasNode({ id, data, selected }: NodeProps<CanvasNode>) {
  const { open, liveJobs } = useContext(StylingNodeContext)
  const draft = data.styling ?? EMPTY_STYLING_DRAFT
  const references = stylingReferencesInOrder(draft.references)
  const latest = draft.jobs.map((job) => liveJobs[job.id]).find(Boolean)
  const activeCount = draft.jobs.filter((job) => liveJobs[job.id] && isCanvasJobActive(liveJobs[job.id].status)).length
  const label = data.label || "造型工作台"
  return <div className={`canvas-node canvas-card styling-node${selected ? " is-selected" : ""}`}
    onDoubleClick={(event) => { event.stopPropagation(); open(id) }}>
    <div className="canvas-card-heading">
      <span className="canvas-card-label"><Shirt size={14} /><strong title={label}>{label}</strong></span>
      {activeCount > 0 && <span className="styling-node-status">生成中 · {activeCount} 组</span>}
      {!activeCount && latest && <span className="styling-node-status">{canvasJobStatusLabel(latest.status)}</span>}
    </div>
    <div className="styling-node-references">
      {references.length > 0 ? references.slice(0, 4).map((reference) => (
        <div key={reference.id} className="styling-node-thumb">
          <img src={reference.previewUrl || reference.url} alt={reference.label} draggable={false} />
          <span>{STYLING_ROLE_LABELS[reference.role]}</span>
        </div>
      )) : <div className="styling-node-empty"><Shirt size={24} /><span>搭配人物、服装与姿势</span></div>}
    </div>
    <div className="styling-node-footer">
      <span>{draft.mode === "try-on" ? "试穿" : "生图"}{references.length ? ` · ${references.length} 张素材` : ""}</span>
      <Button size="small" className="nodrag nopan" icon={<Expand size={13} />} onClick={(event) => { event.stopPropagation(); open(id) }}>打开工作台</Button>
    </div>
    <CanvasMenuPort nodeId={id} />
  </div>
}
