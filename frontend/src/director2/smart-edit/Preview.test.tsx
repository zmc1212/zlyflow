import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import Preview from "./Preview"
import { blankDocument, makeClip } from "./model"

describe("title and caption preview", () => {
  it("composites independent title and caption lanes at the same playhead", () => {
    const doc = blankDocument()
    doc.settings.ratio = "9:16"
    doc.clips.push({ ...makeClip(doc, undefined, 0, "title"), text: "顶部常驻标题" })
    doc.clips.push({ ...makeClip(doc, undefined, 1), text: "这一刻的对白字幕" })
    const render = (time: number) => renderToStaticMarkup(<Preview doc={doc} time={time} playing={false} onTime={() => {}} onPlay={() => {}} onProbe={() => {}} />)
    expect(render(0)).toContain("顶部常驻标题")
    expect(render(0)).not.toContain("这一刻的对白字幕")
    expect(render(1.5)).toContain("顶部常驻标题")
    expect(render(1.5)).toContain("这一刻的对白字幕")
  })
})
