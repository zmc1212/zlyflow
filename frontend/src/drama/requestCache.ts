// 模块级 GET 请求缓存：相同 key 的并发与短时重复请求共享同一次在途 promise 或最近结果。
// 透明失败：loader 抛错时不缓存错误，下一次调用重新请求；写入类操作成功后用 invalidateCache 失效。
type CacheEntry = { value: Promise<unknown>; pending: boolean; expiresAt: number }
const store = new Map<string, CacheEntry>()
const DEFAULT_TTL_MS = 30000

export function cachedGet<T>(key: string, loader: () => Promise<T>, ttlMs = DEFAULT_TTL_MS): Promise<T> {
  const hit = store.get(key)
  // 在途请求始终共享；已完成的结果只在 TTL 内复用。
  if (hit && (hit.pending || hit.expiresAt > Date.now())) return hit.value as Promise<T>
  const request = loader()
  const entry: CacheEntry = { value: request, pending: true, expiresAt: 0 }
  store.set(key, entry)
  request.then(
    // 失效或换新请求后 entry 已不在缓存位，旧 promise 的落定不回写。
    () => { if (store.get(key) === entry) { entry.pending = false; entry.expiresAt = Date.now() + ttlMs } },
    () => { if (store.get(key) === entry) store.delete(key) })
  return request
}

export function invalidateCache(prefix?: string): void {
  if (prefix === undefined) { store.clear(); return }
  for (const key of [...store.keys()]) if (key.startsWith(prefix)) store.delete(key)
}
