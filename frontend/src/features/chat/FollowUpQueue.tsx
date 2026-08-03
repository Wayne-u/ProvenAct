import { CornerDownRight, ListTodo, Pencil, Trash2 } from 'lucide-react'
import type { FollowUp } from '../../shared/types'
import './followUpQueue.css'

export function FollowUpQueue({
  items,
  busyId,
  canEdit,
  canSteer,
  onSteer,
  onEdit,
  onDelete,
}: {
  items: FollowUp[]
  busyId: string | null
  canEdit: boolean
  canSteer: boolean
  onSteer: (id: string) => void
  onEdit: (id: string) => void
  onDelete: (id: string) => void
}) {
  if (!items.length) return null
  const blocked = Boolean(busyId)
  return (
    <div className="followup-queue" aria-label="排队消息">
      {items.map((item, index) => {
        const label = item.composer_text.trim()
          || item.attachments.map((attachment) => attachment.display_name).join('、')
        const steering = item.mode === 'steer'
        return (
          <div className={`followup-row${item.status === 'editing' ? ' editing' : ''}${steering ? ' steering' : ''}`} key={item.id}>
            <span className="followup-index" title={steering ? '等待引导生效' : `第 ${index + 1} 条排队消息`}>{steering ? <CornerDownRight size={13} /> : <ListTodo size={13} />}</span>
            <span className="followup-text" title={label}>{steering ? `等待引导生效 · ${label}` : label}</span>
            {steering ? <span className="followup-pending">等待生效</span> : <div className="followup-actions">
              <button className="followup-steer" type="button" title="引导当前运行" aria-label={`引导：${label}`} disabled={blocked || !canSteer || item.status === 'editing'} onClick={() => onSteer(item.id)}><CornerDownRight size={14} /><span>引导</span></button>
              <button type="button" title={canEdit ? '撤回输入框编辑' : '请先处理当前草稿'} aria-label={`编辑：${label}`} disabled={blocked || !canEdit || item.status === 'editing'} onClick={() => onEdit(item.id)}><Pencil size={13} /></button>
              <button type="button" title="删除排队消息" aria-label={`删除：${label}`} disabled={blocked} onClick={() => onDelete(item.id)}><Trash2 size={13} /></button>
            </div>}
          </div>
        )
      })}
    </div>
  )
}
