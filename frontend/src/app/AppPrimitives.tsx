import { CircleAlert, LoaderCircle, X } from 'lucide-react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'

export function PageHeader({ eyebrow, title, description, actions }: { eyebrow: string; title: string; description: string; actions?: ReactNode }) {
  return (
    <header className="page-header">
      <div><span className="eyebrow">{eyebrow}</span><h1>{title}</h1><p>{description}</p></div>
      {actions && <div className="header-actions">{actions}</div>}
    </header>
  )
}

export function StatusBadge({ status }: { status: string }) {
  const labels: Record<string, string> = { queued: '等待', running: '处理中', canceling: '取消中', canceled: '已取消', succeeded: '完成', failed: '失败', draft: '草稿', approved: '已审核' }
  return <span className={`status-badge ${status}`}>{labels[status] || status}</span>
}

export function Modal({ title, children, onClose, className = '', backdropClassName = '' }: { title: string; children: ReactNode; onClose: () => void; className?: string; backdropClassName?: string }) {
  return createPortal(
    <div className={`modal-backdrop ${backdropClassName}`} onMouseDown={onClose}><div className={`modal ${className}`} role="dialog" aria-modal="true" aria-label={title} onMouseDown={(event) => event.stopPropagation()}><div className="modal-head"><h2>{title}</h2><button className="icon-button" aria-label={`关闭${title}`} onClick={onClose}><X size={19} /></button></div>{children}</div></div>,
    document.body,
  )
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return <div className="error-note"><CircleAlert size={16} />{children}</div>
}

export function Loading({ label }: { label: string }) {
  return <div className="full-loading"><LoaderCircle className="spin" /><span>{label}</span></div>
}
