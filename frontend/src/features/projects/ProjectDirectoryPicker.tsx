import { ChevronLeft, Folder, HardDrive } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import { browseWorkspace, getWorkspaceRoots } from '../../shared/api'
import type { WorkspaceBrowse } from '../../shared/types'

export function ProjectDirectoryPicker({ onClose, onSelect }: {
  onClose: () => void
  onSelect: (path: string) => Promise<void>
}) {
  const [roots, setRoots] = useState<string[]>([])
  const [listing, setListing] = useState<WorkspaceBrowse | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const browse = async (path: string) => {
    setError('')
    try { setListing(await browseWorkspace(path)) }
    catch (reason) { setError((reason as Error).message) }
  }

  useEffect(() => {
    void getWorkspaceRoots().then(({ roots: items }) => setRoots(items))
      .catch((reason) => setError((reason as Error).message))
  }, [])

  const select = async () => {
    if (!listing || busy) return
    setBusy(true); setError('')
    try { await onSelect(listing.path) }
    catch (reason) { setError((reason as Error).message); setBusy(false) }
  }

  const goBack = () => {
    if (!listing) return
    if (listing.parent) {
      void browse(listing.parent)
      return
    }
    setError('')
    setListing(null)
  }

  return (
    <Modal title="选择项目文件夹" className="workspace-picker-modal" onClose={() => { if (!busy) onClose() }}>
      <div className="workspace-picker">
        {listing ? (
          <>
            <div className="workspace-picker-path">
              <button type="button" onClick={goBack} aria-label={listing.parent ? '上一级' : '返回磁盘列表'}><ChevronLeft size={15} /></button>
              <code title={listing.path}>{listing.path}</code>
            </div>
            <div className="workspace-directory-list">
              {listing.directories.map((item) => <button type="button" key={item.path} onClick={() => void browse(item.path)}><Folder size={15} />{item.name}</button>)}
              {!listing.directories.length && <p>当前目录没有子目录。</p>}
            </div>
          </>
        ) : (
          <div className="workspace-root-list">{roots.map((root) => <button type="button" key={root} onClick={() => void browse(root)}><HardDrive size={15} />{root}</button>)}</div>
        )}
        {error && <p className="tool-error">{error}</p>}
        <div className="workspace-picker-actions">
          <button type="button" className="primary workspace-picker-use-button" disabled={!listing || busy} onClick={() => void select()}>{busy ? '正在创建…' : '使用当前目录'}</button>
        </div>
      </div>
    </Modal>
  )
}
