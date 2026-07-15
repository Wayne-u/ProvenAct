import { ChevronLeft, Folder, FolderCode, HardDrive } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import { browseWorkspace, getWorkspaceRoots } from '../../shared/api'
import type { WorkspaceBrowse } from '../../shared/types'

export function WorkspacePicker({ value, disabled, onChange }: {
  value: string | null
  disabled: boolean
  onChange: (value: string | null) => void
}) {
  const [open, setOpen] = useState(false)
  const [roots, setRoots] = useState<string[]>([])
  const [listing, setListing] = useState<WorkspaceBrowse | null>(null)
  const [error, setError] = useState('')

  const browse = async (path: string) => {
    setError('')
    try {
      setListing(await browseWorkspace(path))
    } catch (reason) {
      setError((reason as Error).message)
    }
  }

  useEffect(() => {
    if (!open) return
    setError('')
    void getWorkspaceRoots().then(({ roots: items }) => {
      setRoots(items)
      const initial = value || items[0]
      if (initial) void browse(initial)
    }).catch((reason) => setError((reason as Error).message))
  }, [open, value])

  return (
    <>
      <button type="button" className={`workspace-picker-trigger${value ? ' active' : ''}`} disabled={disabled} onClick={() => setOpen(true)} title={value || '选择代码工作区'}>
        <FolderCode size={14} /><span>{value ? '代码工作区' : '选择工作区'}</span>
      </button>
      {open && <Modal title="选择代码工作区" onClose={() => setOpen(false)}>
        <div className="workspace-picker">
          {listing ? (
            <>
              <div className="workspace-picker-path">
                <button type="button" disabled={!listing.parent} onClick={() => listing.parent && void browse(listing.parent)} aria-label="上一级"><ChevronLeft size={15} /></button>
                <code title={listing.path}>{listing.path}</code>
              </div>
              <div className="workspace-directory-list">
                {listing.directories.map((item) => <button type="button" key={item.path} onClick={() => void browse(item.path)}><Folder size={15} />{item.name}</button>)}
                {!listing.directories.length && <p>当前目录没有可浏览的子目录。</p>}
              </div>
            </>
          ) : (
            <div className="workspace-root-list">{roots.map((root) => <button type="button" key={root} onClick={() => void browse(root)}><HardDrive size={15} />{root}</button>)}</div>
          )}
          {error && <p className="tool-error">{error}</p>}
          <div className="workspace-picker-actions">
            {value && <button type="button" onClick={() => { onChange(null); setOpen(false) }}>停用代码工具</button>}
            <button type="button" className="primary" disabled={!listing} onClick={() => { if (listing) onChange(listing.path); setOpen(false) }}>选择当前目录</button>
          </div>
        </div>
      </Modal>}
    </>
  )
}
