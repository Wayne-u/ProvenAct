import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  Database,
  EllipsisVertical,
  FileText,
  Folder,
  FolderPlus,
  FolderUp,
  Link as LinkIcon,
  LoaderCircle,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from 'react'
import { ConfirmDialog, TextInputDialog } from '../../shared/Dialog'
import { ApiError, api } from '../../shared/api'
import type {
  DirectoryImportPreview,
  Document,
  DocumentFolder,
  DocumentList,
  DocumentTag,
  DocumentVersion,
  Job,
  KnowledgeBase,
  ZoteroCollection,
  ZoteroSyncResult,
} from '../../shared/types'
import { folderPath } from '../chat/mentions'
import { ragUnavailableMessage } from '../rag/capability'
import { RagStatusNotice } from '../rag/RagStatusNotice'
import { ErrorNote, Modal, StatusBadge } from '../../app/AppPrimitives'

function folderChildren(folders: DocumentFolder[], parentId: string | null): DocumentFolder[] {
  return folders.filter((item) => item.parent_id === parentId).sort((a, b) => a.name.localeCompare(b.name))
}

function folderHasChildren(folders: DocumentFolder[], folderId: string): boolean {
  return folders.some((item) => item.parent_id === folderId)
}

interface TrashedFolder {
  id: string
  name: string
  parent_id: string | null
  deleted_at: string
  purge_after: string
}

const DOCUMENT_BATCH_SIZE = 100
const EXPANDED_KEY = (kbId: string) => `kb:${kbId}:expandedFolders`

function loadExpandedFolders(kbId: string): Set<string> | null {
  const saved = localStorage.getItem(EXPANDED_KEY(kbId))
  if (saved === null) return null
  try {
    return new Set(JSON.parse(saved))
  } catch {
    return new Set()
  }
}

function saveExpandedFolders(kbId: string, expanded: Set<string>) {
  localStorage.setItem(EXPANDED_KEY(kbId), JSON.stringify([...expanded]))
}

function orderedZoteroCollections(collections: ZoteroCollection[]): Array<{ collection: ZoteroCollection; depth: number }> {
  const result: Array<{ collection: ZoteroCollection; depth: number }> = []
  const visit = (parent: string | null, depth: number) => collections.filter((item) => item.parent_key === parent).sort((a, b) => a.name.localeCompare(b.name)).forEach((collection) => { result.push({ collection, depth }); visit(collection.key, depth + 1) })
  visit(null, 0); return result
}

function isFolderDescendant(folder: DocumentFolder, ancestorId: string, folders: DocumentFolder[]): boolean {
  let parent = folder.parent_id
  while (parent) { if (parent === ancestorId) return true; parent = folders.find((item) => item.id === parent)?.parent_id || null }
  return false
}

const IMPORT_CHANGE_LABELS: Record<string, string> = {
  new: '新增',
  updated: '更新',
  renamed: '改名',
  deleted: '删除',
  unchanged: '未变化',
  unsupported: '不支持',
}

function formatFileSize(bytes: number): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

function browserCanOpen(document: Document): boolean {
  const mime = document.mime_type || ''
  return document.source_type === 'web'
    || mime === 'application/pdf'
    || mime === 'application/json'
    || mime === 'application/xml'
    || mime.startsWith('text/')
    || mime.startsWith('image/')
    || mime.startsWith('audio/')
    || mime.startsWith('video/')
}

