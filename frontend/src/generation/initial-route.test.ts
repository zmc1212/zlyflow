import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { PATHS } from "../paths"
import {
  LAST_GENERATE_MEDIA_STORAGE_PREFIX, initialGeneratePath, readLastGenerateMedia, rememberGenerateMedia,
} from "./initial-route"

function memoryStorage() {
  const entries = new Map<string, string>()
  return {
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: (key: string, value: string) => { entries.set(key, String(value)) },
    removeItem: (key: string) => { entries.delete(key) },
    clear: () => entries.clear(),
    key: (index: number) => [...entries.keys()][index] ?? null,
    get length() { return entries.size },
    entries,
  }
}

let store: ReturnType<typeof memoryStorage>

beforeEach(() => {
  store = memoryStorage()
  vi.stubGlobal("localStorage", store)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("initial generate route", () => {
  it("defaults to video without a record", () => {
    expect(readLastGenerateMedia("user-1")).toBeNull()
    expect(initialGeneratePath("user-1")).toBe(PATHS.generateVideo)
  })

  it("lands on the last used media type per account", () => {
    rememberGenerateMedia("user-1", "image")
    rememberGenerateMedia("user-2", "video")
    expect(initialGeneratePath("user-1")).toBe(PATHS.generateImage)
    expect(initialGeneratePath("user-2")).toBe(PATHS.generateVideo)
    expect(store.getItem(`${LAST_GENERATE_MEDIA_STORAGE_PREFIX}user-1`)).toBe("image")
  })

  it("ignores unknown values and missing users", () => {
    store.setItem(`${LAST_GENERATE_MEDIA_STORAGE_PREFIX}user-1`, "audio")
    expect(initialGeneratePath("user-1")).toBe(PATHS.generateVideo)
    expect(initialGeneratePath(null)).toBe(PATHS.generateVideo)
    rememberGenerateMedia(null, "image")
    expect(store.length).toBe(1)
  })

  it("keeps working when storage is unavailable", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => { throw new Error("blocked") },
      setItem: () => { throw new Error("blocked") },
    })
    expect(() => rememberGenerateMedia("user-1", "image")).not.toThrow()
    expect(initialGeneratePath("user-1")).toBe(PATHS.generateVideo)
  })
})
