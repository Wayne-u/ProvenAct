import { File } from 'lucide-react'
import type { MessageAttachment } from '../../shared/types'

function sizeLabel(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function MessageAttachments({ attachments }: { attachments: MessageAttachment[] }) {
  if (!attachments.length) return null
  return (
    <div className="message-attachments">
      {attachments.map((attachment) => {
        const href = `/api/attachments/${attachment.id}/content`
        return attachment.is_image
          ? <a className="message-image" href={href} target="_blank" rel="noreferrer" key={attachment.id}><img src={href} alt={attachment.display_name} /><small>Image #{attachment.ordinal}</small></a>
          : <a className="message-file" href={href} target="_blank" rel="noreferrer" key={attachment.id}><File size={18} /><span><strong>{attachment.display_name}</strong><small>File #{attachment.ordinal} · {sizeLabel(attachment.size_bytes)}</small></span></a>
      })}
    </div>
  )
}
