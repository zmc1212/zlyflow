import type { MediaTranscript, TranscriptSegment, TranscriptSpan } from "./api"
import { frame, makeClip, type EditClip, type EditDocument } from "./model"

export const AUTOMATIC_SUBTITLE_ORIGIN = "auto_subtitle" as const

export type AutomaticSubtitleCue = {
  start: number
  end: number
  text: string
}

export type AutomaticSubtitleResult = {
  document: EditDocument
  addedCount: number
  skippedCount: number
  replacedCount: number
}

const finite = (value: unknown, fallback = 0) => {
  const number = typeof value === "number" ? value : Number(value)
  return Number.isFinite(number) ? number : fallback
}

/**
 * 将转写的源媒体时间映射到时间线上的每个可听 span。
 *
 * segment 的 start/end 是素材源时间；span 的 timeline_start、in_point、speed
 * 把它投影到输出时间线。一个素材被重复铺轨时，同一段语音会分别落到每个 span，
 * 但不会把超出 span 的部分继续显示到相邻片段。
 */
export function transcriptSubtitleCues(
  transcript: MediaTranscript,
  fps: number,
  limit = 120,
): AutomaticSubtitleCue[] {
  const cues: AutomaticSubtitleCue[] = []
  const seen = new Set<string>()
  for (const item of transcript.items || []) {
    if (item.status !== "succeeded") continue
    for (const span of item.spans || []) {
      const timelineStart = finite(span.timeline_start)
      const timelineDuration = Math.max(0, finite(span.timeline_duration))
      const inPoint = Math.max(0, finite(span.in_point))
      const speed = finite(span.speed, 1) > 0 ? finite(span.speed, 1) : 1
      const sourceEnd = inPoint + timelineDuration * speed
      const timelineEnd = timelineStart + timelineDuration
      if (timelineDuration <= 0 || sourceEnd <= inPoint) continue
      for (const segment of item.segments || []) {
        const text = segment.text.trim().slice(0, 60)
        const segmentStart = finite(segment.start)
        const segmentEnd = finite(segment.end)
        if (!text || segmentEnd <= segmentStart) continue
        const sourceStart = Math.max(segmentStart, inPoint)
        const sourceStop = Math.min(segmentEnd, sourceEnd)
        if (sourceStop <= sourceStart) continue
        const start = frame(timelineStart + (sourceStart - inPoint) / speed, fps)
        const end = frame(
          Math.min(timelineStart + timelineDuration, timelineStart + (sourceStop - inPoint) / speed),
          fps,
        )
        // Keep the one-frame minimum inside the source span. Rounding a tiny
        // segment at the very end to `start === timelineEnd` must be skipped,
        // not extended into the next clip.
        const availableFrames = Math.floor((timelineEnd - start) * fps + 0.000000001)
        if (availableFrames < 1) continue
        const requestedFrames = Math.round((end - start) * fps)
        const durationFrames = Math.min(availableFrames, Math.max(1, requestedFrames))
        const normalizedEnd = start + durationFrames / fps
        const key = `${start}|${normalizedEnd}|${text}`
        if (seen.has(key)) continue
        seen.add(key)
        cues.push({ start, end: normalizedEnd, text })
        if (cues.length >= limit) return cues
      }
    }
  }
  return cues.sort((left, right) => left.start - right.start || left.end - right.end)
}

function overlaps(left: EditClip, right: EditClip): boolean {
  return left.start < right.start + right.duration - 0.001
    && right.start < left.start + left.duration - 0.001
}

function makeAutomaticSubtitleClip(doc: EditDocument, cue: AutomaticSubtitleCue): EditClip {
  const start = frame(Math.max(0, cue.start), doc.settings.fps)
  const end = Math.max(start + 1 / doc.settings.fps, frame(Math.max(cue.end, cue.start), doc.settings.fps))
  const clip = makeClip(doc, undefined, start, "text")
  return {
    ...clip,
    start,
    duration: frame(end - start, doc.settings.fps),
    text: cue.text,
    font_size: 56,
    y: 36,
    origin: AUTOMATIC_SUBTITLE_ORIGIN,
  }
}

/**
 * 替换上一次自动字幕，同时保留手工文字。
 *
 * 自动字幕不能挤开其它字幕来“找空位”，否则会失去转写的时间依据；与手工文字
 * 或已经放置的自动字幕冲突时跳过该 cue，保持文档始终满足同轨不重叠约束。
 */
export function replaceAutomaticSubtitles(
  doc: EditDocument,
  cues: AutomaticSubtitleCue[],
): AutomaticSubtitleResult {
  const previousAuto = doc.clips.filter((clip) => clip.origin === AUTOMATIC_SUBTITLE_ORIGIN)
  const retained = doc.clips.filter((clip) => clip.origin !== AUTOMATIC_SUBTITLE_ORIGIN)
  const occupied = retained.filter((clip) => clip.track === "text")
  const added: EditClip[] = []
  let skippedCount = 0
  const sorted = [...cues].sort((left, right) => left.start - right.start || left.end - right.end)
  for (const cue of sorted) {
    const clip = makeAutomaticSubtitleClip({ ...doc, clips: [...retained, ...added] }, cue)
    if (occupied.some((item) => overlaps(item, clip))) {
      skippedCount += 1
      continue
    }
    added.push(clip)
    occupied.push(clip)
  }
  return {
    document: { ...doc, clips: [...retained, ...added] },
    addedCount: added.length,
    skippedCount,
    replacedCount: previousAuto.length,
  }
}

// Keep these type references visible to TypeScript when the API evolves its transcript shape.
export type { TranscriptSegment, TranscriptSpan }
