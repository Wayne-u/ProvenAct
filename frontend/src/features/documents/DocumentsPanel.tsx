import {
  BookOpen,
  FileText,
  Folder,
  FolderUp,
  Link as LinkIcon,
  LoaderCircle,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react'
import { ConfirmDialog, TextInputDialog } from '../../shared/Dialog'
import { api } from '../../shared/api'
import type {
  Document,
  DocumentVersion,
  KnowledgeBase,
} from '../../shared/types'
import { folderPath } from '../chat/mentions'
import { ragUnavailableMessage } from '../rag/capability'
import { ErrorNote, Modal, StatusBadge } from '../../app/AppPrimitives'
import { DocumentFolderPanel } from './DocumentFolderPanel'
import { DocumentTrashTree } from './DocumentTrashTree'
import {
  browserCanOpen,
  formatFileSize,
  IMPORT_CHANGE_LABELS,
  isFolderDescendant,
  orderedZoteroCollections,
} from './documentLibraryModel'
import { useDocumentImports } from './useDocumentImports'
import { useDocumentLibraryData } from './useDocumentLibraryData'

export function DocumentsPanel({ kb }: { kb: KnowledgeBase }) {
  const retrievalDisabled = !kb.retrieval_available
  const retrievalDisabledReason = ragUnavailableMessage(kb)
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
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [activeTagId, setActiveTagId] = useState<string | null>(null)
  const [deleteTagId, setDeleteTagId] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [trashView, setTrashView] = useState(false)
  const [versions, setVersions] = useState<{ document: Document; items: DocumentVersion[] } | null>(null)
  const [expandedTrashFolders, setExpandedTrashFolders] = useState<Set<string>>(new Set())
  const [purgeFolderId, setPurgeFolderId] = useState<string | null>(null)
  const [purgeDocumentId, setPurgeDocumentId] = useState<string | null>(null)
  const [pendingPurge, setPendingPurge] = useState<{ documentIds: string[]; folderIds: string[] } | null>(null)
  const [newTagName, setNewTagName] = useState('')
  const [busyAction, setBusyAction] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const directoryInput = useRef<HTMLInputElement>(null)
  const actionLock = useRef('')
  const selectionRequest = useRef(0)
  const selectionScope = JSON.stringify([kb.id, selectedFolder, trashView, search.trim(), activeTagId])
  const selectionScopeRef = useRef(selectionScope)
  useEffect(() => {
    selectionScopeRef.current = selectionScope
    selectionRequest.current += 1
    setSelectedDocs([]); setSelectedTrashFolders([])
  }, [selectionScope])

  const {
    documentTotal,
    documents,
    folders,
    jobs,
    loadMore,
    loadingMore,
    refresh,
    tags,
    trashedFolders,
  } = useDocumentLibraryData({
    activeTagId,
    knowledgeBaseId: kb.id,
    reportError: setError,
    search,
    selectedFolderId: selectedFolder,
    trashView,
  })
  const {
    applyDirectoryImport,
    applyingDirectoryImport,
    cancelingDirectoryImport,
    cancelingZotero,
    cancelDirectoryImport,
    cancelUpload,
    cancelZotero,
    importPreview,
    importingWeb,
    importUrl,
    openZotero,
    pendingUpload,
    previewDirectory,
    selectedCollections,
    setPendingUpload,
    setSelectedCollections,
    setUrl,
    setZoteroCollections,
    syncingZotero,
    syncZotero,
    upload,
    uploadCancelable,
    uploadCancelPending,
    uploadSubmitting,
    url,
    zoteroCollections,
  } = useDocumentImports({
    knowledgeBaseId: kb.id,
    jobs,
    selectedFolderId: selectedFolder,
    retrievalDisabled,
    retrievalDisabledReason,
    refresh,
    reportError: setError,
    reportNotice: setNotice,
  })
  useEffect(() => {
    if (!pendingPurge) return
    const hasPendingItems = pendingPurge.documentIds.some((id) => documents.some((document) => document.id === id))
      || pendingPurge.folderIds.some((id) => trashedFolders.some((folder) => folder.id === id))
    if (!hasPendingItems) {
      setPendingPurge(null)
      return
    }
    const timer = window.setTimeout(() => {
      void refresh().catch((reason: Error) => setError(reason.message))
    }, 500)
    return () => window.clearTimeout(timer)
  }, [documents, pendingPurge, refresh, trashedFolders])

  const performAction = useCallback(async (key: string, action: () => Promise<void>) => {
    if (actionLock.current) return
    actionLock.current = key
    setBusyAction(key)
    setError('')
    try {
      await action()
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      actionLock.current = ''
      setBusyAction('')
    }
  }, [])
  const refreshAfterMutation = async (success: string) => {
    try { await refresh() }
    catch (reason) { setError(`${success}，但资料列表刷新失败：${(reason as Error).message}`) }
  }

  const createFolder = async () => {
    const name = newFolderName?.trim(); if (!name) return
    await api(`/knowledge-bases/${kb.id}/folders`, { method: 'POST', body: JSON.stringify({ name, parent_id: selectedFolder }) })
    setNewFolderName(null); await refreshAfterMutation('文件夹已创建')
  }
  const bulkAdd = async (folderId: string) => {
    if (!selectedDocs.length || !folderId) return
    await api('/documents/move', { method: 'POST', body: JSON.stringify({ document_ids: selectedDocs, folder_id: folderId }) })
    setSelectedDocs([]); await refreshAfterMutation('资料已移动')
  }
  const bulkTag = async (tagId: string) => {
    if (!selectedDocs.length || !tagId) return
    await api('/documents/tags', { method: 'POST', body: JSON.stringify({ document_ids: selectedDocs, add_tag_ids: [tagId], remove_tag_ids: [] }) })
    setSelectedDocs([]); await refreshAfterMutation('标签已添加')
  }
  const selectAllResults = async () => {
    const request = ++selectionRequest.current
    const requestScope = selectionScope
    const query = new URLSearchParams()
    if (selectedFolder && !trashView) query.set('folder_id', selectedFolder)
    if (search.trim()) query.set('search', search.trim())
    if (activeTagId && !trashView) query.set('tag_id', activeTagId)
    if (trashView) query.set('trash', 'true')
    try {
      const ids = await api<string[]>(`/knowledge-bases/${kb.id}/document-ids?${query}`)
      if (request === selectionRequest.current && requestScope === selectionScopeRef.current) setSelectedDocs(ids)
    } catch (value) {
      if (request === selectionRequest.current && requestScope === selectionScopeRef.current) throw value
    }
  }
  const trashDocuments = async (ids: string[]) => {
    if (!ids.length) return
    await api('/trash', { method: 'POST', body: JSON.stringify({ document_ids: ids, folder_ids: [] }) })
    setSelectedDocs([]); setDeleteId(null); setBulkDeleteOpen(false); await refreshAfterMutation('资料已移入回收站')
  }
  const restoreSelected = async (documentIds = selectedDocs, folderIds = selectedTrashFolders) => {
    await api('/trash/restore', { method: 'POST', body: JSON.stringify({ document_ids: documentIds, folder_ids: folderIds }) })
    setSelectedDocs([]); setSelectedTrashFolders([]); await refreshAfterMutation('所选项目已恢复')
  }
  const purgeSelected = async () => {
    const documentIds = selectedDocs
    const folderIds = selectedTrashFolders
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: documentIds, folder_ids: folderIds }) })
    setPendingPurge({ documentIds, folderIds })
    setSelectedDocs([]); setSelectedTrashFolders([]); setPurgeOpen(false); await refreshAfterMutation('所选项目已永久删除')
  }
  const purgeDocument = async () => {
    if (!purgeDocumentId) return
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: [purgeDocumentId], folder_ids: [] }) })
    setPendingPurge({ documentIds: [purgeDocumentId], folderIds: [] })
    setPurgeDocumentId(null); await refreshAfterMutation('资料已永久删除')
  }
  const openVersions = async (document: Document) => {
    setError('')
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
    await performAction(`reveal:${document.id}`, async () => {
      await api(`/documents/${document.id}/reveal`, { method: 'POST' })
      setNotice(`已在文件管理器中定位“${document.name}”`)
    })
  }
  const restoreVersion = async (version: DocumentVersion) => {
    if (!versions) return
    await api(`/documents/${versions.document.id}/versions/${version.id}/restore`, { method: 'POST' })
    setVersions(null); await refreshAfterMutation('历史版本已恢复')
  }
  const restoreFolder = async (folderId: string) => {
    await api('/trash/restore', { method: 'POST', body: JSON.stringify({ document_ids: [], folder_ids: [folderId] }) })
    await refreshAfterMutation('文件夹已恢复')
  }
  const purgeFolder = async () => {
    if (!purgeFolderId) return
    await api('/trash/purge', { method: 'POST', body: JSON.stringify({ document_ids: [], folder_ids: [purgeFolderId] }) })
    setPendingPurge({ documentIds: [], folderIds: [purgeFolderId] })
    setPurgeFolderId(null); await refreshAfterMutation('文件夹已永久删除')
  }
  const createTag = async (event: FormEvent) => {
    event.preventDefault()
    const name = newTagName.trim()
    if (!name) return
    await performAction('create-tag', async () => {
      await api(`/knowledge-bases/${kb.id}/tags`, { method: 'POST', body: JSON.stringify({ name }) })
      setNewTagName(''); await refreshAfterMutation('标签已创建')
    })
  }
  const deleteTag = async () => {
    if (!deleteTagId) return
    await api(`/tags/${deleteTagId}`, { method: 'DELETE' })
    if (activeTagId === deleteTagId) setActiveTagId(null)
    setDeleteTagId(null)
    await refreshAfterMutation('标签已删除')
  }
  const renameFolder = async () => {
    const name = renameFolderName?.trim(); if (!selectedFolder || !name) return
    await api(`/folders/${selectedFolder}`, { method: 'PATCH', body: JSON.stringify({ name }) })
    setRenameFolderName(null); await refreshAfterMutation('文件夹已重命名')
  }
  const moveFolder = async () => {
    if (!selectedFolder) return
    await api(`/folders/${selectedFolder}`, { method: 'PATCH', body: JSON.stringify({ parent_id: moveFolderTarget || null }) })
    setMoveFolderOpen(false); setMoveFolderTarget(''); await refreshAfterMutation('文件夹已移动')
  }
  const deleteFolder = async () => {
    if (!selectedFolder) return
    await api('/trash', { method: 'POST', body: JSON.stringify({ document_ids: [], folder_ids: [selectedFolder] }) })
    setSelectedFolder(null)
    setDeleteFolderOpen(false)
    setNotice('文件夹已移入回收站')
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
  const uploadWorking = uploadSubmitting || uploadCancelable
  const uploadLabel = uploadSubmitting ? '正在提交…' : uploadCancelPending ? '正在取消…' : uploadCancelable ? '停止上传' : '上传文件'

  return (
    <div className={`documents-layout ${trashView ? 'trash-view' : ''} ${folderPanelOpen ? 'folder-panel-open' : ''}`}>
      {folderPanelOpen && <button className="folder-panel-backdrop" aria-label="关闭资料文件夹" onClick={() => setFolderPanelOpen(false)} />}
      <DocumentFolderPanel
        key={kb.id}
        folders={folders}
        knowledgeBaseId={kb.id}
        selectedFolderId={selectedFolder}
        trashView={trashView}
        onAction={(folder, action) => {
          setError('')
          setSelectedFolder(folder.id)
          if (action === 'rename') setRenameFolderName(folder.name)
          if (action === 'move') {
            setMoveFolderTarget(folder.parent_id || '')
            setMoveFolderOpen(true)
          }
          if (action === 'delete') setDeleteFolderOpen(true)
        }}
        onClose={() => setFolderPanelOpen(false)}
        onFocusFolder={(folder) => setSelectedFolder(folder.id)}
        onNewFolder={() => { setError(''); setNewFolderName('') }}
        onSelectAll={() => {
          setTrashView(false)
          setSelectedFolder(null)
          setFolderPanelOpen(false)
        }}
        onSelectFolder={(folder) => {
          setSelectedFolder(folder.id)
          setFolderPanelOpen(false)
        }}
        onSelectTrash={() => {
          setTrashView(true)
          setSelectedFolder(null)
          setFolderPanelOpen(false)
        }}
      />
      <section className="document-main">
        <div className="panel-heading column-heading"><div><span className="eyebrow">SOURCES</span><h2>{trashView ? '回收站' : selectedFolderRecord ? folderPath(selectedFolderRecord, folders) : '全部资料'}</h2><p>{trashView ? '资料保留 30 天，可恢复或永久删除。' : activeTagId ? `正在按标签“${tags.find((tag) => tag.id === activeTagId)?.name || ''}”筛选，与当前文件夹取交集。` : '文件夹决定资料位置；标签用于跨文件夹的附加分类。'}</p></div><div className="button-row"><button className="mobile-folder-button" aria-expanded={folderPanelOpen} onClick={() => setFolderPanelOpen((value) => !value)}><Folder size={15} />文件夹</button>{!trashView && <><button title={retrievalDisabled ? retrievalDisabledReason : undefined} disabled={uploadWorking || retrievalDisabled} onClick={() => directoryInput.current?.click()}><FolderUp size={16} />同步目录</button><button className="primary" title={!uploadWorking && retrievalDisabled ? retrievalDisabledReason : undefined} disabled={retrievalDisabled || uploadSubmitting || uploadCancelPending} onClick={() => uploadCancelable ? void cancelUpload() : fileInput.current?.click()}>{uploadSubmitting || uploadCancelPending ? <LoaderCircle className="spin" size={16} /> : <Upload size={16} />}{uploadLabel}</button></>}</div></div>
        <div className="document-filters"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索资料名称" /><span>{documentTotal} 项</span></div>
        {!trashView && activeTagId && <div className="active-tag-filter"><span>标签：{tags.find((tag) => tag.id === activeTagId)?.name}</span><button onClick={() => setActiveTagId(null)}><X size={13} />清除筛选</button></div>}
        <input hidden multiple ref={fileInput} type="file" disabled={retrievalDisabled} onChange={(event) => { const files = event.target.files ? Array.from(event.target.files) : null; event.target.value = ''; void upload(files) }} />
        <input hidden multiple ref={directoryInput} type="file" disabled={retrievalDisabled} {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} onChange={(event) => { const files = event.target.files ? Array.from(event.target.files) : null; event.target.value = ''; void previewDirectory(files) }} />
        {error && <ErrorNote>{error}</ErrorNote>}{notice && <div className="toast-note">{notice}<button onClick={() => setNotice('')}><X size={14} /></button></div>}
        {!trashView && !!activeJobs.length && <div className="job-strip"><LoaderCircle className="spin" size={17} /><div><strong>{activeJobs.length} 项资料正在建立索引</strong><span><i style={{ width: `${Math.max(...activeJobs.map((item) => item.progress || 0))}%` }} /></span></div></div>}
        {trashView && documents.length + trashedFolders.length > 0 && <label className="trash-select-all"><input type="checkbox" checked={allTrashSelected} onChange={(event) => toggleAllTrash(event.target.checked)} /><span><strong>全选回收站</strong><small>{documents.length} 项资料 · {trashedFolders.length} 个文件夹</small></span></label>}
        {!!(trashView ? trashSelectionCount : selectedDocs.length) && (
          <div className="bulk-bar">
            <div className="bulk-summary"><strong>{trashView ? trashSelectionCount : selectedDocs.length}</strong><span>项已选择</span><button disabled={Boolean(busyAction)} onClick={() => { setSelectedDocs([]); setSelectedTrashFolders([]) }}>取消选择</button></div>
            {trashView ? (
              <div className="bulk-actions">
                <button disabled={Boolean(busyAction)} onClick={() => void performAction('restore-selected', () => restoreSelected())}>恢复</button>
                <button className="danger" disabled={Boolean(busyAction)} onClick={() => { setError(''); setPurgeOpen(true) }}><Trash2 size={14} />永久删除</button>
              </div>
            ) : (
              <div className="bulk-actions">
                <label>移动到<select disabled={Boolean(busyAction)} defaultValue="" onChange={(event) => { const folderId = event.target.value; event.target.value = ''; if (folderId) void performAction('move-selected', () => bulkAdd(folderId)) }}><option value="">选择文件夹</option>{folders.map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder, folders)}</option>)}</select></label>
                <label>添加标签<select disabled={Boolean(busyAction)} defaultValue="" onChange={(event) => { const tagId = event.target.value; event.target.value = ''; if (tagId) void performAction('tag-selected', () => bulkTag(tagId)) }}><option value="">选择标签</option>{tags.map((tag) => <option key={tag.id} value={tag.id}>{tag.name}</option>)}</select></label>
                <button className="danger" disabled={Boolean(busyAction)} onClick={() => { setError(''); setBulkDeleteOpen(true) }}><Trash2 size={14} />移入回收站</button>
              </div>
            )}
          </div>
        )}
        {!trashView && selectedDocs.length > 0 && selectedDocs.length === visibleDocuments.length && documentTotal > visibleDocuments.length && <button className="select-all-results" disabled={Boolean(busyAction)} onClick={() => void performAction('select-all-results', selectAllResults)}>{busyAction === 'select-all-results' ? '正在选择…' : `选择符合条件的全部 ${documentTotal} 项`}</button>}
        {trashView && trashedFolders.length > 0 && (
          <DocumentTrashTree
            documents={documents}
            expandedFolderIds={expandedTrashFolders}
            folders={trashedFolders}
            selectedDocumentIds={selectedDocs}
            selectedFolderIds={selectedTrashFolders}
            onOpenDocument={(document) => void openDocument(document)}
            onOpenVersions={(document) => void openVersions(document)}
            onPurgeDocument={(documentId) => { setError(''); setPurgeDocumentId(documentId) }}
            onPurgeFolder={(folderId) => { setError(''); setPurgeFolderId(folderId) }}
            onRestoreDocument={(documentId) => void performAction(`restore-document:${documentId}`, () => restoreSelected([documentId], []))}
            onRestoreFolder={(folderId) => void performAction(`restore-folder:${folderId}`, () => restoreFolder(folderId))}
            onSelectDocument={(documentId, selected) => setSelectedDocs((items) => (
              selected ? [...items, documentId] : items.filter((id) => id !== documentId)
            ))}
            onSelectFolder={(folderId, selected) => setSelectedTrashFolders((items) => (
              selected ? [...items, folderId] : items.filter((id) => id !== folderId)
            ))}
            onToggleExpanded={(folderId) => setExpandedTrashFolders((current) => {
              const next = new Set(current)
              if (next.has(folderId)) next.delete(folderId)
              else next.add(folderId)
              return next
            })}
          />
        )}
        {(!trashView || standaloneTrashDocuments.length > 0) && <>
          {trashView && <h3 className="trash-document-heading">单独删除的资料</h3>}
          <div className="document-table" onScroll={(event) => { const element = event.currentTarget; if (element.scrollHeight - element.scrollTop - element.clientHeight < 120) void loadMore() }}>
            <div className="table-row table-head"><span className="document-name"><input aria-label="全选资料" type="checkbox" checked={visibleDocuments.length > 0 && selectedDocs.length === visibleDocuments.length} onChange={(event) => setSelectedDocs(event.target.checked ? visibleDocuments.map((doc) => doc.id) : [])} /><span className="document-column-title">资料</span></span><span>状态</span><span>子块</span><span title="不含当前版本，仅统计可恢复的旧版本">历史</span><span>更新时间</span><span /></div>
            {visibleDocuments.map((doc) => <div className="table-row" key={doc.id}><span className="document-name"><input aria-label={`选择资料 ${doc.name}`} type="checkbox" checked={selectedDocs.includes(doc.id)} onChange={(event) => setSelectedDocs((items) => event.target.checked ? [...items, doc.id] : items.filter((id) => id !== doc.id))} /><FileText size={18} /><button type="button" className="document-open" title={browserCanOpen(doc) ? '打开资料' : '在文件管理器中定位'} onClick={() => void openDocument(doc)}><strong>{doc.name}</strong><small>{doc.source_type === 'web' ? doc.source_uri : doc.mime_type || '文件'}{doc.tag_ids.length ? ` · ${doc.tag_ids.map((id) => tags.find((tag) => tag.id === id)?.name).filter(Boolean).join('、')}` : ''}</small></button></span><span><StatusBadge status={doc.status} /></span><span>{doc.chunk_count}</span>{doc.version_count > 1 ? <button className="version-link" title="查看可恢复的历史版本" onClick={() => void openVersions(doc)}>{doc.version_count - 1} 个</button> : <span>—</span>}<span>{new Date(doc.updated_at).toLocaleString()}</span>{trashView ? <span className="trash-document-actions"><button className="icon-button" disabled={Boolean(busyAction)} title="恢复" onClick={() => void performAction(`restore-document:${doc.id}`, () => restoreSelected([doc.id], []))}><RefreshCw size={16} /></button><button className="icon-button danger" disabled={Boolean(busyAction)} title="永久删除" onClick={() => { setError(''); setPurgeDocumentId(doc.id) }}><Trash2 size={16} /></button></span> : <button className="icon-button danger" disabled={Boolean(busyAction)} title="移入回收站" onClick={() => { setError(''); setDeleteId(doc.id) }}><Trash2 size={16} /></button>}{doc.error && <small className="row-error" title={doc.error}>{doc.error}</small>}</div>)}
            {loadingMore && <div className="document-loading"><LoaderCircle className="spin" size={16} />加载更多资料</div>}
            {!visibleDocuments.length && <div className="table-empty"><FileText size={28} /><strong>当前文件夹没有资料</strong><span>可上传 PDF、Office、Markdown、代码或网页</span></div>}
          </div>
        </>}
        {trashView && !trashedFolders.length && !standaloneTrashDocuments.length && <div className="table-empty"><Trash2 size={28} /><strong>回收站为空</strong></div>}
      </section>
      {!trashView && <aside className="source-aside"><div className="panel-heading column-heading"><div><span className="eyebrow">TOOLS</span><h2>资料工具</h2><p>同步、导入与标签管理。</p></div></div><div className="aside-card"><span className="aside-icon"><BookOpen size={18} /></span><h3>Zotero Collections</h3><p>选择需要同步的 collection，其余资料稍后手动同步。</p><button className="primary wide" title={retrievalDisabled ? retrievalDisabledReason : undefined} disabled={syncingZotero || retrievalDisabled} onClick={() => void openZotero()}><RefreshCw size={16} />选择并同步</button></div><div className="aside-card"><span className="aside-icon"><LinkIcon size={18} /></span><h3>导入网页</h3><form onSubmit={importUrl}><input type="url" disabled={retrievalDisabled} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" required /><button className="primary wide" title={retrievalDisabled ? retrievalDisabledReason : undefined} disabled={importingWeb || retrievalDisabled}>{importingWeb && <LoaderCircle className="spin" size={16} />}导入当前文件夹</button></form></div><div className="aside-card tag-card"><span className="aside-icon"><Plus size={18} /></span><h3>资料标签</h3><p>先勾选资料，在上方批量添加标签。点击标签可跨文件夹筛选，再次点击可取消。</p><form onSubmit={createTag}><input disabled={Boolean(busyAction)} value={newTagName} onChange={(event) => setNewTagName(event.target.value)} placeholder="新标签名称" required /><button disabled={Boolean(busyAction)}>{busyAction === 'create-tag' ? '正在创建…' : '创建标签'}</button></form><div className="tag-cloud">{tags.map((tag) => <div className={activeTagId === tag.id ? 'tag-item active' : 'tag-item'} style={{ borderColor: tag.color }} key={tag.id}><button className="tag-filter-button" aria-pressed={activeTagId === tag.id} onClick={() => setActiveTagId((current) => current === tag.id ? null : tag.id)}><span>{tag.name}</span><small>{tag.document_count}</small></button><button className="tag-delete-button" disabled={Boolean(busyAction)} title={`删除标签 ${tag.name}`} aria-label={`删除标签 ${tag.name}`} onClick={() => { setError(''); setDeleteTagId(tag.id) }}><X size={12} /></button></div>)}</div></div></aside>}
      {newFolderName !== null && <TextInputDialog title="新建文件夹" value={newFolderName} busy={busyAction === 'create-folder'} error={error} onChange={setNewFolderName} onClose={() => setNewFolderName(null)} onConfirm={() => void performAction('create-folder', createFolder)} />}
      {renameFolderName !== null && <TextInputDialog title="重命名文件夹" value={renameFolderName} busy={busyAction === 'rename-folder'} error={error} onChange={setRenameFolderName} onClose={() => setRenameFolderName(null)} onConfirm={() => void performAction('rename-folder', renameFolder)} />}
      {moveFolderOpen && selectedFolderRecord && <Modal title="移动文件夹" onClose={() => { if (!busyAction) setMoveFolderOpen(false) }}><div className="folder-move-form"><label><span>新的上级文件夹</span><select disabled={Boolean(busyAction)} value={moveFolderTarget} onChange={(event) => setMoveFolderTarget(event.target.value)}><option value="">根目录</option>{folders.filter((folder) => folder.id !== selectedFolder && !isFolderDescendant(folder, selectedFolderRecord.id, folders)).map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder, folders)}</option>)}</select></label>{error && <ErrorNote>{error}</ErrorNote>}<button className="primary wide" disabled={Boolean(busyAction)} onClick={() => void performAction('move-folder', moveFolder)}>{busyAction === 'move-folder' ? '正在移动…' : '确认移动'}</button></div></Modal>}
      {deleteFolderOpen && selectedFolderRecord && <ConfirmDialog title="移入回收站" description={`“${selectedFolderRecord.name}”及其子文件夹和资料将保留 30 天。`} busy={busyAction === 'trash-folder'} error={error} onClose={() => { if (!busyAction) setDeleteFolderOpen(false) }} onConfirm={() => void performAction('trash-folder', deleteFolder)} />}
      {deleteId && <ConfirmDialog title="移入回收站" description="资料将保留 30 天，可在回收站恢复。" busy={busyAction === 'trash-document'} error={error} onClose={() => { if (!busyAction) setDeleteId(null) }} onConfirm={() => void performAction('trash-document', () => trashDocuments([deleteId]))} />}
      {bulkDeleteOpen && <ConfirmDialog title="移入回收站" description={`将 ${selectedDocs.length} 项资料移入回收站并保留 30 天。`} busy={busyAction === 'trash-selected'} error={error} onClose={() => { if (!busyAction) setBulkDeleteOpen(false) }} onConfirm={() => void performAction('trash-selected', () => trashDocuments(selectedDocs))} />}
      {purgeOpen && <ConfirmDialog title="永久删除所选项目" description={`将永久删除 ${trashSelectionCount} 个所选资料或文件夹及其文件、版本和索引，无法恢复。`} busy={busyAction === 'purge-selected'} error={error} onClose={() => { if (!busyAction) setPurgeOpen(false) }} onConfirm={() => void performAction('purge-selected', purgeSelected)} />}
      {purgeFolderId && <ConfirmDialog title="永久删除文件夹" description="将永久删除该文件夹、子文件夹及其中全部资料，无法恢复。" busy={busyAction === 'purge-folder'} error={error} onClose={() => { if (!busyAction) setPurgeFolderId(null) }} onConfirm={() => void performAction('purge-folder', purgeFolder)} />}
      {purgeDocumentId && <ConfirmDialog title="永久删除资料" description={`将永久删除“${documents.find((document) => document.id === purgeDocumentId)?.name || ''}”的文件、版本和索引，无法恢复。`} busy={busyAction === 'purge-document'} error={error} onClose={() => { if (!busyAction) setPurgeDocumentId(null) }} onConfirm={() => void performAction('purge-document', purgeDocument)} />}
      {deleteTagId && <ConfirmDialog title="删除标签" description={`删除“${tags.find((tag) => tag.id === deleteTagId)?.name || ''}”标签？资料本身不会被删除。`} busy={busyAction === 'delete-tag'} error={error} onClose={() => { if (!busyAction) setDeleteTagId(null) }} onConfirm={() => void performAction('delete-tag', deleteTag)} />}
      {pendingUpload && <Modal title="发现同名资料" onClose={() => { if (!uploadSubmitting) setPendingUpload(null) }}><p className="dialog-description">当前文件夹已有同名资料，请选择处理方式。</p><div className="dialog-actions"><button disabled={uploadSubmitting} onClick={() => setPendingUpload(null)}>取消</button><button disabled={retrievalDisabled || uploadSubmitting} onClick={() => void upload(pendingUpload, 'copy')}>保留副本</button><button className="primary" disabled={retrievalDisabled || uploadSubmitting} onClick={() => void upload(pendingUpload, 'replace')}>{uploadSubmitting ? '正在提交…' : '更新现有资料'}</button></div></Modal>}
      {importPreview && <Modal className="import-preview-modal" title={`同步预览 · ${importPreview.root_name}`} onClose={() => { if (!applyingDirectoryImport) void cancelDirectoryImport() }}><div className="import-summary">{Object.entries(importPreview.summary).map(([type, count]) => <span className={type} key={type}><strong>{count}</strong>{IMPORT_CHANGE_LABELS[type] || type}</span>)}</div><div className="import-entry-head"><span>变更</span><span>资料路径</span><span>大小</span></div><div className="import-entry-list">{importPreview.entries.filter((entry) => entry.change_type !== 'unchanged').map((entry) => <div key={`${entry.change_type}-${entry.relative_path}`}><b className={entry.change_type}>{IMPORT_CHANGE_LABELS[entry.change_type] || entry.change_type}</b><span className="import-entry-path">{entry.previous_path && <small title={entry.previous_path}>{entry.previous_path} →</small>}<strong title={entry.relative_path}>{entry.relative_path}</strong></span><small className="import-entry-size">{formatFileSize(entry.size_bytes)}</small></div>)}</div><div className="dialog-actions"><button disabled={cancelingDirectoryImport || applyingDirectoryImport} onClick={() => void cancelDirectoryImport()}>{cancelingDirectoryImport ? '正在取消…' : '取消'}</button><button className="primary" disabled={retrievalDisabled || cancelingDirectoryImport || applyingDirectoryImport} onClick={() => void applyDirectoryImport()}>{applyingDirectoryImport ? '正在应用…' : '应用同步'}</button></div></Modal>}
      {versions && <Modal title={`版本历史 · ${versions.document.name}`} onClose={() => { if (!busyAction) setVersions(null) }}>{error && <ErrorNote>{error}</ErrorNote>}<div className="version-list">{versions.items.map((version) => <div key={version.id}><span><strong>版本 {version.version_number}{version.is_active ? ' · 当前' : ''}</strong><small>{new Date(version.created_at).toLocaleString()} · {version.chunk_count} 个子块</small></span><button disabled={Boolean(busyAction) || version.is_active || version.status !== 'succeeded'} onClick={() => void performAction(`restore-version:${version.id}`, () => restoreVersion(version))}>{busyAction === `restore-version:${version.id}` ? '正在恢复…' : '恢复此版本'}</button></div>)}</div></Modal>}
      {zoteroCollections && <Modal title="选择 Zotero Collection" onClose={() => { if (!syncingZotero && !cancelingZotero) setZoteroCollections(null) }}><div className="zotero-collection-list">{orderedZoteroCollections(zoteroCollections).map(({ collection, depth }) => <label key={collection.key} style={{ paddingLeft: 12 + depth * 18 }}><input type="checkbox" disabled={syncingZotero || cancelingZotero} checked={selectedCollections.includes(collection.key)} onChange={(event) => setSelectedCollections((values) => event.target.checked ? [...values, collection.key] : values.filter((key) => key !== collection.key))} /><span>{collection.name}</span><small>{collection.item_count}</small></label>)}</div><button className="primary wide" disabled={retrievalDisabled || cancelingZotero || (!syncingZotero && !selectedCollections.length)} onClick={() => syncingZotero ? void cancelZotero() : void syncZotero()}>{syncingZotero ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}{cancelingZotero ? '正在取消…' : syncingZotero ? '取消同步' : '同步选中项目'}</button></Modal>}
    </div>
  )
}
