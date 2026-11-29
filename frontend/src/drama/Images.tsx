import { useState } from 'react'
import { Button, Empty, Image, message } from 'antd'
import { FolderOpen, ImagePlus } from 'lucide-react'
import { isDesktopRuntime, revealPath } from '../standalone/desktop'
import EpisodeCoverModal from './EpisodeCoverModal'
import type { Detail, FileRef } from './api'

/** The folder action only makes sense for files that still exist on this machine. */
export function imageFolderAvailable(item: FileRef, desktop = isDesktopRuntime()) {
  return desktop && item.exists && !!item.absolutePath
}

/** Resolves to whether the shell really revealed the file; failures are reported by the button. */
export async function openImageFolder(item: FileRef, reveal: (path: string) => Promise<boolean> = revealPath) {
  return await reveal(item.absolutePath)
}

export default function Images({ images, detail, onGenerated, desktop = isDesktopRuntime(), reveal = revealPath }: {
  images: FileRef[]
  detail?: Detail
  onGenerated?: (detail: Detail) => void
  desktop?: boolean
  reveal?: (path: string) => Promise<boolean>
}) {
  const [open, setOpen] = useState(false)

  return <>
    {detail && <div className="dm-cover-toolbar">
      <div>
        <strong>抖音横竖封面</strong>
        <p className="dm-muted">用成片画面、剧本或自定义提示词生成 4:3 横版和 3:4 竖版封面。</p>
      </div>
      <Button type="primary" icon={<ImagePlus size={15} />} onClick={() => setOpen(true)}>生成封面</Button>
    </div>}
    {images.length
      ? <div className="dm-image-grid"><Image.PreviewGroup>{images.map(item => <div key={item.id} className="dm-image-card">
        <Image src={item.url || ''} alt={item.name} />
        <strong>{item.name}</strong>
        <small>{item.version}</small>
        {imageFolderAvailable(item, desktop) && <Button className="dm-image-folder" size="small" icon={<FolderOpen size={13} />}
          onClick={() => void openImageFolder(item, reveal).then(opened => {
            if (!opened) message.error(`无法打开 ${item.name} 所在文件夹，请确认文件仍在本地`)
          })}>打开所在文件夹</Button>}
      </div>)}</Image.PreviewGroup></div>
      : <div className="dm-image-grid"><Empty description="本集还没有图片和封面" /></div>}

    {open && detail && <EpisodeCoverModal key={`${detail.projectId}-${detail.episode}`} detail={detail}
      onClose={() => setOpen(false)} onGenerated={onGenerated} />}
  </>
}
