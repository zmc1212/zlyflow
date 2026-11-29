import { Alert, Button, Input, Modal, Space } from "antd"
import { ExternalLink, Upload } from "lucide-react"
import { useId, useRef, useState } from "react"
import {
  importPoseWearOutfit, parsePoseWearOutfitLink, poseWearOutfitCatalogId, POSEWEAR_COSTUME_URL,
} from "./posewear-catalog"
import type { StylingReference } from "./styling-model"

export default function PoseWearOutfitPicker({ csrfToken, references, replaceId, onImport, onUpload, onClose }: {
  csrfToken: string
  references: readonly StylingReference[]
  replaceId?: string
  onImport: (reference: StylingReference) => void
  onUpload: () => void
  onClose: () => void
}) {
  const linkId = useId()
  const [link, setLink] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const importing = useRef(false)

  const importSelection = async () => {
    if (importing.current || !csrfToken || !link.trim()) return
    importing.current = true
    setError("")
    setBusy(true)
    try {
      const outfit = parsePoseWearOutfitLink(link)
      const catalogId = poseWearOutfitCatalogId(outfit)
      if (references.some((reference) => reference.id !== replaceId && reference.catalogId === catalogId)) {
        throw new Error("这件 PoseWear 服装已在当前方案中")
      }
      const reference = await importPoseWearOutfit(csrfToken, outfit)
      onImport(reference)
      onClose()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "服装导入失败")
    } finally {
      importing.current = false
      setBusy(false)
    }
  }

  return <Modal open centered title="从 PoseWear 导入服装" width={530}
    okText={replaceId ? "替换服装" : "导入服装"} cancelText="取消"
    onOk={() => void importSelection()} onCancel={onClose}
    okButtonProps={{ disabled: !link.trim() || !csrfToken }} cancelButtonProps={{ disabled: busy }}
    confirmLoading={busy} mask={{ closable: false }} keyboard={!busy} closable={!busy}>
    <div className="styling-posewear-import">
      <div className="styling-posewear-browse">
        <Space wrap>
          <Button href={POSEWEAR_COSTUME_URL} target="_blank" rel="noopener noreferrer"
            icon={<ExternalLink size={15} />}>浏览 PoseWear 原站图库</Button>
          <Button disabled={busy || !csrfToken} icon={<Upload size={15} />} onClick={onUpload}>本地上传</Button>
        </Space>
        <p>在原站打开一件服装，点「下载原图 PNG」后可本地上传，也可以复制「分享链接」直接导入。</p>
      </div>
      <div className="styling-field">
        <label htmlFor={linkId}>单件服装链接</label>
        <Input id={linkId} autoFocus allowClear value={link} disabled={busy} maxLength={2048}
          placeholder="https://posewear.pages.dev/#costume/..."
          onChange={(event) => { setLink(event.target.value); setError("") }}
          onPressEnter={() => void importSelection()} />
      </div>
      {error && <Alert type="error" showIcon title={error} />}
    </div>
  </Modal>
}
