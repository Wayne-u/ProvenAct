import { File, Image, X } from 'lucide-react'
import { attachmentName, attachmentSize, type DraftAttachment } from './useDraftAttachments'

function sizeLabel(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function AttachmentTray({
  attachments,
  onRemove,
}: {
  attachments: DraftAttachment[]
  onRemove: (id: string) => void
}) {
  if (!attachments.length) return null
  return (
    <div className="composer-attachments">
      {attachments.map((attachment) => (
        <div className="composer-attachment" key={attachment.id}>
          {attachment.previewUrl
            ? <img src={attachment.previewUrl} alt="" />
            : <span>{attachment.isImage ? <Image size={18} /> : <File size={18} />}</span>}
          <div>
            <strong>{attachmentName(attachment)}</strong>
            <small>#{attachment.ordinal} · {sizeLabel(attachmentSize(attachment))}</small>
          </div>
          <button type="button" aria-label={`移除 ${attachmentName(attachment)}`} onClick={() => onRemove(attachment.id)}>
            <X size={13} />
          </button>
        </div>
      ))}
    </div>
  )
}
