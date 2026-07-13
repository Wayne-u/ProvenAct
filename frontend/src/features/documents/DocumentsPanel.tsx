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
import { ErrorNote, Modal, StatusBadge } from '../../app/AppPrimitives'

function folderChildren(folders: DocumentFolder[], parentId: string | null): DocumentFolder[] {
  return folders.filter((item) => item.parent_id === parentId).sort((a, b) => a.name.localeCompare(b.name))
}

function folderHasChildren(folders: DocumentFolder[], folderId: string): boolean {
  return folders.some((item) => item.parent_id === folderId)
}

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

export function DocumentsPanel({ kb }: { kb: KnowledgeBase }) {
  const [documents, setDocuments] = useState<Document[]>([])
  const [documentTotal, setDocumentTotal] = useState(0)
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null)
  const [selectedDocs, setSelectedDocs] = useState<string[]>([])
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
  const [page, setPage] = useState(0)
  const [search, setSearch] = useState('')
  const [trashView, setTrashView] = useState(false)
  const [importPreview, setImportPreview] = useState<DirectoryImportPreview | null>(null)
  const [pendingUpload, setPendingUpload] = useState<File[] | null>(null)
  const [versions, setVersions] = useState<{ document: Document; items: DocumentVersion[] } | null>(null)
  const [trashedFolders, setTrashedFolders] = useState<Array<{ id: string; name: string; deleted_at: string; purge_after: string }>>([])
  const [purgeFolderId, setPurgeFolderId] = useState<string | null>(null)
  const [newTagName, setNewTagName] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const directoryInput = useRef<HTMLInputElement>(null)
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
  useEffect(() => { setSelectedDocs([]); setPage(0) }, [kb.id, selectedFolder, trashView, search])

  const refresh = useCallback(async (folderId: string | null = selectedFolder) => {
    const query = new URLSearchParams({ offset: String(page * 50), limit: '50' })
    if (folderId && !trashView) query.set('folder_id', folderId)
    if (search.trim()) query.set('search', search.trim())
    if (trashView) query.set('trash', 'true')
    const [docs, folderData, currentJobs, tagData, trashFolderData] = await Promise.all([
      api<DocumentList>(`/knowledge-bases/${kb.id}/documents?${query}`),
      api<DocumentFolder[]>(`/knowledge-bases/${kb.id}/folders`),
      api<Job[]>(`/jobs?knowledge_base_id=${kb.id}`),
      api<DocumentTag[]>(`/knowledge-bases/${kb.id}/tags`),
      trashView ? api<Array<{ id: string; name: string; deleted_at: string; purge_after: string }>>(`/knowledge-bases/${kb.id}/trash/folders`) : Promise.resolve([]),
    ])
    setDocuments(docs.items); setDocumentTotal(docs.total); setFolders(folderData); setJobs(currentJobs); setTags(tagData); setTrashedFolders(trashFolderData)
  }, [kb.id, page, search, selectedFolder, trashView])
  useEffect(() => { void refresh() }, [refresh])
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
  const restoreSelected = async (ids = selectedDocs) => {
    await api('/trash/restore', { method: 'POST', body: JSON.stringify({ document_ids: ids, folder_ids: [] }) })
    setSelectedDocs([]); await refresh()
  }
  const purgeSelected = async () => {
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: selectedDocs, folder_ids: [] }) })
    setSelectedDocs([]); setPurgeOpen(false); await refresh()
  }
  const openVersions = async (document: Document) => {
    try { setVersions({ document, items: await api<DocumentVersion[]>(`/documents/${document.id}/versions`) }) }
    catch (value) { setError((value as Error).message) }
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
    event.preventDefault(); setImportingWeb(true); setError('')
    try { await api(`/knowledge-bases/${kb.id}/sources/web`, { method: 'POST', body: JSON.stringify({ url, folder_id: selectedFolder }) }); setUrl(''); await refresh() }
    catch (value) { setError((value as Error).message) } finally { setImportingWeb(false) }
  }
  const openZotero = async () => {
    try { setZoteroCollections(await api<ZoteroCollection[]>('/sources/zotero/collections')) }
    catch (value) { setError((value as Error).message) }
  }
  const syncZotero = async () => {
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

  return (
    <div className="documents-layout">
      <aside className="folder-panel">
        <div className="folder-heading"><div><span className="eyebrow">FOLDERS</span><h3>资料文件夹</h3></div><button aria-label="新建文件夹" onClick={() => setNewFolderName('')}><FolderPlus size={16} /></button></div>
        <button className={!selectedFolder && !trashView ? 'folder-row active' : 'folder-row'} onClick={() => { setTrashView(false); setSelectedFolder(null) }}><Database size={14} /><span>全部资料</span></button>
        <button className={trashView ? 'folder-row active' : 'folder-row'} onClick={() => { setTrashView(true); setSelectedFolder(null) }}><Trash2 size={14} /><span>回收站</span></button>
        {(() => {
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
                  <button type="button" className="folder-select" onClick={() => { setSelectedFolder(folder.id); setFolderMenuId(null) }}>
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
      </aside>
      <section className="document-main">
        <div className="panel-heading"><div><span className="eyebrow">SOURCES</span><h2>{trashView ? '回收站' : selectedFolder ? folderPath(folders.find((item) => item.id === selectedFolder)!, folders) : '全部资料'}</h2><p>{trashView ? '资料保留 30 天，可恢复或永久删除。' : '主文件夹管理位置，标签用于额外分类。'}</p></div>{!trashView && <div className="button-row"><button disabled={uploading} onClick={() => directoryInput.current?.click()}><FolderUp size={16} />同步目录</button><button className="primary" disabled={uploading && !uploadJobIds.length} onClick={() => uploading ? void cancelUpload() : fileInput.current?.click()}>{uploading ? <LoaderCircle className="spin" size={16} /> : <Upload size={16} />}{uploading ? '停止上传' : '上传文件'}</button></div>}</div>
        <div className="document-filters"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索资料名称" /><span>{documentTotal} 项</span></div>
        <input hidden multiple ref={fileInput} type="file" onChange={(e) => void upload(e.target.files)} />
        <input hidden multiple ref={directoryInput} type="file" {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} onChange={(e) => void previewDirectory(e.target.files)} />
        {error && <ErrorNote>{error}</ErrorNote>}{notice && <div className="toast-note">{notice}<button onClick={() => setNotice('')}><X size={14} /></button></div>}
        {!!activeJobs.length && <div className="job-strip"><LoaderCircle className="spin" size={17} /><div><strong>{activeJobs.length} 项资料正在建立索引</strong><span><i style={{ width: `${Math.max(...activeJobs.map((item) => item.progress || 0))}%` }} /></span></div></div>}
        {!!selectedDocs.length && <div className="bulk-bar"><div className="bulk-summary"><strong>{selectedDocs.length}</strong><span>项已选择</span><button onClick={() => setSelectedDocs([])}>取消选择</button></div>{trashView ? <div className="bulk-actions"><button onClick={() => void restoreSelected()}>恢复</button><button className="danger" onClick={() => setPurgeOpen(true)}><Trash2 size={14} />永久删除</button></div> : <div className="bulk-actions"><label>移动到<select defaultValue="" onChange={(event) => { if (event.target.value) void bulkAdd(event.target.value); event.target.value = '' }}><option value="">选择文件夹</option>{folders.map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder, folders)}</option>)}</select></label><label>添加标签<select defaultValue="" onChange={(event) => { if (event.target.value) void bulkTag(event.target.value); event.target.value = '' }}><option value="">选择标签</option>{tags.map((tag) => <option key={tag.id} value={tag.id}>{tag.name}</option>)}</select></label><button className="danger" onClick={() => setBulkDeleteOpen(true)}><Trash2 size={14} />移入回收站</button></div>}</div>}
        {selectedDocs.length > 0 && selectedDocs.length === documents.length && documentTotal > documents.length && <button className="select-all-results" onClick={() => void selectAllResults()}>选择符合条件的全部 {documentTotal} 项</button>}
        {trashView && trashedFolders.length > 0 && <div className="trash-folder-list">{trashedFolders.map((folder) => <div key={folder.id}><Folder size={15} /><span><strong>{folder.name}</strong><small>{new Date(folder.deleted_at).toLocaleString()}</small></span><button onClick={() => void restoreFolder(folder.id)}>恢复</button><button className="danger" onClick={() => setPurgeFolderId(folder.id)}>永久删除</button></div>)}</div>}
        <div className="document-table">
          <div className="table-row table-head"><span className="document-name"><input aria-label="全选资料" type="checkbox" checked={documents.length > 0 && selectedDocs.length === documents.length} onChange={(event) => setSelectedDocs(event.target.checked ? documents.map((doc) => doc.id) : [])} />资料</span><span>状态</span><span>子块</span><span>更新时间</span><span /></div>
          {documents.map((doc) => <div className="table-row" key={doc.id}><span className="document-name"><input type="checkbox" checked={selectedDocs.includes(doc.id)} onChange={(event) => setSelectedDocs((items) => event.target.checked ? [...items, doc.id] : items.filter((id) => id !== doc.id))} /><FileText size={18} /><span><strong>{doc.name}</strong><small>{doc.source_type === 'web' ? doc.source_uri : doc.mime_type || '文件'}{doc.tag_ids.length ? ` · ${doc.tag_ids.map((id) => tags.find((tag) => tag.id === id)?.name).filter(Boolean).join('、')}` : ''}</small></span></span><span><StatusBadge status={doc.status} /></span><button className="version-link" onClick={() => void openVersions(doc)}>{doc.version_count} 版</button><span>{new Date(doc.updated_at).toLocaleString()}</span>{trashView ? <button className="icon-button" title="恢复" onClick={() => void restoreSelected([doc.id])}><RefreshCw size={16} /></button> : <button className="icon-button danger" title="移入回收站" onClick={() => setDeleteId(doc.id)}><Trash2 size={16} /></button>}{doc.error && <small className="row-error" title={doc.error}>{doc.error}</small>}</div>)}
          {!documents.length && <div className="table-empty"><FileText size={28} /><strong>当前文件夹没有资料</strong><span>可上传 PDF、Office、Markdown、代码或网页</span></div>}
        </div>
        {documentTotal > 50 && <div className="pagination"><button disabled={page === 0} onClick={() => setPage((value) => value - 1)}>上一页</button><span>第 {page + 1} / {Math.ceil(documentTotal / 50)} 页</span><button disabled={(page + 1) * 50 >= documentTotal} onClick={() => setPage((value) => value + 1)}>下一页</button></div>}
      </section>
      <aside className="source-aside"><div className="aside-card"><span className="aside-icon"><BookOpen size={18} /></span><h3>Zotero Collections</h3><p>选择需要同步的 collection，其余资料稍后手动同步。</p><button className="primary wide" disabled={syncingZotero} onClick={() => void openZotero()}><RefreshCw size={16} />选择并同步</button></div><div className="aside-card"><span className="aside-icon"><LinkIcon size={18} /></span><h3>导入网页</h3><form onSubmit={importUrl}><input type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" required /><button className="primary wide" disabled={importingWeb}>{importingWeb && <LoaderCircle className="spin" size={16} />}导入当前文件夹</button></form></div><div className="aside-card"><span className="aside-icon"><Plus size={18} /></span><h3>资料标签</h3><form onSubmit={createTag}><input value={newTagName} onChange={(event) => setNewTagName(event.target.value)} placeholder="新标签名称" required /><button>创建标签</button></form><div className="tag-cloud">{tags.map((tag) => <span key={tag.id} style={{ borderColor: tag.color }}>{tag.name}<small>{tag.document_count}</small></span>)}</div></div></aside>
      {newFolderName !== null && <TextInputDialog title="新建文件夹" value={newFolderName} onChange={setNewFolderName} onClose={() => setNewFolderName(null)} onConfirm={() => void createFolder()} />}
      {renameFolderName !== null && <TextInputDialog title="重命名文件夹" value={renameFolderName} onChange={setRenameFolderName} onClose={() => setRenameFolderName(null)} onConfirm={() => void renameFolder()} />}
      {moveFolderOpen && selectedFolderRecord && <Modal title="移动文件夹" onClose={() => setMoveFolderOpen(false)}><div className="folder-move-form"><label><span>新的上级文件夹</span><select value={moveFolderTarget} onChange={(event) => setMoveFolderTarget(event.target.value)}><option value="">根目录</option>{folders.filter((folder) => folder.id !== selectedFolder && !isFolderDescendant(folder, selectedFolderRecord.id, folders)).map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder, folders)}</option>)}</select></label><button className="primary wide" onClick={() => void moveFolder()}>确认移动</button></div></Modal>}
      {deleteFolderOpen && selectedFolderRecord && <ConfirmDialog title="移入回收站" description={`“${selectedFolderRecord.name}”及其子文件夹和资料将保留 30 天。`} onClose={() => setDeleteFolderOpen(false)} onConfirm={() => void deleteFolder()} />}
      {deleteId && <ConfirmDialog title="移入回收站" description="资料将保留 30 天，可在回收站恢复。" onClose={() => setDeleteId(null)} onConfirm={() => void trashDocuments([deleteId])} />}
      {bulkDeleteOpen && <ConfirmDialog title="移入回收站" description={`将 ${selectedDocs.length} 项资料移入回收站并保留 30 天。`} onClose={() => setBulkDeleteOpen(false)} onConfirm={() => void trashDocuments(selectedDocs)} />}
      {purgeOpen && <ConfirmDialog title="永久删除资料" description={`将永久删除 ${selectedDocs.length} 项资料的文件、版本和索引，无法恢复。`} onClose={() => setPurgeOpen(false)} onConfirm={() => void purgeSelected()} />}
      {purgeFolderId && <ConfirmDialog title="永久删除文件夹" description="将永久删除该文件夹、子文件夹及其中全部资料，无法恢复。" onClose={() => setPurgeFolderId(null)} onConfirm={() => void purgeFolder()} />}
      {pendingUpload && <Modal title="发现同名资料" onClose={() => setPendingUpload(null)}><p className="dialog-description">当前文件夹已有同名资料，请选择处理方式。</p><div className="dialog-actions"><button onClick={() => setPendingUpload(null)}>取消</button><button onClick={() => void upload(pendingUpload, 'copy')}>保留副本</button><button className="primary" onClick={() => void upload(pendingUpload, 'replace')}>更新现有资料</button></div></Modal>}
      {importPreview && <Modal title={`同步预览 · ${importPreview.root_name}`} onClose={() => void cancelDirectoryImport()}><div className="import-summary">{Object.entries(importPreview.summary).map(([type, count]) => <span key={type}><strong>{count}</strong>{({ new: '新增', updated: '更新', renamed: '改名', deleted: '删除', unchanged: '未变化', unsupported: '不支持' } as Record<string, string>)[type] || type}</span>)}</div><div className="import-entry-list">{importPreview.entries.filter((entry) => entry.change_type !== 'unchanged').map((entry) => <div key={`${entry.change_type}-${entry.relative_path}`}><b>{entry.change_type}</b><span>{entry.previous_path ? `${entry.previous_path} → ` : ''}{entry.relative_path}</span></div>)}</div><div className="dialog-actions"><button onClick={() => void cancelDirectoryImport()}>取消</button><button className="primary" onClick={() => void applyDirectoryImport()}>应用同步</button></div></Modal>}
      {versions && <Modal title={`版本历史 · ${versions.document.name}`} onClose={() => setVersions(null)}><div className="version-list">{versions.items.map((version) => <div key={version.id}><span><strong>版本 {version.version_number}{version.is_active ? ' · 当前' : ''}</strong><small>{new Date(version.created_at).toLocaleString()} · {version.chunk_count} 个子块</small></span><button disabled={version.is_active || version.status !== 'succeeded'} onClick={() => void restoreVersion(version)}>恢复此版本</button></div>)}</div></Modal>}
      {zoteroCollections && <Modal title="选择 Zotero Collection" onClose={() => setZoteroCollections(null)}><div className="zotero-collection-list">{orderedZoteroCollections(zoteroCollections).map(({ collection, depth }) => <label key={collection.key} style={{ paddingLeft: 12 + depth * 18 }}><input type="checkbox" checked={selectedCollections.includes(collection.key)} onChange={(event) => setSelectedCollections((values) => event.target.checked ? [...values, collection.key] : values.filter((key) => key !== collection.key))} /><span>{collection.name}</span><small>{collection.item_count}</small></label>)}</div><button className="primary wide" disabled={!syncingZotero && !selectedCollections.length} onClick={() => syncingZotero ? void cancelZotero() : void syncZotero()}>{syncingZotero ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}{syncingZotero ? '取消同步' : '同步选中项目'}</button></Modal>}
    </div>
  )
}



