import { ChevronDown, ChevronRight, FileText, Folder, RefreshCw, Trash2 } from 'lucide-react'
import type { ReactNode } from 'react'
import { StatusBadge } from '../../app/AppPrimitives'
import type { Document } from '../../shared/types'
import { browserCanOpen, type TrashedFolder } from './documentLibraryModel'

interface DocumentTrashTreeProps {
  documents: Document[]
  expandedFolderIds: Set<string>
  folders: TrashedFolder[]
  selectedDocumentIds: string[]
  selectedFolderIds: string[]
  onOpenDocument: (document: Document) => void
  onOpenVersions: (document: Document) => void
  onPurgeDocument: (documentId: string) => void
  onPurgeFolder: (folderId: string) => void
  onRestoreDocument: (documentId: string) => void
  onRestoreFolder: (folderId: string) => void
  onSelectDocument: (documentId: string, selected: boolean) => void
  onSelectFolder: (folderId: string, selected: boolean) => void
  onToggleExpanded: (folderId: string) => void
}

export function DocumentTrashTree({
  documents,
  expandedFolderIds,
  folders,
  selectedDocumentIds,
  selectedFolderIds,
  onOpenDocument,
  onOpenVersions,
  onPurgeDocument,
  onPurgeFolder,
  onRestoreDocument,
  onRestoreFolder,
  onSelectDocument,
  onSelectFolder,
  onToggleExpanded,
}: DocumentTrashTreeProps) {
  const folderIds = new Set(folders.map((folder) => folder.id))

  const renderFolders = (parentId: string | null, depth = 0): ReactNode => folders
    .filter((folder) => folder.parent_id === parentId || (parentId === null && !folderIds.has(folder.parent_id || '')))
    .map((folder) => {
      const children = folders.some((item) => item.parent_id === folder.id)
      const folderDocuments = documents.filter((document) => document.primary_folder_id === folder.id)
      const isExpanded = expandedFolderIds.has(folder.id)
      const hasContents = children || folderDocuments.length > 0
      return (
        <div className="trash-tree-node" key={folder.id}>
          <div className="trash-folder-row" style={{ paddingLeft: 10 + depth * 18 }}>
            <input
              aria-label={`选择文件夹 ${folder.name}`}
              type="checkbox"
              checked={selectedFolderIds.includes(folder.id)}
              onChange={(event) => onSelectFolder(folder.id, event.target.checked)}
            />
            <button
              type="button"
              className="folder-toggle"
              disabled={!hasContents}
              aria-label={`${isExpanded ? '收起' : '展开'}${folder.name}`}
              aria-expanded={hasContents ? isExpanded : undefined}
              onClick={() => onToggleExpanded(folder.id)}
            >
              {hasContents
                ? (isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />)
                : <span className="folder-toggle-spacer" />}
            </button>
            <Folder size={16} />
            <span><strong>{folder.name}</strong><small>{new Date(folder.deleted_at).toLocaleString()}</small></span>
            <button onClick={() => onRestoreFolder(folder.id)}>恢复</button>
            <button className="danger" onClick={() => onPurgeFolder(folder.id)}>永久删除</button>
          </div>
          {isExpanded && (
            <div className="trash-tree-children">
              {renderFolders(folder.id, depth + 1)}
              {folderDocuments.map((document) => (
                <div className="trash-tree-document" style={{ paddingLeft: 50 + depth * 18 }} key={document.id}>
                  <input
                    aria-label={`选择资料 ${document.name}`}
                    type="checkbox"
                    checked={selectedDocumentIds.includes(document.id)}
                    onChange={(event) => onSelectDocument(document.id, event.target.checked)}
                  />
                  <FileText size={16} />
                  <button
                    type="button"
                    className="document-open"
                    title={browserCanOpen(document) ? '打开资料' : '在文件管理器中定位'}
                    onClick={() => onOpenDocument(document)}
                  >
                    <strong>{document.name}</strong>
                    <small>{document.mime_type || '文件'} · {document.chunk_count} 个子块</small>
                  </button>
                  <StatusBadge status={document.status} />
                  {document.version_count > 1
                    ? <button className="version-link" title="查看可恢复的历史版本" onClick={() => onOpenVersions(document)}>{document.version_count - 1} 个历史</button>
                    : <span>—</span>}
                  <span>{new Date(document.updated_at).toLocaleString()}</span>
                  <span className="trash-document-actions">
                    <button className="icon-button" title="恢复" onClick={() => onRestoreDocument(document.id)}>
                      <RefreshCw size={16} />
                    </button>
                    <button className="icon-button danger" title="永久删除" onClick={() => onPurgeDocument(document.id)}>
                      <Trash2 size={16} />
                    </button>
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )
    })

  return <div className="trash-folder-tree">{renderFolders(null)}</div>
}
