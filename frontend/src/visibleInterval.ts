/** setInterval that pauses while the document is hidden, so background polling stops
 *  hitting the local backend when the manager window is minimized or covered. Fires
 *  once on becoming visible again so the view catches up immediately. Returns a stop
 *  function with the same cleanup shape as clearInterval. */
export function setVisibleInterval(callback: () => void, intervalMs: number): () => void {
  const tick = () => { if (!document.hidden) callback() }
  const timer = window.setInterval(tick, intervalMs)
  const onVisibility = () => { if (!document.hidden) tick() }
  document.addEventListener('visibilitychange', onVisibility)
  return () => {
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', onVisibility)
  }
}
