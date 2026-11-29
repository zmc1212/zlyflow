import { useEffect, useRef, useState, type VideoHTMLAttributes } from 'react'

/** A <video> that only starts loading once it scrolls near the viewport, so a wall of
 *  thumbnails does not fire dozens of metadata requests at once. Keeps the same element
 *  (with no src) before that, preserving layout and existing video styling. */
export default function LazyVideo({ src, ...rest }: VideoHTMLAttributes<HTMLVideoElement> & { src?: string }) {
  const holder = useRef<HTMLVideoElement>(null)
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    const node = holder.current
    if (!node || typeof IntersectionObserver === 'undefined') { setVisible(true); return }
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect() }
    }, { rootMargin: '300px' })
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  return <video ref={holder} {...rest} src={visible ? src || undefined : undefined} />
}
