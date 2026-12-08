import { useState } from 'react'
import { Modal } from 'antd'
import type { KnowledgeAsset } from './types'

export default function KnowledgeImagePreview({ asset, sourceId, version, compact = false }: {
  asset: KnowledgeAsset
  sourceId?: string
  version?: number
  compact?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [unavailable, setUnavailable] = useState(false)
  const [originalUnavailable, setOriginalUnavailable] = useState(false)
  const filename = asset.asset_filename
  if (!asset.media_type?.startsWith('image/') || !filename || !sourceId || version === undefined) return null
  const url = `/api/v1/knowledge/sources/${encodeURIComponent(sourceId)}/versions/${version}/files/${encodeURIComponent(filename)}`
  return <>
    {unavailable ? <small className="evidence-image-unavailable">图片预览暂不可用</small> : (
      <button type="button" className={`evidence-image${compact ? ' evidence-image--compact' : ''}`}
        onClick={() => { setOriginalUnavailable(false); setOpen(true) }} aria-label={`放大原图 ${filename}`}>
        <img src={`${url}?thumbnail=true`} alt={filename} loading="lazy" onError={() => setUnavailable(true)} />
      </button>
    )}
    <Modal title={`原图预览 · ${filename}`} open={open} footer={null}
      onCancel={() => setOpen(false)} width="min(880px, 96vw)" destroyOnHidden>
      {open && (originalUnavailable ? <p role="status">原图暂不可用</p> : (
        <img className="evidence-image-original" src={url} alt={filename} onError={() => setOriginalUnavailable(true)} />
      ))}
    </Modal>
  </>
}
