import { describe, expect, it } from "vitest"
import { blankDocument, makeClip } from "./model"
import { replaceAutomaticSubtitles, transcriptSubtitleCues, AUTOMATIC_SUBTITLE_ORIGIN } from "./subtitle-timing"
import type { MediaTranscript } from "./api"

const transcript = (items: MediaTranscript["items"]): MediaTranscript => ({
  status: "succeeded",
  items,
})

describe("automatic subtitle timing", () => {
  it("maps source segment intervals through trim, speed and repeated timeline spans", () => {
    const cues = transcriptSubtitleCues(transcript([
      {
        asset_id: "a1",
        name: "配音",
        kind: "audio",
        duration: 5,
        status: "succeeded",
        segments: [
          { id: "before", start: 0.5, end: 2, text: "开头" },
          { id: "middle", start: 2, end: 4, text: "中段" },
          { id: "tail", start: 4.5, end: 6, text: "尾段" },
        ],
        segment_count: 3,
        audio_seconds: 5,
        spans: [
          { clip_id: "c1", timeline_start: 10, timeline_duration: 2, in_point: 1, speed: 2 },
          { clip_id: "c2", timeline_start: 20, timeline_duration: 1, in_point: 0, speed: 1 },
        ],
      },
      {
        asset_id: "failed",
        name: "失败素材",
        kind: "audio",
        duration: 5,
        status: "failed",
        segments: [{ id: "ignored", start: 0, end: 1, text: "不应出现" }],
        segment_count: 1,
        audio_seconds: 0,
        spans: [{ clip_id: "c3", timeline_start: 0, timeline_duration: 1, in_point: 0, speed: 1 }],
      },
    ]), 24)

    expect(cues).toEqual([
      { start: 10, end: 10.5, text: "开头" },
      { start: 10.5, end: 11.5, text: "中段" },
      { start: 11.75, end: 12, text: "尾段" },
      { start: 20.5, end: 21, text: "开头" },
    ])
  })

  it("replaces only automatic subtitles, preserves manual text and keeps cue times", () => {
    const doc = blankDocument()
    const manual = makeClip(doc, undefined, 5, "text")
    Object.assign(manual, { start: 5, duration: 1, text: "手工字幕" })
    const oldAutomatic = makeClip(doc, undefined, 0, "text")
    Object.assign(oldAutomatic, {
      start: 0,
      duration: 3,
      text: "旧自动字幕",
      origin: AUTOMATIC_SUBTITLE_ORIGIN,
    })
    doc.clips = [manual, oldAutomatic]

    const result = replaceAutomaticSubtitles(doc, [
      { start: 0, end: 1, text: "新自动一" },
      { start: 1.5, end: 2.25, text: "新自动二" },
      { start: 5.25, end: 6, text: "与手工重叠" },
    ])

    expect(result.replacedCount).toBe(1)
    expect(result.addedCount).toBe(2)
    expect(result.skippedCount).toBe(1)
    expect(result.document.clips.filter((clip) => clip.origin === AUTOMATIC_SUBTITLE_ORIGIN).map((clip) => ({
      start: clip.start,
      duration: clip.duration,
      text: clip.text,
    }))).toEqual([
      { start: 0, duration: 1, text: "新自动一" },
      { start: 1.5, duration: 0.75, text: "新自动二" },
    ])
    expect(result.document.clips.find((clip) => clip.text === "手工字幕")).toBe(manual)

    const repeated = replaceAutomaticSubtitles(result.document, [
      { start: 0, end: 1, text: "新自动一" },
      { start: 1.5, end: 2.25, text: "新自动二" },
      { start: 5.25, end: 6, text: "与手工重叠" },
    ])
    expect(repeated.document.clips).toHaveLength(result.document.clips.length)
    expect(repeated.replacedCount).toBe(2)
    expect(repeated.addedCount).toBe(2)
  })

  it("limits automatic subtitle cues without shifting later timestamps", () => {
    const cues = transcriptSubtitleCues(transcript([
      {
        asset_id: "a1",
        name: "配音",
        kind: "audio",
        duration: 4,
        status: "succeeded",
        segments: [
          { id: "0", start: 0, end: 1, text: "第一句" },
          { id: "1", start: 1, end: 2, text: "第二句" },
        ],
        segment_count: 2,
        audio_seconds: 4,
        spans: [{ clip_id: "c1", timeline_start: 0, timeline_duration: 4, in_point: 0, speed: 1 }],
      },
    ]), 24, 1)
    expect(cues).toEqual([{ start: 0, end: 1, text: "第一句" }])
  })

  it("does not extend a rounded one-frame minimum beyond a span end", () => {
    const cues = transcriptSubtitleCues(transcript([
      {
        asset_id: "a1",
        name: "边界素材",
        kind: "audio",
        duration: 1,
        status: "succeeded",
        segments: [{ id: "tail", start: 0.999, end: 1, text: "尾部短句" }],
        segment_count: 1,
        audio_seconds: 1,
        spans: [{ clip_id: "c1", timeline_start: 10, timeline_duration: 1, in_point: 0, speed: 1 }],
      },
    ]), 24)
    expect(cues).toEqual([])
  })
})