export function DocumentsPanel({ kb }: { kb: KnowledgeBase }) {
  const retrievalDisabled = !kb.retrieval_available
  const retrievalDisabledReason = ragUnavailableMessage(kb)
  const [documents, setDocuments] = useState<Document[]>([])
  const [documentTotal, setDocumentTotal] = useState(0)
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null)
  const [folderPanelOpen, setFolderPanelOpen] = useState(false)
  const [selectedDocs, setSelectedDocs] = useState<string[]>([])
  const [selectedTrashFolders, setSelectedTrashFolders] = useState<string[]>([])
  const [newFolderName, setNewFolderName] = useState<string | null>(null)
  const [renameFolderName, setRenameFolderName] = useState<string | null>(null)
  const [moveFolderOpen, setMoveFolderOpen] = useState(false)
  const [moveFolderTarget, setMoveFolderTarget] = useState('')
  const [deleteFolderOpen, setDeleteFolderOpen] = useState(false)
  const [deleteId, setDeleteId] = useState<string | null>(null)
  const [bulkDeleteOpen, setBulkDeleteOpen] = useState(false)
  const [purgeOpen, setPurgeOpen] = useState(false)
  const [folderMenuId, setFolderMenuId] = useState<string | null>(null)
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(() => loadExpandedFolders(kb.id) || new Set())
  const [url, setUrl] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [uploading, setUploading] = useState(false)
  const [uploadJobIds, setUploadJobIds] = useState<string[]>([])
  const [importingWeb, setImportingWeb] = useState(false)
  const [syncingZotero, setSyncingZotero] = useState(false)
  const [zoteroCollections, setZoteroCollections] = useState<ZoteroCollection[] | null>(null)
  const [selectedCollections, setSelectedCollections] = useState<string[]>([])
  const [tags, setTags] = useState<DocumentTag[]>([])
  const [activeTagId, setActiveTagId] = useState<string | null>(null)
  const [deleteTagId, setDeleteTagId] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [loadingMore, setLoadingMore] = useState(false)
  const [trashView, setTrashView] = useState(false)
  const [importPreview, setImportPreview] = useState<DirectoryImportPreview | null>(null)
  const [pendingUpload, setPendingUpload] = useState<File[] | null>(null)
  const [versions, setVersions] = useState<{ document: Document; items: DocumentVersion[] } | null>(null)
  const [trashedFolders, setTrashedFolders] = useState<TrashedFolder[]>([])
  const [expandedTrashFolders, setExpandedTrashFolders] = useState<Set<string>>(new Set())
  const [purgeFolderId, setPurgeFolderId] = useState<string | null>(null)
  const [purgeDocumentId, setPurgeDocumentId] = useState<string | null>(null)
  const [pendingPurge, setPendingPurge] = useState<{ documentIds: string[]; folderIds: string[] } | null>(null)
  const [newTagName, setNewTagName] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const directoryInput = useRef<HTMLInputElement>(null)
  const loadingMoreRef = useRef(false)
  const zoteroAbort = useRef<AbortController | null>(null)
  const initializedExpand = useRef(false)

  useEffect(() => {
    if (folders.length && !initializedExpand.current) {
      initializedExpand.current = true
      if (loadExpandedFolders(kb.id) === null) {
        // 首次进入默认全部展开，保持与老行为一致
        setExpandedFolders(new Set(folders.map((folder) => folder.id)))
      }
    }
  }, [kb.id, folders])

  useEffect(() => { saveExpandedFolders(kb.id, expandedFolders) }, [kb.id, expandedFolders])
  useEffect(() => { setSelectedDocs([]); setSelectedTrashFolders([]) }, [kb.id, selectedFolder, trashView, search, activeTagId])

  const refresh = useCallback(async (folderId: string | null = selectedFolder) => {
    const query = new URLSearchParams({ offset: '0', limit: String(trashView ? 500 : DOCUMENT_BATCH_SIZE) })
    if (folderId && !trashView) query.set('folder_id', folderId)
    if (search.trim()) query.set('search', search.trim())
    if (activeTagId && !trashView) query.set('tag_id', activeTagId)
    if (trashView) query.set('trash', 'true')
    const [docs, folderData, currentJobs, tagData, trashFolderData] = await Promise.all([
      api<DocumentList>(`/knowledge-bases/${kb.id}/documents?${query}`),
      api<DocumentFolder[]>(`/knowledge-bases/${kb.id}/folders`),
      api<Job[]>(`/jobs?knowledge_base_id=${kb.id}`),
      api<DocumentTag[]>(`/knowledge-bases/${kb.id}/tags`),
      trashView ? api<TrashedFolder[]>(`/knowledge-bases/${kb.id}/trash/folders`) : Promise.resolve([]),
    ])
    setDocuments(docs.items); setDocumentTotal(docs.total); setFolders(folderData); setJobs(currentJobs); setTags(tagData); setTrashedFolders(trashFolderData)
  }, [activeTagId, kb.id, search, selectedFolder, trashView])
  useEffect(() => { void refresh() }, [refresh])
  const loadMore = async () => {
    if (loadingMoreRef.current || documents.length >= documentTotal) return
    loadingMoreRef.current = true
    setLoadingMore(true)
    const query = new URLSearchParams({ offset: String(documents.length), limit: String(DOCUMENT_BATCH_SIZE) })
    if (selectedFolder && !trashView) query.set('folder_id', selectedFolder)
    if (search.trim()) query.set('search', search.trim())
    if (activeTagId && !trashView) query.set('tag_id', activeTagId)
    if (trashView) query.set('trash', 'true')
    try {
      const next = await api<DocumentList>(`/knowledge-bases/${kb.id}/documents?${query}`)
      setDocuments((current) => [...current, ...next.items])
      setDocumentTotal(next.total)
    } catch (value) { setError((value as Error).message) } finally { loadingMoreRef.current = false; setLoadingMore(false) }
  }
  useEffect(() => {
    if (!pendingPurge) return
    const hasPendingItems = pendingPurge.documentIds.some((id) => documents.some((document) => document.id === id))
      || pendingPurge.folderIds.some((id) => trashedFolders.some((folder) => folder.id === id))
    if (!hasPendingItems) {
      setPendingPurge(null)
      return
    }
    const timer = window.setTimeout(() => void refresh(), 500)
    return () => window.clearTimeout(timer)
  }, [documents, pendingPurge, refresh, trashedFolders])
  useEffect(() => {
    const events = new EventSource(`/api/jobs/events?knowledge_base_id=${encodeURIComponent(kb.id)}`)
    const update = (event: MessageEvent) => {
      setJobs(JSON.parse(event.data) as Job[])
      void refresh()
    }
    events.addEventListener('jobs', update as EventListener)
    return () => events.close()
  }, [kb.id, refresh])

  const upload = async (input: FileList | File[] | null, conflictMode = 'ask') => {
    if (retrievalDisabled) { setError(retrievalDisabledReason); return }
    const files = input ? Array.from(input) : []
    if (!files.length) return
    setUploading(true); setError(''); setUploadJobIds([])
    const form = new FormData()
    files.forEach((file) => { form.append('files', file, file.name); form.append('relative_paths', file.name) })
    if (selectedFolder) form.append('folder_id', selectedFolder)
    form.append('conflict_mode', conflictMode)
    try {
      const jobs = await api<Job[]>(`/knowledge-bases/${kb.id}/documents`, { method: 'POST', body: form })
      setUploadJobIds(jobs.map((job) => job.id))
      setPendingUpload(null)
      await refresh()
    } catch (value) {
      if (value instanceof ApiError && value.status === 409) setPendingUpload(files)
      else setError((value as Error).message)
    } finally { setUploading(false) }
  }
  const previewDirectory = async (files: FileList | null) => {
    if (retrievalDisabled) { setError(retrievalDisabledReason); return }
    if (!files?.length) return
    setUploading(true); setError('')
    const form = new FormData()
    Array.from(files).forEach((file) => {
      form.append('files', file, file.name)
      form.append('relative_paths', file.webkitRelativePath || file.name)
    })
    if (selectedFolder) form.append('folder_id', selectedFolder)
    try {
      setImportPreview(await api<DirectoryImportPreview>(`/knowledge-bases/${kb.id}/directory-imports/preview`, { method: 'POST', body: form }))
    } catch (value) { setError((value as Error).message) } finally { setUploading(false) }
  }
  const applyDirectoryImport = async () => {
    if (!importPreview) return
    if (retrievalDisabled) { setError(retrievalDisabledReason); return }
    try {
      await api(`/directory-imports/${importPreview.id}/apply`, { method: 'POST' })
      setImportPreview(null); await refresh()
    } catch (value) { setError((value as Error).message) }
  }
  const cancelDirectoryImport = async () => {
    if (!importPreview) return
    await api(`/directory-imports/${importPreview.id}`, { method: 'DELETE' })
    setImportPreview(null)
  }
  const cancelUpload = async () => {
    await Promise.all(uploadJobIds.map((id) => api(`/jobs/${id}/cancel`, { method: 'POST' }).catch(() => null)))
    setUploadJobIds([])
    await refresh()
  }
  const createFolder = async () => {
    const name = newFolderName?.trim(); if (!name) return
    try { await api(`/knowledge-bases/${kb.id}/folders`, { method: 'POST', body: JSON.stringify({ name, parent_id: selectedFolder }) }); setNewFolderName(null); await refresh() }
    catch (value) { setError((value as Error).message) }
  }
  const bulkAdd = async (folderId: string) => {
    if (!selectedDocs.length || !folderId) return
    await api('/documents/move', { method: 'POST', body: JSON.stringify({ document_ids: selectedDocs, folder_id: folderId }) })
    setSelectedDocs([]); await refresh()
  }
  const bulkTag = async (tagId: string) => {
    if (!selectedDocs.length || !tagId) return
    await api('/documents/tags', { method: 'POST', body: JSON.stringify({ document_ids: selectedDocs, add_tag_ids: [tagId], remove_tag_ids: [] }) })
    setSelectedDocs([]); await refresh()
  }
  const selectAllResults = async () => {
    const query = new URLSearchParams()
    if (selectedFolder && !trashView) query.set('folder_id', selectedFolder)
    if (search.trim()) query.set('search', search.trim())
    if (activeTagId && !trashView) query.set('tag_id', activeTagId)
    if (trashView) query.set('trash', 'true')
    try { setSelectedDocs(await api<string[]>(`/knowledge-bases/${kb.id}/document-ids?${query}`)) }
    catch (value) { setError((value as Error).message) }
  }
  const trashDocuments = async (ids: string[]) => {
    if (!ids.length) return
    try {
      await api('/trash', { method: 'POST', body: JSON.stringify({ document_ids: ids, folder_ids: [] }) })
      setSelectedDocs([]); setDeleteId(null); setBulkDeleteOpen(false); await refresh()
    } catch (value) { setError((value as Error).message) }
  }
  const restoreSelected = async (documentIds = selectedDocs, folderIds = selectedTrashFolders) => {
    await api('/trash/restore', { method: 'POST', body: JSON.stringify({ document_ids: documentIds, folder_ids: folderIds }) })
    setSelectedDocs([]); setSelectedTrashFolders([]); await refresh()
  }
  const purgeSelected = async () => {
    const documentIds = selectedDocs
    const folderIds = selectedTrashFolders
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: documentIds, folder_ids: folderIds }) })
    setPendingPurge({ documentIds, folderIds })
    setSelectedDocs([]); setSelectedTrashFolders([]); setPurgeOpen(false); await refresh()
  }
  const purgeDocument = async () => {
    if (!purgeDocumentId) return
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: [purgeDocumentId], folder_ids: [] }) })
    setPendingPurge({ documentIds: [purgeDocumentId], folderIds: [] })
    setPurgeDocumentId(null); await refresh()
  }
  const openVersions = async (document: Document) => {
    try { setVersions({ document, items: await api<DocumentVersion[]>(`/documents/${document.id}/versions`) }) }
    catch (value) { setError((value as Error).message) }
  }
  const openDocument = async (document: Document) => {
    if (document.source_type === 'web' && document.source_uri) {
      window.open(document.source_uri, '_blank', 'noopener,noreferrer')
      return
    }
    if (browserCanOpen(document)) {
      window.open(`/api/documents/${encodeURIComponent(document.id)}/source`, '_blank', 'noopener,noreferrer')
      return
    }
    try {
      await api(`/documents/${document.id}/reveal`, { method: 'POST' })
      setNotice(`已在文件管理器中定位“${document.name}”`)
    } catch (value) { setError((value as Error).message) }
  }
  const restoreVersion = async (version: DocumentVersion) => {
    if (!versions) return
    await api(`/documents/${versions.document.id}/versions/${version.id}/restore`, { method: 'POST' })
    setVersions(null); await refresh()
  }
  const restoreFolder = async (folderId: string) => {
    await api('/trash/restore', { method: 'POST', body: JSON.stringify({ document_ids: [], folder_ids: [folderId] }) })
    await refresh()
  }
  const purgeFolder = async () => {
    if (!purgeFolderId) return
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: [], folder_ids: [purgeFolderId] }) })
    setPendingPurge({ documentIds: [], folderIds: [purgeFolderId] })
    setPurgeFolderId(null); await refresh()
  }
  const createTag = async (event: FormEvent) => {
    event.preventDefault()
    const name = newTagName.trim()
    if (!name) return
    try {
      await api(`/knowledge-bases/${kb.id}/tags`, { method: 'POST', body: JSON.stringify({ name }) })
      setNewTagName(''); await refresh()
    } catch (value) { setError((value as Error).message) }
  }
  const deleteTag = async () => {
    if (!deleteTagId) return
    try {
      await api(`/tags/${deleteTagId}`, { method: 'DELETE' })
      setTags((items) => items.filter((tag) => tag.id !== deleteTagId))
      if (activeTagId === deleteTagId) setActiveTagId(null)
      setDeleteTagId(null)
    } catch (value) { setError((value as Error).message) }
  }
  const renameFolder = async () => {
    const name = renameFolderName?.trim(); if (!selectedFolder || !name) return
    await api(`/folders/${selectedFolder}`, { method: 'PATCH', body: JSON.stringify({ name }) })
    setRenameFolderName(null); await refresh()
  }
  const moveFolder = async () => {
    if (!selectedFolder) return
    await api(`/folders/${selectedFolder}`, { method: 'PATCH', body: JSON.stringify({ parent_id: moveFolderTarget || null }) })
    setMoveFolderOpen(false); setMoveFolderTarget(''); await refresh()
  }
  const deleteFolder = async () => {
    if (!selectedFolder) return
    try {
      await api('/trash', { method: 'POST', body: JSON.stringify({ document_ids: [], folder_ids: [selectedFolder] }) })
      setSelectedFolder(null)
      setDeleteFolderOpen(false)
      await refresh(null)
    } catch (value) { setError((value as Error).message) }
  }
  const importUrl = async (event: FormEvent) => {
    event.preventDefault()
    if (retrievalDisabled) { setError(retrievalDisabledReason); return }
    setImportingWeb(true); setError('')
    try { await api(`/knowledge-bases/${kb.id}/sources/web`, { method: 'POST', body: JSON.stringify({ url, folder_id: selectedFolder }) }); setUrl(''); await refresh() }
    catch (value) { setError((value as Error).message) } finally { setImportingWeb(false) }
  }
  const openZotero = async () => {
    if (retrievalDisabled) { setError(retrievalDisabledReason); return }
    try { setZoteroCollections(await api<ZoteroCollection[]>('/sources/zotero/collections')) }
    catch (value) { setError((value as Error).message) }
  }
  const syncZotero = async () => {
    if (retrievalDisabled) { setError(retrievalDisabledReason); return }
    setSyncingZotero(true); setError('')
    zoteroAbort.current = new AbortController()
    try {
      const result = await api<ZoteroSyncResult>(`/knowledge-bases/${kb.id}/sources/zotero`, {
        method: 'POST',
        body: JSON.stringify({ collection_keys: selectedCollections, include_unfiled: false }),
        signal: zoteroAbort.current.signal,
      })
      setNotice(`扫描 ${result.total}：新增 ${result.imported}，更新 ${result.updated}，重新归类 ${result.reclassified}，未变化 ${result.unchanged}`)
      setZoteroCollections(null); setSelectedCollections([]); await refresh()
    } catch (value) {
      if ((value as Error).name !== 'AbortError') setError((value as Error).message)
    } finally {
      setSyncingZotero(false)
      zoteroAbort.current = null
    }
  }
  const cancelZotero = async () => {
    zoteroAbort.current?.abort()
    await api(`/knowledge-bases/${kb.id}/sources/zotero/cancel`, { method: 'POST' }).catch(() => null)
    setSyncingZotero(false)
  }
  const activeJobs = jobs.filter((job) => job.job_type === 'ingest' && ['queued', 'running'].includes(job.status))
  const selectedFolderRecord = folders.find((item) => item.id === selectedFolder)
  const trashedFolderIds = new Set(trashedFolders.map((folder) => folder.id))
  const standaloneTrashDocuments = documents.filter((document) => !document.primary_folder_id || !trashedFolderIds.has(document.primary_folder_id))
  const visibleDocuments = trashView ? standaloneTrashDocuments : documents
  const trashSelectionCount = selectedDocs.length + selectedTrashFolders.length
  const allTrashSelected = documents.length + trashedFolders.length > 0
    && selectedDocs.length === documents.length
    && selectedTrashFolders.length === trashedFolders.length
  const toggleAllTrash = (checked: boolean) => {
    setSelectedDocs(checked ? documents.map((document) => document.id) : [])
    setSelectedTrashFolders(checked ? trashedFolders.map((folder) => folder.id) : [])
  }

  const renderTrashFolders = (parentId: string | null, depth = 0): ReactNode => trashedFolders
    .filter((folder) => folder.parent_id === parentId || (parentId === null && !trashedFolderIds.has(folder.parent_id || '')))
    .map((folder) => {
      const children = trashedFolders.some((item) => item.parent_id === folder.id)
      const folderDocuments = documents.filter((document) => document.primary_folder_id === folder.id)
      const isExpanded = expandedTrashFolders.has(folder.id)
      const hasContents = children || folderDocuments.length > 0
      return (
        <div className="trash-tree-node" key={folder.id}>
          <div className="trash-folder-row" style={{ paddingLeft: 10 + depth * 18 }}>
            <input aria-label={`选择文件夹 ${folder.name}`} type="checkbox" checked={selectedTrashFolders.includes(folder.id)} onChange={(event) => setSelectedTrashFolders((items) => event.target.checked ? [...items, folder.id] : items.filter((id) => id !== folder.id))} />
            <button
              type="button"
              className="folder-toggle"
              disabled={!hasContents}
              aria-label={`${isExpanded ? '收起' : '展开'}${folder.name}`}
              aria-expanded={hasContents ? isExpanded : undefined}
              onClick={() => setExpandedTrashFolders((current) => {
                const next = new Set(current)
                if (next.has(folder.id)) next.delete(folder.id)
                else next.add(folder.id)
                return next
              })}
            >
              {hasContents ? (isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />) : <span className="folder-toggle-spacer" />}
            </button>
            <Folder size={16} />
            <span><strong>{folder.name}</strong><small>{new Date(folder.deleted_at).toLocaleString()}</small></span>
            <button onClick={() => void restoreFolder(folder.id)}>恢复</button>
            <button className="danger" onClick={() => setPurgeFolderId(folder.id)}>永久删除</button>
          </div>
          {isExpanded && <div className="trash-tree-children">
            {renderTrashFolders(folder.id, depth + 1)}
            {folderDocuments.map((document) => <div className="trash-tree-document" style={{ paddingLeft: 50 + depth * 18 }} key={document.id}>
              <input aria-label={`选择资料 ${document.name}`} type="checkbox" checked={selectedDocs.includes(document.id)} onChange={(event) => setSelectedDocs((items) => event.target.checked ? [...items, document.id] : items.filter((id) => id !== document.id))} />
              <FileText size={16} />
              <button type="button" className="document-open" title={browserCanOpen(document) ? '打开资料' : '在文件管理器中定位'} onClick={() => void openDocument(document)}><strong>{document.name}</strong><small>{document.mime_type || '文件'} · {document.chunk_count} 个子块</small></button>
              <StatusBadge status={document.status} />
              {document.version_count > 1 ? <button className="version-link" title="查看可恢复的历史版本" onClick={() => void openVersions(document)}>{document.version_count - 1} 个历史</button> : <span>—</span>}
              <span>{new Date(document.updated_at).toLocaleString()}</span>
              <span className="trash-document-actions"><button className="icon-button" title="恢复" onClick={() => void restoreSelected([document.id], [])}><RefreshCw size={16} /></button><button className="icon-button danger" title="永久删除" onClick={() => setPurgeDocumentId(document.id)}><Trash2 size={16} /></button></span>
            </div>)}
          </div>}
        </div>
      )
    })

  return (
    <div className={`documents-layout ${trashView ? 'trash-view' : ''} ${folderPanelOpen ? 'folder-panel-open' : ''}`}>
      {folderPanelOpen && <button className="folder-panel-backdrop" aria-label="关闭资料文件夹" onClick={() => setFolderPanelOpen(false)} />}
      <aside className="folder-panel">
        <div className="panel-heading column-heading"><div><span className="eyebrow">FOLDERS</span><h2>资料文件夹</h2><p>按目录组织与定位资料。</p></div><div className="folder-panel-actions">{!trashView && <button className="icon-button" aria-label="新建文件夹" onClick={() => setNewFolderName('')}><FolderPlus size={16} /></button>}<button className="icon-button folder-panel-close" aria-label="关闭资料文件夹" onClick={() => setFolderPanelOpen(false)}><X size={16} /></button></div></div>
        <div className="folder-browser">
          <div className="folder-root-entries">
            <button className={`folder-row trash-entry ${trashView ? 'active' : ''}`} onClick={() => { setTrashView(true); setSelectedFolder(null); setFolderPanelOpen(false) }}><Trash2 size={14} /><span>回收站</span></button>
            <button className={`folder-row all-entry ${!selectedFolder && !trashView ? 'active' : ''}`} onClick={() => { setTrashView(false); setSelectedFolder(null); setFolderPanelOpen(false) }}><Database size={14} /><span>全部资料</span></button>
          </div>
          {!trashView && (() => {
            const render = (parentId: string | null, depth: number): ReactNode => folderChildren(folders, parentId).map((folder) => {
              const isExpanded = expandedFolders.has(folder.id)
              const isSelected = selectedFolder === folder.id
              const hasChildren = folderHasChildren(folders, folder.id)
              return (
                <div key={folder.id}>
                  <div className={`folder-row ${isSelected ? 'active' : ''}`} style={{ paddingLeft: 9 + depth * 14 }}>
                    <button
                      type="button"
                      className="folder-toggle"
                      disabled={!hasChildren}
                      aria-expanded={hasChildren ? isExpanded : undefined}
                      onClick={(event) => {
                        event.stopPropagation()
                        setExpandedFolders((prev) => {
                          const next = new Set(prev)
                          if (next.has(folder.id)) next.delete(folder.id)
                          else next.add(folder.id)
                          return next
                        })
                      }}
                    >
                      {hasChildren ? (isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />) : <span className="folder-toggle-spacer" />}
                    </button>
                    <button type="button" className="folder-select" onClick={() => { setSelectedFolder(folder.id); setFolderMenuId(null); setFolderPanelOpen(false) }}>
                      <Folder size={14} /><span>{folder.name}</span><small>{folder.total_document_count}</small>
                    </button>
                    {!folder.is_system && (
                        <button
                        type="button"
                        className="folder-row-menu-button"
                        title="文件夹操作"
                        aria-label={`${folder.name} 文件夹操作`}
                        onClick={(event) => {
                          event.stopPropagation()
                          setSelectedFolder(folder.id)
                          setFolderMenuId((current) => current === folder.id ? null : folder.id)
                        }}
                      >
                        <EllipsisVertical size={15} />
                      </button>
                    )}
                    {folderMenuId === folder.id && <div className="folder-menu">
                      <button onClick={() => { setRenameFolderName(folder.name); setFolderMenuId(null) }}><Pencil size={13} />重命名</button>
                      <button onClick={() => { setMoveFolderTarget(folder.parent_id || ''); setMoveFolderOpen(true); setFolderMenuId(null) }}><FolderUp size={13} />移动</button>
                      <button className="danger" onClick={() => { setFolderMenuId(null); setDeleteFolderOpen(true) }}><Trash2 size={13} />移入回收站</button>
                    </div>}
                  </div>
                  {isExpanded && render(folder.id, depth + 1)}
                </div>
              )
            })
            return render(null, 0)
          })()}
        </div>
      </aside>
      <section className="document-main">
        <RagStatusNotice kb={kb} />
        <div className="panel-heading column-heading"><div><span className="eyebrow">SOURCES</span><h2>{trashView ? '回收站' : selectedFolder ? folderPath(folders.find((item) => item.id === selectedFolder)!, folders) : '全部资料'}</h2><p>{trashView ? '资料保留 30 天，可恢复或永久删除。' : activeTagId ? `正在按标签“${tags.find((tag) => tag.id === activeTagId)?.name || ''}”筛选，与当前文件夹取交集。` : '文件夹决定资料位置；标签用于跨文件夹的附加分类。'}</p></div><div className="button-row"><button className="mobile-folder-button" aria-expanded={folderPanelOpen} onClick={() => setFolderPanelOpen((value) => !value)}><Folder size={15} />文件夹</button>{!trashView && <><button title={retrievalDisabled ? retrievalDisabledReason : undefined} disabled={uploading || retrievalDisabled} onClick={() => directoryInput.current?.click()}><FolderUp size={16} />同步目录</button><button className="primary" title={!uploading && retrievalDisabled ? retrievalDisabledReason : undefined} disabled={(!uploading && retrievalDisabled) || (uploading && !uploadJobIds.length)} onClick={() => uploading ? void cancelUpload() : fileInput.current?.click()}>{uploading ? <LoaderCircle className="spin" size={16} /> : <Upload size={16} />}{uploading ? '停止上传' : '上传文件'}</button></>}</div></div>
        <div className="document-filters"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索资料名称" /><span>{documentTotal} 项</span></div>
        {!trashView && activeTagId && <div className="active-tag-filter"><span>标签：{tags.find((tag) => tag.id === activeTagId)?.name}</span><button onClick={() => setActiveTagId(null)}><X size={13} />清除筛选</button></div>}
        <input hidden multiple ref={fileInput} type="file" disabled={retrievalDisabled} onChange={(e) => void upload(e.target.files)} />
        <input hidden multiple ref={directoryInput} type="file" disabled={retrievalDisabled} {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} onChange={(e) => void previewDirectory(e.target.files)} />
        {error && <ErrorNote>{error}</ErrorNote>}{notice && <div className="toast-note">{notice}<button onClick={() => setNotice('')}><X size={14} /></button></div>}
        {!trashView && !!activeJobs.length && <div className="job-strip"><LoaderCircle className="spin" size={17} /><div><strong>{activeJobs.length} 项资料正在建立索引</strong><span><i style={{ width: `${Math.max(...activeJobs.map((item) => item.progress || 0))}%` }} /></span></div></div>}
        {trashView && documents.length + trashedFolders.length > 0 && <label className="trash-select-all"><input type="checkbox" checked={allTrashSelected} onChange={(event) => toggleAllTrash(event.target.checked)} /><span><strong>全选回收站</strong><small>{documents.length} 项资料 · {trashedFolders.length} 个文件夹</small></span></label>}
        {!!(trashView ? trashSelectionCount : selectedDocs.length) && <div className="bulk-bar"><div className="bulk-summary"><strong>{trashView ? trashSelectionCount : selectedDocs.length}</strong><span>项已选择</span><button onClick={() => { setSelectedDocs([]); setSelectedTrashFolders([]) }}>取消选择</button></div>{trashView ? <div className="bulk-actions"><button onClick={() => void restoreSelected()}>恢复</button><button className="danger" onClick={() => setPurgeOpen(true)}><Trash2 size={14} />永久删除</button></div> : <div className="bulk-actions"><label>移动到<select defaultValue="" onChange={(event) => { if (event.target.value) void bulkAdd(event.target.value); event.target.value = '' }}><option value="">选择文件夹</option>{folders.map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder, folders)}</option>)}</select></label><label>添加标签<select defaultValue="" onChange={(event) => { if (event.target.value) void bulkTag(event.target.value); event.target.value = '' }}><option value="">选择标签</option>{tags.map((tag) => <option key={tag.id} value={tag.id}>{tag.name}</option>)}</select></label><button className="danger" onClick={() => setBulkDeleteOpen(true)}><Trash2 size={14} />移入回收站</button></div>}</div>}
        {!trashView && selectedDocs.length > 0 && selectedDocs.length === visibleDocuments.length && documentTotal > visibleDocuments.length && <button className="select-all-results" onClick={() => void selectAllResults()}>选择符合条件的全部 {documentTotal} 项</button>}
        {trashView && trashedFolders.length > 0 && <div className="trash-folder-tree">{renderTrashFolders(null)}</div>}
        {(!trashView || standaloneTrashDocuments.length > 0) && <>
          {trashView && <h3 className="trash-document-heading">单独删除的资料</h3>}
          <div className="document-table" onScroll={(event) => { const element = event.currentTarget; if (element.scrollHeight - element.scrollTop - element.clientHeight < 120) void loadMore() }}>
            <div className="table-row table-head"><span className="document-name"><input aria-label="全选资料" type="checkbox" checked={visibleDocuments.length > 0 && selectedDocs.length === visibleDocuments.length} onChange={(event) => setSelectedDocs(event.target.checked ? visibleDocuments.map((doc) => doc.id) : [])} /><span className="document-column-title">资料</span></span><span>状态</span><span>子块</span><span title="不含当前版本，仅统计可恢复的旧版本">历史</span><span>更新时间</span><span /></div>
            {visibleDocuments.map((doc) => <div className="table-row" key={doc.id}><span className="document-name"><input aria-label={`选择资料 ${doc.name}`} type="checkbox" checked={selectedDocs.includes(doc.id)} onChange={(event) => setSelectedDocs((items) => event.target.checked ? [...items, doc.id] : items.filter((id) => id !== doc.id))} /><FileText size={18} /><button type="button" className="document-open" title={browserCanOpen(doc) ? '打开资料' : '在文件管理器中定位'} onClick={() => void openDocument(doc)}><strong>{doc.name}</strong><small>{doc.source_type === 'web' ? doc.source_uri : doc.mime_type || '文件'}{doc.tag_ids.length ? ` · ${doc.tag_ids.map((id) => tags.find((tag) => tag.id === id)?.name).filter(Boolean).join('、')}` : ''}</small></button></span><span><StatusBadge status={doc.status} /></span><span>{doc.chunk_count}</span>{doc.version_count > 1 ? <button className="version-link" title="查看可恢复的历史版本" onClick={() => void openVersions(doc)}>{doc.version_count - 1} 个</button> : <span>—</span>}<span>{new Date(doc.updated_at).toLocaleString()}</span>{trashView ? <span className="trash-document-actions"><button className="icon-button" title="恢复" onClick={() => void restoreSelected([doc.id], [])}><RefreshCw size={16} /></button><button className="icon-button danger" title="永久删除" onClick={() => setPurgeDocumentId(doc.id)}><Trash2 size={16} /></button></span> : <button className="icon-button danger" title="移入回收站" onClick={() => setDeleteId(doc.id)}><Trash2 size={16} /></button>}{doc.error && <small className="row-error" title={doc.error}>{doc.error}</small>}</div>)}
            {loadingMore && <div className="document-loading"><LoaderCircle className="spin" size={16} />加载更多资料</div>}
            {!visibleDocuments.length && <div className="table-empty"><FileText size={28} /><strong>当前文件夹没有资料</strong><span>可上传 PDF、Office、Markdown、代码或网页</span></div>}
          </div>
        </>}
        {trashView && !trashedFolders.length && !standaloneTrashDocuments.length && <div className="table-empty"><Trash2 size={28} /><strong>回收站为空</strong></div>}
      </section>
      {!trashView && <aside className="source-aside"><div className="panel-heading column-heading"><div><span className="eyebrow">TOOLS</span><h2>资料工具</h2><p>同步、导入与标签管理。</p></div></div><div className="aside-card"><span className="aside-icon"><BookOpen size={18} /></span><h3>Zotero Collections</h3><p>选择需要同步的 collection，其余资料稍后手动同步。</p><button className="primary wide" title={retrievalDisabled ? retrievalDisabledReason : undefined} disabled={syncingZotero || retrievalDisabled} onClick={() => void openZotero()}><RefreshCw size={16} />选择并同步</button></div><div className="aside-card"><span className="aside-icon"><LinkIcon size={18} /></span><h3>导入网页</h3><form onSubmit={importUrl}><input type="url" disabled={retrievalDisabled} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" required /><button className="primary wide" title={retrievalDisabled ? retrievalDisabledReason : undefined} disabled={importingWeb || retrievalDisabled}>{importingWeb && <LoaderCircle className="spin" size={16} />}导入当前文件夹</button></form></div><div className="aside-card tag-card"><span className="aside-icon"><Plus size={18} /></span><h3>资料标签</h3><p>先勾选资料，在上方批量添加标签。点击标签可跨文件夹筛选，再次点击可取消。</p><form onSubmit={createTag}><input value={newTagName} onChange={(event) => setNewTagName(event.target.value)} placeholder="新标签名称" required /><button>创建标签</button></form><div className="tag-cloud">{tags.map((tag) => <div className={activeTagId === tag.id ? 'tag-item active' : 'tag-item'} style={{ borderColor: tag.color }} key={tag.id}><button className="tag-filter-button" aria-pressed={activeTagId === tag.id} onClick={() => setActiveTagId((current) => current === tag.id ? null : tag.id)}><span>{tag.name}</span><small>{tag.document_count}</small></button><button className="tag-delete-button" title={`删除标签 ${tag.name}`} aria-label={`删除标签 ${tag.name}`} onClick={() => setDeleteTagId(tag.id)}><X size={12} /></button></div>)}</div></div></aside>}
      {newFolderName !== null && <TextInputDialog title="新建文件夹" value={newFolderName} onChange={setNewFolderName} onClose={() => setNewFolderName(null)} onConfirm={() => void createFolder()} />}
      {renameFolderName !== null && <TextInputDialog title="重命名文件夹" value={renameFolderName} onChange={setRenameFolderName} onClose={() => setRenameFolderName(null)} onConfirm={() => void renameFolder()} />}
      {moveFolderOpen && selectedFolderRecord && <Modal title="移动文件夹" onClose={() => setMoveFolderOpen(false)}><div className="folder-move-form"><label><span>新的上级文件夹</span><select value={moveFolderTarget} onChange={(event) => setMoveFolderTarget(event.target.value)}><option value="">根目录</option>{folders.filter((folder) => folder.id !== selectedFolder && !isFolderDescendant(folder, selectedFolderRecord.id, folders)).map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder, folders)}</option>)}</select></label><button className="primary wide" onClick={() => void moveFolder()}>确认移动</button></div></Modal>}
      {deleteFolderOpen && selectedFolderRecord && <ConfirmDialog title="移入回收站" description={`“${selectedFolderRecord.name}”及其子文件夹和资料将保留 30 天。`} onClose={() => setDeleteFolderOpen(false)} onConfirm={() => void deleteFolder()} />}
      {deleteId && <ConfirmDialog title="移入回收站" description="资料将保留 30 天，可在回收站恢复。" onClose={() => setDeleteId(null)} onConfirm={() => void trashDocuments([deleteId])} />}
      {bulkDeleteOpen && <ConfirmDialog title="移入回收站" description={`将 ${selectedDocs.length} 项资料移入回收站并保留 30 天。`} onClose={() => setBulkDeleteOpen(false)} onConfirm={() => void trashDocuments(selectedDocs)} />}
      {purgeOpen && <ConfirmDialog title="永久删除所选项目" description={`将永久删除 ${trashSelectionCount} 个所选资料或文件夹及其文件、版本和索引，无法恢复。`} onClose={() => setPurgeOpen(false)} onConfirm={() => void purgeSelected()} />}
      {purgeFolderId && <ConfirmDialog title="永久删除文件夹" description="将永久删除该文件夹、子文件夹及其中全部资料，无法恢复。" onClose={() => setPurgeFolderId(null)} onConfirm={() => void purgeFolder()} />}
      {purgeDocumentId && <ConfirmDialog title="永久删除资料" description={`将永久删除“${documents.find((document) => document.id === purgeDocumentId)?.name || ''}”的文件、版本和索引，无法恢复。`} onClose={() => setPurgeDocumentId(null)} onConfirm={() => void purgeDocument()} />}
      {deleteTagId && <ConfirmDialog title="删除标签" description={`删除“${tags.find((tag) => tag.id === deleteTagId)?.name || ''}”标签？资料本身不会被删除。`} onClose={() => setDeleteTagId(null)} onConfirm={() => void deleteTag()} />}
      {pendingUpload && <Modal title="发现同名资料" onClose={() => setPendingUpload(null)}><p className="dialog-description">当前文件夹已有同名资料，请选择处理方式。</p><div className="dialog-actions"><button onClick={() => setPendingUpload(null)}>取消</button><button disabled={retrievalDisabled} onClick={() => void upload(pendingUpload, 'copy')}>保留副本</button><button className="primary" disabled={retrievalDisabled} onClick={() => void upload(pendingUpload, 'replace')}>更新现有资料</button></div></Modal>}
      {importPreview && <Modal className="import-preview-modal" title={`同步预览 · ${importPreview.root_name}`} onClose={() => void cancelDirectoryImport()}><div className="import-summary">{Object.entries(importPreview.summary).map(([type, count]) => <span className={type} key={type}><strong>{count}</strong>{IMPORT_CHANGE_LABELS[type] || type}</span>)}</div><div className="import-entry-head"><span>变更</span><span>资料路径</span><span>大小</span></div><div className="import-entry-list">{importPreview.entries.filter((entry) => entry.change_type !== 'unchanged').map((entry) => <div key={`${entry.change_type}-${entry.relative_path}`}><b className={entry.change_type}>{IMPORT_CHANGE_LABELS[entry.change_type] || entry.change_type}</b><span className="import-entry-path">{entry.previous_path && <small title={entry.previous_path}>{entry.previous_path} →</small>}<strong title={entry.relative_path}>{entry.relative_path}</strong></span><small className="import-entry-size">{formatFileSize(entry.size_bytes)}</small></div>)}</div><div className="dialog-actions"><button onClick={() => void cancelDirectoryImport()}>取消</button><button className="primary" disabled={retrievalDisabled} onClick={() => void applyDirectoryImport()}>应用同步</button></div></Modal>}
      {versions && <Modal title={`版本历史 · ${versions.document.name}`} onClose={() => setVersions(null)}><div className="version-list">{versions.items.map((version) => <div key={version.id}><span><strong>版本 {version.version_number}{version.is_active ? ' · 当前' : ''}</strong><small>{new Date(version.created_at).toLocaleString()} · {version.chunk_count} 个子块</small></span><button disabled={version.is_active || version.status !== 'succeeded'} onClick={() => void restoreVersion(version)}>恢复此版本</button></div>)}</div></Modal>}
      {zoteroCollections && <Modal title="选择 Zotero Collection" onClose={() => setZoteroCollections(null)}><div className="zotero-collection-list">{orderedZoteroCollections(zoteroCollections).map(({ collection, depth }) => <label key={collection.key} style={{ paddingLeft: 12 + depth * 18 }}><input type="checkbox" checked={selectedCollections.includes(collection.key)} onChange={(event) => setSelectedCollections((values) => event.target.checked ? [...values, collection.key] : values.filter((key) => key !== collection.key))} /><span>{collection.name}</span><small>{collection.item_count}</small></label>)}</div><button className="primary wide" disabled={retrievalDisabled || (!syncingZotero && !selectedCollections.length)} onClick={() => syncingZotero ? void cancelZotero() : void syncZotero()}>{syncingZotero ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}{syncingZotero ? '取消同步' : '同步选中项目'}</button></Modal>}
    </div>
  )
}
