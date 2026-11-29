import { useCallback, useEffect, useRef, useState } from 'react'
import { message } from 'antd'
import { errorText } from './api'

/** 布尔 busy 异步动作的统一样板：busy 时直接拒绝并发调用，失败统一 message.error(errorText)。
 *  组件卸载后不再 setState；run 返回是否成功执行（并发拒绝与失败都返回 false）。 */
export function useAsyncAction(): { busy: boolean; run: (action: () => Promise<void>, options?: { success?: string }) => Promise<boolean> } {
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const run = useCallback(async (action: () => Promise<void>, options?: { success?: string }) => {
    if (busyRef.current) return false
    busyRef.current = true
    if (mounted.current) setBusy(true)
    try {
      await action()
      if (options?.success) message.success(options.success)
      return true
    } catch (e) {
      message.error(errorText(e))
      return false
    } finally {
      busyRef.current = false
      if (mounted.current) setBusy(false)
    }
  }, [])
  return { busy, run }
}
