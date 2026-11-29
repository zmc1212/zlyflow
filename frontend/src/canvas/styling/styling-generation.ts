import {
  canvasWorkflowReferenceKinds, fetchCanvasReferenceFile, submitCanvasJob,
  type CanvasJob, type CanvasOptionValue, type CanvasWorkflowMode,
} from "../canvas-generation"
import type { StylingTask } from "./styling-model"

export function stylingImageWorkflows(modes: readonly CanvasWorkflowMode[]) {
  return modes.filter((mode) => mode.available !== false && mode.media_type === "image"
    && mode.catalog_group !== "image_edit"
    && (mode.reference_mode === "collection" || mode.reference_mode === "none" || !mode.reference_mode))
}

export function stylingWorkflowIssue(mode: CanvasWorkflowMode, tasks: readonly StylingTask[]): string | null {
  const min = mode.min_references ?? 0
  const max = mode.max_references ?? 0
  for (const [index, task] of tasks.entries()) {
    const count = task.references.length
    if (count < min || count > max) {
      const group = tasks.length > 1 ? `第 ${index + 1} 组` : "本方案"
      const range = min === max ? `需要 ${min} 张` : `支持 ${min}–${max} 张`
      return `${mode.name}${range}参考图，${group}有 ${count} 张`
    }
    if (canvasWorkflowReferenceKinds(mode, count).some((kind) => kind !== "image")) {
      return `${mode.name} 的参考位需要其他媒体类型`
    }
  }
  return null
}

export async function submitStylingTasks({
  csrfToken, title, mode, options, tasks, onSubmitted,
}: {
  csrfToken: string
  title: string
  mode: CanvasWorkflowMode
  options: Record<string, CanvasOptionValue>
  tasks: readonly StylingTask[]
  onSubmitted: (job: CanvasJob, label: string) => void
}): Promise<number> {
  const files = new Map<string, File>()
  // Read each shared image once and finish reading before any billable job is submitted.
  for (const task of tasks) {
    for (const [index, reference] of task.references.entries()) {
      if (files.has(reference.url)) continue
      try {
        files.set(reference.url, await fetchCanvasReferenceFile(reference.url, index + 1))
      } catch (failure) {
        throw new Error(`「${reference.label}」读取失败。 ${failure instanceof Error ? failure.message : ""}`.trim())
      }
    }
  }
  let submitted = 0
  for (const task of tasks) {
    let job: CanvasJob
    try {
      job = await submitCanvasJob(csrfToken, {
        mode: mode.id,
        prompt: task.prompt,
        options,
        references: task.references.map((reference) => files.get(reference.url)!),
        title: `${title} · ${task.label}`.slice(0, 60),
      })
    } catch (failure) {
      const reason = failure instanceof Error ? failure.message : "生成请求失败"
      throw new Error(submitted ? `已提交 ${submitted} 组，「${task.label}」提交返回错误。 ${reason}` : reason)
    }
    submitted += 1
    onSubmitted(job, task.label)
  }
  return submitted
}
