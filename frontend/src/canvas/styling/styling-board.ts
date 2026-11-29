import { fetchCanvasReferenceFile } from "../canvas-generation"
import { downloadBlob } from "../../editing/api"
import { STYLING_ROLE_LABELS, type StylingReference } from "./styling-model"

export async function downloadStylingBoard(title: string, references: readonly StylingReference[]) {
  if (!references.length) return
  const cardWidth = 260
  const cardHeight = 304
  const gap = 16
  const header = 68
  const columns = Math.min(4, references.length)
  const rows = Math.ceil(references.length / columns)
  const canvas = document.createElement("canvas")
  canvas.width = columns * (cardWidth + gap) + gap
  canvas.height = header + rows * (cardHeight + gap) + gap
  const context = canvas.getContext("2d")
  if (!context) throw new Error("浏览器无法绘制参考拼图")
  const font = 'system-ui, "Microsoft YaHei", sans-serif'
  context.fillStyle = "#f4f5f7"
  context.fillRect(0, 0, canvas.width, canvas.height)
  context.fillStyle = "#181c22"
  context.font = `bold 23px ${font}`
  context.textBaseline = "middle"
  context.fillText(title, gap, header / 2, canvas.width - gap * 2)

  for (const [index, reference] of references.entries()) {
    const left = gap + (index % columns) * (cardWidth + gap)
    const top = header + Math.floor(index / columns) * (cardHeight + gap)
    const img = await createImageBitmap(await fetchCanvasReferenceFile(reference.url, index + 1))
    try {
      const maxWidth = cardWidth - gap
      const maxHeight = cardHeight - 74
      const scale = Math.min(maxWidth / img.width, maxHeight / img.height)
      const width = img.width * scale
      const height = img.height * scale
      context.fillStyle = "#fff"
      context.fillRect(left, top, cardWidth, cardHeight)
      context.drawImage(img, left + (cardWidth - width) / 2, top + (maxHeight - height) / 2 + 12, width, height)
      context.fillStyle = "#181c22"
      context.font = `bold 14px ${font}`
      context.fillText(`${index + 1}. ${STYLING_ROLE_LABELS[reference.role]}${reference.angle ? ` · ${reference.angle}` : ""}`,
        left + 14, top + cardHeight - 42, cardWidth - 28)
      context.fillStyle = "#414956"
      context.font = `14px ${font}`
      context.fillText(reference.label, left + 14, top + cardHeight - 20, cardWidth - 28)
    } finally {
      img.close()
    }
  }
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"))
  if (!blob) throw new Error("参考拼图编码失败")
  downloadBlob(blob, `${title.replace(/[\\/:*?"<>|]/g, "_")}-参考拼图.png`)
}
