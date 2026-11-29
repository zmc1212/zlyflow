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

/**
 * Tauri resolves a unit-returning command with `null`, so the resolved value
 * cannot tell success from failure. Shell actions report a plain boolean and
 * only treat a rejected invoke (missing command, denied capability, missing
 * path) as failure.
 */
async function runShellAction(command: string, path: string): Promise<boolean> {
  if (!isDesktopRuntime()) return false
  try {
    const { invoke } = await import("@tauri-apps/api/core")
    await invoke(command, { path })
    return true
  } catch {
    return false
  }
}

export const pickMediaFiles = () =>
  invokeCommand<string[]>("pick_media_files")
export const pickMediaFolder = () =>
  invokeCommand<string>("pick_media_folder")
export const pickDirectory = (title?: string) =>
  invokeCommand<string>("pick_directory", { title })
export const revealPath = (path: string) =>
  runShellAction("reveal_path", path)
export const openPath = (path: string) =>
  runShellAction("open_path", path)
