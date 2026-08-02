import { useCallback, useEffect, useRef, useState } from 'react'
import type { FollowUpAttachment } from '../../shared/types'

const MAX_FILES = 10
const MAX_TOTAL_BYTES = 200 * 1024 * 1024
const MAX_IMAGE_BYTES = 10 * 1024 * 1024
const visualTypes = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp'])

export interface LocalDraftAttachment {
  source: 'local'
  id: string
  ordinal: number
  file: File
  previewUrl: string | null
  isImage: boolean
}

export interface StoredDraftAttachment {
  source: 'stored'
  id: string
  ordinal: number
  displayName: string
  sizeBytes: number
  mimeType: string
  isImage: boolean
  previewUrl: null
}

export type DraftAttachment = LocalDraftAttachment | StoredDraftAttachment

export const attachmentName = (item: DraftAttachment) => (
  item.source === 'local' ? item.file.name : item.displayName
)
export const attachmentSize = (item: DraftAttachment) => (
  item.source === 'local' ? item.file.size : item.sizeBytes
)

export function useDraftAttachments() {
  const [attachments, setAttachments] = useState<DraftAttachment[]>([])
  const nextOrdinal = useRef(1)
  const previews = useRef(new Set<string>())

  const revoke = useCallback((value: DraftAttachment) => {
    if (!value.previewUrl) return
    URL.revokeObjectURL(value.previewUrl)
    previews.current.delete(value.previewUrl)
  }, [])

  const addFiles = useCallback((incoming: File[]) => {
    if (attachments.length + incoming.length > MAX_FILES) {
      return `每条消息最多添加 ${MAX_FILES} 个附件`
    }
    const total = attachments.reduce((sum, item) => sum + attachmentSize(item), 0)
      + incoming.reduce((sum, file) => sum + file.size, 0)
    if (total > MAX_TOTAL_BYTES) return '单条消息的附件总大小不能超过 200 MB'
    const oversized = incoming.find((file) => visualTypes.has(file.type) && file.size > MAX_IMAGE_BYTES)
    if (oversized) return `图片“${oversized.name}”不能超过 10 MB`
    const added = incoming.map((file) => {
      const isImage = visualTypes.has(file.type)
      const previewUrl = isImage ? URL.createObjectURL(file) : null
      if (previewUrl) previews.current.add(previewUrl)
      return {
        source: 'local' as const,
        id: crypto.randomUUID(),
        ordinal: nextOrdinal.current++,
        file,
        previewUrl,
        isImage,
      }
    })
    setAttachments([...attachments, ...added])
    return ''
  }, [attachments])

  const removeAttachment = useCallback((id: string) => {
    setAttachments((current) => {
      const removed = current.find((item) => item.id === id)
      if (removed) revoke(removed)
      return current.filter((item) => item.id !== id)
    })
  }, [revoke])

  const clearAttachments = useCallback(() => {
    setAttachments((current) => {
      current.forEach(revoke)
      return []
    })
    nextOrdinal.current = 1
  }, [revoke])

  const restoreAttachments = useCallback((stored: FollowUpAttachment[]) => {
    setAttachments((current) => {
      current.forEach(revoke)
      return stored.map((item) => ({
        source: 'stored' as const,
        id: item.id,
        ordinal: item.ordinal,
        displayName: item.display_name,
        sizeBytes: item.size_bytes,
        mimeType: item.mime_type,
        isImage: item.is_image,
        previewUrl: null,
      }))
    })
    nextOrdinal.current = Math.max(0, ...stored.map((item) => item.ordinal)) + 1
  }, [revoke])

  useEffect(() => () => {
    previews.current.forEach((url) => URL.revokeObjectURL(url))
    previews.current.clear()
  }, [])

  return { attachments, addFiles, removeAttachment, clearAttachments, restoreAttachments }
}
