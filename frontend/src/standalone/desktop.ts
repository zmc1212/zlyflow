/** Bridge to the Tauri shell; every helper is a no-op in a plain browser. */
export function isDesktopRuntime() {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window
}

async function invokeCommand<T>(
  command: string,
  args?: Record<string, unknown>
): Promise<T | null> {
  if (!isDesktopRuntime()) return null
  try {
    const { invoke } = await import("@tauri-apps/api/core")
    return await invoke<T | null>(command, args)
  } catch {
    return null
  }
}

export const pickMediaFiles = () =>
  invokeCommand<string[]>("pick_media_files")
export const pickMediaFolder = () =>
  invokeCommand<string>("pick_media_folder")
export const pickDirectory = (title?: string) =>
  invokeCommand<string>("pick_directory", { title })
export const revealPath = (path: string) =>
  invokeCommand<void>("reveal_path", { path })
export const openPath = (path: string) =>
  invokeCommand<void>("open_path", { path })
