import {
  ChevronDown,
  ChevronRight,
  Database,
  EllipsisVertical,
  Folder,
  FolderPlus,
  FolderUp,
  Pencil,
  Trash2,
  X,
} from 'lucide-react'
import { type ReactNode, useEffect, useState } from 'react'
import type { DocumentFolder } from '../../shared/types'
import {
  folderChildren,
  folderHasChildren,
  loadExpandedFolders,
  saveExpandedFolders,
} from './documentLibraryModel'

export type FolderAction = 'rename' | 'move' | 'delete'

interface DocumentFolderPanelProps {
  folders: DocumentFolder[]
  knowledgeBaseId: string
  selectedFolderId: string | null
  trashView: boolean
  onAction: (folder: DocumentFolder, action: FolderAction) => void
  onClose: () => void
  onFocusFolder: (folder: DocumentFolder) => void
  onNewFolder: () => void
  onSelectAll: () => void
  onSelectFolder: (folder: DocumentFolder) => void
  onSelectTrash: () => void
}

export function DocumentFolderPanel({
  folders,
  knowledgeBaseId,
  selectedFolderId,
  trashView,
  onAction,
  onClose,
  onFocusFolder,
  onNewFolder,
  onSelectAll,
  onSelectFolder,
  onSelectTrash,
}: DocumentFolderPanelProps) {
  const [folderMenuId, setFolderMenuId] = useState<string | null>(null)
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(
    () => loadExpandedFolders(knowledgeBaseId) || new Set(),
  )
  const [initializedExpand, setInitializedExpand] = useState(false)

  useEffect(() => {
    if (!folders.length || initializedExpand) return
    if (loadExpandedFolders(knowledgeBaseId) === null) {
      setExpandedFolders(new Set(folders.map((folder) => folder.id)))
    }
    setInitializedExpand(true)
  }, [folders, initializedExpand, knowledgeBaseId])

  useEffect(() => {
    if (!initializedExpand) return
    saveExpandedFolders(knowledgeBaseId, expandedFolders)
  }, [expandedFolders, initializedExpand, knowledgeBaseId])

  const chooseAction = (folder: DocumentFolder, action: FolderAction) => {
    setFolderMenuId(null)
    onAction(folder, action)
  }

  const renderFolders = (parentId: string | null, depth: number): ReactNode => (
    folderChildren(folders, parentId).map((folder) => {
      const isExpanded = expandedFolders.has(folder.id)
      const hasChildren = folderHasChildren(folders, folder.id)
      return (
        <div key={folder.id}>
          <div
            className={`folder-row ${selectedFolderId === folder.id ? 'active' : ''}`}
            style={{ paddingLeft: 9 + depth * 14 }}
          >
            <button
              type="button"
              className="folder-toggle"
              disabled={!hasChildren}
              aria-expanded={hasChildren ? isExpanded : undefined}
              onClick={(event) => {
                event.stopPropagation()
                setExpandedFolders((current) => {
                  const next = new Set(current)
                  if (next.has(folder.id)) next.delete(folder.id)
                  else next.add(folder.id)
                  return next
                })
              }}
            >
              {hasChildren
                ? (isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />)
                : <span className="folder-toggle-spacer" />}
            </button>
            <button
              type="button"
              className="folder-select"
              onClick={() => {
                setFolderMenuId(null)
                onSelectFolder(folder)
              }}
            >
              <Folder size={14} />
              <span>{folder.name}</span>
              <small>{folder.total_document_count}</small>
            </button>
            {!folder.is_system && (
              <button
                type="button"
                className="folder-row-menu-button"
                title="文件夹操作"
                aria-label={`${folder.name} 文件夹操作`}
                onClick={(event) => {
                  event.stopPropagation()
                  onFocusFolder(folder)
                  setFolderMenuId((current) => current === folder.id ? null : folder.id)
                }}
              >
                <EllipsisVertical size={15} />
              </button>
            )}
            {folderMenuId === folder.id && (
              <div className="folder-menu">
                <button onClick={() => chooseAction(folder, 'rename')}><Pencil size={13} />重命名</button>
                <button onClick={() => chooseAction(folder, 'move')}><FolderUp size={13} />移动</button>
                <button className="danger" onClick={() => chooseAction(folder, 'delete')}>
                  <Trash2 size={13} />移入回收站
                </button>
              </div>
            )}
          </div>
          {isExpanded && renderFolders(folder.id, depth + 1)}
        </div>
      )
    })
  )

  return (
    <aside className="folder-panel">
      <div className="panel-heading column-heading">
        <div><span className="eyebrow">FOLDERS</span><h2>资料文件夹</h2><p>按目录组织与定位资料。</p></div>
        <div className="folder-panel-actions">
          {!trashView && (
            <button className="icon-button" aria-label="新建文件夹" onClick={onNewFolder}>
              <FolderPlus size={16} />
            </button>
          )}
          <button className="icon-button folder-panel-close" aria-label="关闭资料文件夹" onClick={onClose}>
            <X size={16} />
          </button>
        </div>
      </div>
      <div className="folder-browser">
        <div className="folder-root-entries">
          <button
            className={`folder-row trash-entry ${trashView ? 'active' : ''}`}
            onClick={() => {
              setFolderMenuId(null)
              onSelectTrash()
            }}
          >
            <Trash2 size={14} /><span>回收站</span>
          </button>
          <button
            className={`folder-row all-entry ${!selectedFolderId && !trashView ? 'active' : ''}`}
            onClick={() => {
              setFolderMenuId(null)
              onSelectAll()
            }}
          >
            <Database size={14} /><span>全部资料</span>
          </button>
        </div>
        {!trashView && renderFolders(null, 0)}
      </div>
    </aside>
  )
}
