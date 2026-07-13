import {
  Activity,
  ArrowRight,
  BookOpen,
  Bot,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Database,
  FileSearch,
  FileText,
  Folder,
  FolderPlus,
  FlaskConical,
  FolderUp,
  Gauge,
  HardDrive,
  Eye,
  EyeOff,
  EllipsisVertical,
  Link as LinkIcon,
  LogOut,
  LoaderCircle,
  MessageSquareText,
  Pencil,
  Plus,
  Search,
  Send,
  Settings,
  Sparkles,
  Trash2,
  Upload,
  RefreshCw,
  X,
} from 'lucide-react'
import {
  createContext,
  FormEvent,
  ReactNode,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react'
import { ConfirmDialog, TextInputDialog } from '../shared/Dialog'
import { MarkdownContent } from '../shared/MarkdownContent'
import { Link, NavLink, Route, Routes, useNavigate, useParams } from 'react-router-dom'
import { LoginPage, ChangePasswordPage, type AuthUser } from '../features/auth/AuthScreens'
import { AgentPage } from '../features/agent/AgentPage'
import { CommandMenu } from '../features/chat/CommandMenu'
import { matchingCommands, parseSlashCommand, slashCommands } from '../features/chat/commands'
import { folderPath, mentionedFolderIds, mentionSearchTerm, replaceActiveMention, stripFolderMentions } from '../features/chat/mentions'
import { api, ApiError, ChatStreamError, streamChat } from '../shared/api'
import type {
  Conversation,
  Document,
  DocumentFolder,
  DocumentList,
  DocumentTag,
  DocumentVersion,
  DirectoryImportPreview,
  EvaluationDataset,
  EvaluationCase,
  EvaluationRun,
  Job,
  KnowledgeBase,
  Message,
  ModelProfile,
  RetrievalTrace,
  ZoteroSyncResult,
  ZoteroCollection,
} from '../shared/types'

interface Health {
  status: string
  database: boolean
  ollama: boolean
  chat_model: string
  embedding_model: string
}

interface AppState {
  knowledgeBases: KnowledgeBase[]
  refreshKnowledgeBases: () => Promise<void>
  health: Health | null
  user: AuthUser
  logout: () => Promise<void>
}

const AppContext = createContext<AppState | null>(null)

function useApp() {
  const context = useContext(AppContext)
  if (!context) throw new Error('AppContext missing')
  return context
}

function App() {
  const [user, setUser] = useState<AuthUser | null | undefined>(undefined)
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBase[]>([])
  const [health, setHealth] = useState<Health | null>(null)

  const refreshKnowledgeBases = useCallback(async () => {
    setKnowledgeBases(await api<KnowledgeBase[]>('/knowledge-bases'))
  }, [])

  useEffect(() => { void api<AuthUser>('/auth/me').then(setUser).catch(() => setUser(null)) }, [])
  useEffect(() => {
    if (!user || user.must_change_password) return
    void Promise.all([
      refreshKnowledgeBases(),
      api<Health>('/health').then(setHealth).catch(() => setHealth(null)),
    ])
  }, [refreshKnowledgeBases, user])

  if (user === undefined) return <Loading label="正在检查登录状态…" />
  if (!user) return <LoginPage onLogin={setUser} />
  if (user.must_change_password) return <ChangePasswordPage user={user} onChanged={setUser} />
  const logout = async () => { await api('/auth/logout', { method: 'POST' }); setUser(null); setKnowledgeBases([]) }

  return (
    <AppContext.Provider value={{ knowledgeBases, refreshKnowledgeBases, health, user, logout }}>
      <div className="app-shell">
        <Sidebar />
        <main className="main-content">
          <Routes>
            <Route path="/" element={<HomePage />} />
            <Route path="/kb/:kbId/:tab?" element={<KnowledgeBasePage />} />
            <Route path="/retrieval" element={<RetrievalPage />} />
            <Route path="/evaluations" element={<EvaluationPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/agents/:taskId?" element={<AgentPage knowledgeBases={knowledgeBases} />} />
          </Routes>
        </main>
      </div>
    </AppContext.Provider>
  )
}

function Sidebar() {
  const { knowledgeBases, health, user, logout } = useApp()
  const navigation = [
    { to: '/', label: '概览', icon: Gauge },
    { to: '/retrieval', label: '检索调试', icon: FileSearch },
    { to: '/evaluations', label: '评测实验', icon: FlaskConical },
    { to: '/settings', label: '模型设置', icon: Settings },
    { to: '/agents', label: '研究 Agent', icon: Activity },
  ]
  return (
    <aside className="sidebar">
      <Link className="brand" to="/">
        <span className="brand-mark"><Sparkles size={19} /></span>
        <span><strong>Local RAG</strong><small>Private knowledge</small></span>
      </Link>
      <nav className="primary-nav">
        {navigation.map(({ to, label, icon: Icon }) => (
          <NavLink key={to} to={to} end={to === '/'}>
            <Icon size={18} /><span>{label}</span>
          </NavLink>
        ))}
      </nav>
      <div className="sidebar-section">
        <div className="sidebar-label"><span>知识库</span><span>{knowledgeBases.length}</span></div>
        <div className="kb-shortcuts">
          {knowledgeBases.slice(0, 6).map((kb) => (
            <NavLink key={kb.id} to={`/kb/${kb.id}/chat`}>
              <span className="kb-dot">{kb.name.slice(0, 1)}</span>
              <span className="truncate">{kb.name}</span>
            </NavLink>
          ))}
          {!knowledgeBases.length && <p className="empty-small">还没有知识库</p>}
        </div>
      </div>
      <div className="system-status">
        <span className={`status-light ${health?.ollama ? 'online' : ''}`} />
        <div><strong>{health?.ollama ? 'Ollama 已连接' : 'Ollama 未连接'}</strong><small>{health?.chat_model || '检查后端服务'}</small></div>
      </div>
      <button className="logout-button" title={`退出 ${user.username}`} onClick={() => void logout()}><LogOut size={15} /><span>退出登录</span></button>
    </aside>
  )
}

function PageHeader({ eyebrow, title, description, actions }: { eyebrow: string; title: string; description: string; actions?: ReactNode }) {
  return (
    <header className="page-header">
      <div><span className="eyebrow">{eyebrow}</span><h1>{title}</h1><p>{description}</p></div>
      {actions && <div className="header-actions">{actions}</div>}
    </header>
  )
}

function HomePage() {
  const { knowledgeBases, refreshKnowledgeBases, health } = useApp()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [error, setError] = useState('')
  const navigate = useNavigate()

  const create = async (event: FormEvent) => {
    event.preventDefault()
    try {
      const kb = await api<KnowledgeBase>('/knowledge-bases', {
        method: 'POST', body: JSON.stringify({ name, description }),
      })
      await refreshKnowledgeBases()
      navigate(`/kb/${kb.id}/documents`)
    } catch (value) { setError((value as Error).message) }
  }

  return (
    <div className="page">
      <PageHeader eyebrow="LOCAL KNOWLEDGE" title="你的本地知识工作台" description="导入资料，检查检索证据，再让模型有据可查地回答。" actions={<button className="primary" onClick={() => setShowCreate(true)}><Plus size={17} />新建知识库</button>} />
      <section className="hero-grid">
        <div className="hero-card">
          <div className="hero-copy"><span className="pill"><HardDrive size={14} />数据留在本机</span><h2>让散落的资料，<br />变成可靠的答案。</h2><p>文档解析、向量索引、对话记录和评测结果都保存在当前设备。</p></div>
          <div className="hero-orbit"><Database size={46} /><span className="orbit orbit-one" /><span className="orbit orbit-two" /></div>
        </div>
        <div className="health-card">
          <div className="card-heading"><span>运行状态</span><Activity size={18} /></div>
          <StatusRow label="元数据库" value={health?.database ? '正常' : '异常'} ok={!!health?.database} />
          <StatusRow label="Ollama" value={health?.ollama ? '已连接' : '未连接'} ok={!!health?.ollama} />
          <StatusRow label="对话模型" value={health?.chat_model || '—'} ok={!!health} />
          <StatusRow label="Embedding" value={health?.embedding_model || '—'} ok={!!health} />
        </div>
      </section>
      <section className="section-block">
        <div className="section-title"><div><span className="eyebrow">LIBRARIES</span><h2>知识库</h2></div><span className="muted">{knowledgeBases.length} 个</span></div>
        {knowledgeBases.length ? (
          <div className="kb-grid">
            {knowledgeBases.map((kb) => <KnowledgeCard key={kb.id} kb={kb} />)}
          </div>
        ) : (
          <button className="empty-state" onClick={() => setShowCreate(true)}><span className="empty-icon"><BookOpen /></span><strong>创建第一个知识库</strong><small>从 PDF、Office 文档、Markdown、代码或网页开始</small></button>
        )}
      </section>
      {showCreate && (
        <Modal title="新建知识库" onClose={() => setShowCreate(false)}>
          <form onSubmit={create} className="form-stack">
            <label>名称<input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：产品与技术资料" required /></label>
            <label>说明<textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="这个知识库包含什么？" /></label>
            {error && <ErrorNote>{error}</ErrorNote>}
            <button className="primary wide" type="submit">创建并开始导入<ArrowRight size={17} /></button>
          </form>
        </Modal>
      )}
    </div>
  )
}

function StatusRow({ label, value, ok }: { label: string; value: string; ok: boolean }) {
  return <div className="status-row"><span>{label}</span><strong className={ok ? 'ok' : 'warn'}>{ok ? <Check size={13} /> : <CircleAlert size={13} />}{value}</strong></div>
}

function KnowledgeCard({ kb }: { kb: KnowledgeBase }) {
  const { refreshKnowledgeBases } = useApp()
  const [confirming, setConfirming] = useState(false)
  const remove = async () => {
    await api(`/knowledge-bases/${kb.id}`, { method: 'DELETE' })
    setConfirming(false)
    await refreshKnowledgeBases()
  }
  return (
    <article className="kb-card">
      <Link className="kb-card-link" to={`/kb/${kb.id}/chat`}>
        <div className="kb-card-top"><span className="kb-avatar">{kb.name.slice(0, 1)}</span></div>
        <h3>{kb.name}</h3><p>{kb.description || '尚未添加说明'}</p>
        <div className="kb-card-foot"><span><MessageSquareText size={14} />开始问答</span><time>{new Date(kb.updated_at).toLocaleDateString()}</time></div>
      </Link>
      <button className="icon-button danger kb-delete" title="删除知识库" onClick={() => setConfirming(true)}><Trash2 size={16} /></button>
      {confirming && <ConfirmDialog title="删除知识库" description={`确定删除“${kb.name}”及其中的全部资料和索引？此操作无法撤销。`} onClose={() => setConfirming(false)} onConfirm={() => void remove()} />}
    </article>
  )
}

function KnowledgeBasePage() {
  const { kbId = '', tab = 'chat' } = useParams()
  const { knowledgeBases } = useApp()
  const kb = knowledgeBases.find((item) => item.id === kbId)
  if (!kb) return <Loading label="正在读取知识库" />
  return (
    <div className="workspace-page">
      <div className="workspace-topbar">
        <div><span className="kb-avatar small">{kb.name.slice(0, 1)}</span><div><strong>{kb.name}</strong><small>{kb.description || '本地知识库'}</small></div></div>
        <div className="tabs"><NavLink to={`/kb/${kbId}/chat`} className={tab === 'chat' ? 'active' : ''}><Bot size={16} />问答</NavLink><NavLink to={`/kb/${kbId}/documents`} className={tab === 'documents' ? 'active' : ''}><FileText size={16} />资料</NavLink></div>
      </div>
      {tab === 'documents' ? <DocumentsPanel kb={kb} /> : <ChatPanel kb={kb} />}
    </div>
  )
}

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

function DocumentsPanel({ kb }: { kb: KnowledgeBase }) {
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
  const bulkDelete = async () => {
    if (!selectedDocs.length) return
    try {
      await api('/documents/bulk-delete', { method: 'POST', body: JSON.stringify({ document_ids: selectedDocs }) })
      setSelectedDocs([]); setBulkDeleteOpen(false); await refresh()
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
      await api(`/folders/${selectedFolder}`, { method: 'DELETE' })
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
  const remove = async (id: string) => { try { await api(`/documents/${id}`, { method: 'DELETE' }); setDeleteId(null); await refresh() } catch (value) { setError((value as Error).message) } }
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
      {deleteId && <ConfirmDialog title="移入回收站" description="资料将保留 30 天，可在回收站恢复。" onClose={() => setDeleteId(null)} onConfirm={() => void remove(deleteId)} />}
      {bulkDeleteOpen && <ConfirmDialog title="移入回收站" description={`将 ${selectedDocs.length} 项资料移入回收站并保留 30 天。`} onClose={() => setBulkDeleteOpen(false)} onConfirm={() => void bulkDelete()} />}
      {purgeOpen && <ConfirmDialog title="永久删除资料" description={`将永久删除 ${selectedDocs.length} 项资料的文件、版本和索引，无法恢复。`} onClose={() => setPurgeOpen(false)} onConfirm={() => void purgeSelected()} />}
      {purgeFolderId && <ConfirmDialog title="永久删除文件夹" description="将永久删除该文件夹、子文件夹及其中全部资料，无法恢复。" onClose={() => setPurgeFolderId(null)} onConfirm={() => void purgeFolder()} />}
      {pendingUpload && <Modal title="发现同名资料" onClose={() => setPendingUpload(null)}><p className="dialog-description">当前文件夹已有同名资料，请选择处理方式。</p><div className="dialog-actions"><button onClick={() => setPendingUpload(null)}>取消</button><button onClick={() => void upload(pendingUpload, 'copy')}>保留副本</button><button className="primary" onClick={() => void upload(pendingUpload, 'replace')}>更新现有资料</button></div></Modal>}
      {importPreview && <Modal title={`同步预览 · ${importPreview.root_name}`} onClose={() => void cancelDirectoryImport()}><div className="import-summary">{Object.entries(importPreview.summary).map(([type, count]) => <span key={type}><strong>{count}</strong>{({ new: '新增', updated: '更新', renamed: '改名', deleted: '删除', unchanged: '未变化', unsupported: '不支持' } as Record<string, string>)[type] || type}</span>)}</div><div className="import-entry-list">{importPreview.entries.filter((entry) => entry.change_type !== 'unchanged').map((entry) => <div key={`${entry.change_type}-${entry.relative_path}`}><b>{entry.change_type}</b><span>{entry.previous_path ? `${entry.previous_path} → ` : ''}{entry.relative_path}</span></div>)}</div><div className="dialog-actions"><button onClick={() => void cancelDirectoryImport()}>取消</button><button className="primary" onClick={() => void applyDirectoryImport()}>应用同步</button></div></Modal>}
      {versions && <Modal title={`版本历史 · ${versions.document.name}`} onClose={() => setVersions(null)}><div className="version-list">{versions.items.map((version) => <div key={version.id}><span><strong>版本 {version.version_number}{version.is_active ? ' · 当前' : ''}</strong><small>{new Date(version.created_at).toLocaleString()} · {version.chunk_count} 个子块</small></span><button disabled={version.is_active || version.status !== 'succeeded'} onClick={() => void restoreVersion(version)}>恢复此版本</button></div>)}</div></Modal>}
      {zoteroCollections && <Modal title="选择 Zotero Collection" onClose={() => setZoteroCollections(null)}><div className="zotero-collection-list">{orderedZoteroCollections(zoteroCollections).map(({ collection, depth }) => <label key={collection.key} style={{ paddingLeft: 12 + depth * 18 }}><input type="checkbox" checked={selectedCollections.includes(collection.key)} onChange={(event) => setSelectedCollections((values) => event.target.checked ? [...values, collection.key] : values.filter((key) => key !== collection.key))} /><span>{collection.name}</span><small>{collection.item_count}</small></label>)}</div><button className="primary wide" disabled={!syncingZotero && !selectedCollections.length} onClick={() => syncingZotero ? void cancelZotero() : void syncZotero()}>{syncingZotero ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}{syncingZotero ? '取消同步' : '同步选中项目'}</button></Modal>}
    </div>
  )
}

function StatusBadge({ status }: { status: string }) {
  const map: Record<string, string> = { queued: '等待', running: '处理中', succeeded: '可用', deferred: '待同步', failed: '失败', canceled: '已取消', unindexed: '已移出索引' }
  return <span className={`status-badge ${status}`}>{status === 'running' && <LoaderCircle className="spin" size={12} />}{map[status] || status}</span>
}

function ChatPanel({ kb }: { kb: KnowledgeBase }) {
  const navigate = useNavigate()
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [profiles, setProfiles] = useState<ModelProfile[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [evaluationDatasets, setEvaluationDatasets] = useState<EvaluationDataset[]>([])
  const [evaluationMessageId, setEvaluationMessageId] = useState<string | null>(null)
  const [evaluationDatasetId, setEvaluationDatasetId] = useState('')
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [trace, setTrace] = useState<RetrievalTrace | null>(null)
  const [profileId, setProfileId] = useState('')
  const [thinking, setThinking] = useState(false)
  const [effort, setEffort] = useState<'low' | 'medium' | 'high' | 'xhigh'>('medium')
  const [renderMarkdown, setRenderMarkdown] = useState(true)
  const bottom = useRef<HTMLDivElement>(null)
  const chatScroll = useRef<HTMLDivElement>(null)
  const followLatest = useRef(true)
  const modelSelect = useRef<HTMLSelectElement>(null)
  const composerInput = useRef<HTMLTextAreaElement>(null)
  const [commandIndex, setCommandIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [renameItem, setRenameItem] = useState<Conversation | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [deleteItem, setDeleteItem] = useState<Conversation | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  const [commandFeedback, setCommandFeedback] = useState('')
  const commands = matchingCommands(input)
  const mentionTerm = mentionSearchTerm(input, folders)
  const mentionSuggestions = mentionTerm === null ? [] : folders.filter((folder) => folderPath(folder, folders).toLowerCase().includes(mentionTerm.toLowerCase())).slice(0, 8)

  useEffect(() => {
    if (followLatest.current) bottom.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])
  useEffect(() => { setCommandIndex(0) }, [input])
  useEffect(() => { setMentionIndex(0) }, [mentionSuggestions.length])
  useEffect(() => {
    let active = true
    setConversation(null); setMessages([]); setTrace(null)
    void Promise.all([
      api<Conversation[]>(`/conversations?knowledge_base_id=${kb.id}`),
      api<ModelProfile[]>('/model-profiles'),
      api<DocumentFolder[]>(`/knowledge-bases/${kb.id}/folders`),
      api<EvaluationDataset[]>(`/evaluations/datasets?knowledge_base_id=${kb.id}`),
    ]).then(async ([items, modelProfiles, folderItems, datasetItems]) => {
      if (!active) return
      const chatProfiles = modelProfiles.filter((item) => item.kind === 'chat')
      setConversations(items); setProfiles(chatProfiles); setFolders(folderItems)
      setEvaluationDatasets(datasetItems); setEvaluationDatasetId(datasetItems[0]?.id || '')
      setProfileId(chatProfiles.find((item) => item.is_default)?.id || chatProfiles[0]?.id || '')
      if (!items[0]) return
      const latest = items[0]
      const history = await api<Message[]>(`/conversations/${latest.id}/messages`)
      if (active) {
        setConversation(latest); setMessages(history)
        setProfileId(latest.chat_profile_id || chatProfiles.find((item) => item.is_default)?.id || '')
        setThinking(latest.thinking_enabled); setEffort(latest.thinking_effort)
      }
    })
    return () => { active = false }
  }, [kb.id])
  useEffect(() => {
    if (!conversation) return
    let active = true
    const poll = async () => {
      const current = await api<Message[]>(`/conversations/${conversation.id}/messages`)
      if (active) setMessages(current)
    }
    void poll()
    const timer = setInterval(() => void poll(), 1500)
    return () => { active = false; clearInterval(timer) }
  }, [conversation])

  const refreshConversations = async (conversationId?: string) => {
    const items = await api<Conversation[]>(`/conversations?knowledge_base_id=${kb.id}`)
    setConversations(items)
    const targetId = conversationId || conversation?.id
    if (targetId) setConversation(items.find((item) => item.id === targetId) || conversation)
  }
  const openConversation = async (item: Conversation) => {
    if (sending) return
    followLatest.current = true
    setConversation(item); setTrace(null)
    setProfileId(item.chat_profile_id || profiles.find((profile) => profile.is_default)?.id || '')
    setThinking(item.thinking_enabled); setEffort(item.thinking_effort)
    setMessages(await api<Message[]>(`/conversations/${item.id}/messages`))
  }
  const createConversation = async (title = '新对话') => {
    followLatest.current = true
    const created = await api<Conversation>('/conversations', {
      method: 'POST',
      body: JSON.stringify({ knowledge_base_id: kb.id, title, chat_profile_id: profileId || null, thinking_enabled: thinking, thinking_effort: effort }),
    })
    setConversation(created); setMessages([]); setTrace(null)
    setConversations((items) => [created, ...items])
    return created
  }
  const ensureConversation = async () => {
    if (conversation) return conversation
    return createConversation()
  }
  const patchConversation = async (changes: Partial<Pick<Conversation, 'title' | 'chat_profile_id' | 'thinking_enabled' | 'thinking_effort'>>) => {
    if (!conversation) return
    const updated = await api<Conversation>(`/conversations/${conversation.id}`, { method: 'PATCH', body: JSON.stringify(changes) })
    setConversation(updated)
    setConversations((items) => items.map((item) => item.id === updated.id ? updated : item))
  }
  const renameConversation = async () => {
    const item = renameItem
    const title = renameTitle.trim()
    if (!item) return
    if (!title) return
    const updated = await api<Conversation>(`/conversations/${item.id}`, { method: 'PATCH', body: JSON.stringify({ title }) })
    setConversations((items) => items.map((current) => current.id === updated.id ? updated : current))
    if (conversation?.id === updated.id) setConversation(updated)
    setRenameItem(null)
  }
  const clearConversation = async () => {
    if (!conversation) { setMessages([]); setTrace(null); setConfirmClear(false); return }
    await api(`/conversations/${conversation.id}/messages`, { method: 'DELETE' })
    setMessages([]); setTrace(null); setConfirmClear(false); await refreshConversations()
  }
  const resetRetrievalScope = async () => {
    if (!conversation) return
    const updated = await api<Conversation>(`/conversations/${conversation.id}/retrieval-scope/reset`, { method: 'POST' })
    setConversation(updated)
    setConversations((items) => items.map((item) => item.id === updated.id ? updated : item))
  }
  const removeConversation = async (item: Conversation) => {
    await api(`/conversations/${item.id}`, { method: 'DELETE' })
    setDeleteItem(null)
    const remaining = conversations.filter((current) => current.id !== item.id)
    setConversations(remaining)
    if (conversation?.id === item.id) {
      if (remaining[0]) await openConversation(remaining[0])
      else { setConversation(null); setMessages([]); setTrace(null) }
    }
  }
  const send = async (event: FormEvent) => {
    event.preventDefault(); const question = input.trim(); if (!question || sending || messages.some((message) => message.role === 'assistant' && ['queued', 'running'].includes(message.status || ''))) return
    const slash = parseSlashCommand(question)
    if (slash) {
      const { name: command, argument } = slash
      setInput('')
      setCommandFeedback('')
      try {
        if (command === '/clear') { setConfirmClear(true); return }
        if (command === '/new') { await createConversation(argument || '新对话'); return }
        if (command === '/rename') {
          if (!conversation || !argument) { setCommandFeedback('用法：`/rename <名称>`'); return }
          await patchConversation({ title: argument }); return
        }
        if (command === '/model') { modelSelect.current?.focus(); setCommandFeedback('已定位到模型选择器。'); return }
        if (command === '/thinking') {
          const levels = ['off', 'low', 'medium', 'high', 'xhigh']
          if (!levels.includes(argument)) { setCommandFeedback('用法：`/thinking <off|low|medium|high|xhigh>`'); return }
          const enabled = argument !== 'off'; setThinking(enabled)
          if (enabled) setEffort(argument as 'low' | 'medium' | 'high' | 'xhigh')
          await patchConversation({ thinking_enabled: enabled, ...(enabled ? { thinking_effort: argument as 'low' | 'medium' | 'high' | 'xhigh' } : {}) })
          setCommandFeedback(`Thinking 已设置为 ${argument}。`); return
        }
        if (command === '/help') { setCommandFeedback(slashCommands.map((item) => `- \`${item.usage}\` — ${item.description}`).join('\n')); return }
        if (command === '/agent') {
          const resetsAgentScope = /@全部资料|从\s*全部资料中|基于\s*全部资料|检索\s*全部资料|在\s*整个知识库中|不要限制文件夹/.test(argument)
          const explicitFolderIds = mentionedFolderIds(argument, folders)
          const folderIds = resetsAgentScope ? [] : explicitFolderIds.length ? explicitFolderIds : conversation?.active_retrieval_folder_ids || []
          const objective = stripFolderMentions(argument, folders)
          if (!objective) {
            navigate('/agents?create=1', { state: { knowledgeBaseId: kb.id, conversationId: conversation?.id || null, folderIds } })
            return
          }
          const created = await api<{ id: string }>('/agent/tasks', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kb.id, conversation_id: conversation?.id || null, objective, model_profile_id: profileId, thinking_effort: thinking ? effort : 'off', retrieval_folder_ids: folderIds }) })
          navigate(`/agents/${created.id}`); return
        }
        setCommandFeedback(`未知命令：\`${command}\`。输入 \`/help\` 查看可用命令。`)
      } catch (value) {
        setCommandFeedback(`命令执行失败：${(value as Error).message}`)
      }
      return
    }
    const resetsScope = /@全部资料|从\s*全部资料中|基于\s*全部资料|检索\s*全部资料|在\s*整个知识库中|不要限制文件夹/.test(question)
    const explicitMentionIds = mentionedFolderIds(question, folders)
    const scopeAction = resetsScope ? 'reset' : explicitMentionIds.length ? 'set' : 'inherit'
    const effectiveMentionIds = resetsScope ? [] : explicitMentionIds
    const cleanQuestion = stripFolderMentions(question, folders)
    if (!cleanQuestion) { setCommandFeedback('请输入去除文件夹范围后的实际问题。'); return }
    followLatest.current = true
    setInput(''); setCommandFeedback(''); setSending(true); setTrace(null)
    const selectedProfile = profiles.find((profile) => profile.id === profileId)
    setMessages((current) => [...current, { role: 'user', content: cleanQuestion, citations: [], retrieval_folder_ids: effectiveMentionIds, scope_source: scopeAction === 'set' ? 'mention' : scopeAction === 'reset' ? 'reset' : 'inherited', status: 'succeeded' }, { role: 'assistant', content: '', citations: [], model_label: selectedProfile ? `${selectedProfile.name} · ${selectedProfile.model}` : '', status: 'queued' }])
    try {
      const currentConversation = await ensureConversation()
      await streamChat(currentConversation.id, cleanQuestion, {
        retrieval: setTrace,
        token: (token, replace) => setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, content: replace ? token : message.content + token, status: 'succeeded' } : message)),
        citations: (citations) => setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, citations } : message)),
      }, { chat_profile_id: profileId, thinking_enabled: thinking, thinking_effort: effort, retrieval_folder_ids: effectiveMentionIds, scope_action: scopeAction })
      await refreshConversations(currentConversation.id)
    } catch (value) {
      const failure = value as ChatStreamError
      setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, id: failure.messageId, status: 'failed', error: failure.message, locally_retryable: failure.locallyRetryable } : message))
    } finally { setSending(false) }
  }

  const retryLocal = async (message: Message) => {
    if (!message.id) return
    await api(`/messages/${message.id}/retry-local`, { method: 'POST' })
    if (conversation) setMessages(await api<Message[]>(`/conversations/${conversation.id}/messages`))
  }
  const addMessageToEvaluation = async () => {
    if (!evaluationMessageId || !evaluationDatasetId) return
    await api(`/evaluations/datasets/${evaluationDatasetId}/cases/from-message/${evaluationMessageId}`, { method: 'POST' })
    setEvaluationMessageId(null)
  }
  const chooseFolderMention = (folder: DocumentFolder) => {
    const path = folderPath(folder, folders)
    const value = replaceActiveMention(input, path)
    setInput(value)
    requestAnimationFrame(() => {
      composerInput.current?.focus()
      composerInput.current?.setSelectionRange(value.length, value.length)
    })
  }

  return (
    <div className="chat-layout">
      <aside className="session-panel">
        <div className="session-heading"><div><span className="eyebrow">SESSIONS</span><h3>会话</h3></div><button title="新会话" onClick={() => void createConversation()}><Plus size={15} /></button></div>
        <div className="session-list">{conversations.map((item) => <div className={`session-item ${item.id === conversation?.id ? 'active' : ''}`} key={item.id}><button className="session-open" onClick={() => void openConversation(item)}><MessageSquareText size={14} /><span><strong>{item.title}</strong><small>{new Date(item.updated_at).toLocaleString()}</small></span></button><div className="session-actions"><button title="重命名" onClick={() => { setRenameItem(item); setRenameTitle(item.title) }}><Pencil size={12} /></button><button title="删除会话" onClick={() => setDeleteItem(item)}><Trash2 size={12} /></button></div></div>)}</div>
        {!conversations.length && <div className="session-empty">暂无会话</div>}
        <div className="session-help"><code>/new [名称]</code><span>新建会话</span><code>/clear</code><span>清空当前会话</span></div>
      </aside>
      <section className="chat-main">
        <div className="chat-view-toolbar"><span>{conversation?.active_retrieval_folder_ids.length ? `范围：${conversation.active_retrieval_folder_ids.map((id) => folders.find((item) => item.id === id)).filter(Boolean).map((item) => `@${folderPath(item!, folders)}`).join('、')}` : '范围：全部资料'}</span><div>{Boolean(conversation?.active_retrieval_folder_ids.length) && <button onClick={() => void resetRetrievalScope()}>清除范围</button>}<button onClick={() => setRenderMarkdown((value) => !value)}>{renderMarkdown ? 'Markdown' : '纯文本'}</button></div></div>
        {commandFeedback && <div className="command-feedback"><MarkdownContent enabled text={commandFeedback} /><button type="button" aria-label="关闭命令提示" onClick={() => setCommandFeedback('')}><X size={14} /></button></div>}
        <div
          className="chat-scroll"
          ref={chatScroll}
          onScroll={() => {
            const element = chatScroll.current
            if (element) followLatest.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80
          }}
        >
          {!messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>从知识库开始提问</h2><p>回答会严格依据检索到的资料，并附上可追溯引用。</p><div className="prompt-suggestions">{['总结这批资料的核心内容', '有哪些值得注意的关键结论？', '比较不同文档中的相关观点'].map((text) => <button key={text} onClick={() => setInput(text)}>{text}<ArrowRight size={14} /></button>)}</div></div>}
          {messages.map((message, index) => (
            <article key={index} className={`message ${message.role}`}>
              <div className="message-avatar">{message.role === 'user' ? '你' : <Bot size={17} />}</div>
              <div className="message-body"><div className="message-label">{message.role === 'user' ? '你' : 'Local RAG'}</div><MarkdownContent enabled={message.role === 'assistant' && renderMarkdown} text={message.content || (message.status === 'failed' ? `生成失败：${message.error || '未知错误'}` : ['queued', 'running'].includes(message.status || '') ? '正在后台检索与组织答案…' : sending ? '正在提交后台任务…' : '')} />{message.role === 'user' && message.retrieval_folder_ids?.length ? <small className="message-scope">{message.scope_source === 'inherited' ? '沿用 ' : ''}{message.retrieval_folder_ids.map((id) => folders.find((item) => item.id === id)).filter(Boolean).map((item) => `@${folderPath(item!, folders)}`).join('、')}</small> : null}{message.role === 'user' && message.id && evaluationDatasets.length > 0 && <button className="message-evaluation" onClick={() => setEvaluationMessageId(message.id!)}><FlaskConical size={13} />加入评测</button>}{message.citations.length > 0 && <div className="citation-chips">{message.citations.map((citation) => <a key={`${citation.chunk_id}-${citation.index}`} href={`/api/documents/${citation.document_id}/source${citation.page ? `#page=${citation.page}` : ''}`} target="_blank" rel="noreferrer"><span>{citation.index}</span>{citation.document_name}{citation.page ? ` · 第 ${citation.page} 页` : ''}</a>)}</div>}{message.role === 'assistant' && message.locally_retryable && <button className="retry-local" onClick={() => void retryLocal(message)}>使用本地模型重试</button>}{message.role === 'assistant' && message.model_label && <small className="message-model">{message.model_label}</small>}</div>
            </article>
          ))}
          <div ref={bottom} />
        </div>
        <form className="chat-composer" onSubmit={send}><CommandMenu commands={commands} activeIndex={commandIndex} onSelect={(command) => setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : ''))} />{mentionSuggestions.length > 0 && <div className="suggestion-menu mention-menu" role="listbox">{mentionSuggestions.map((folder, index) => <button type="button" role="option" aria-selected={index === mentionIndex} className={index === mentionIndex ? 'active' : ''} key={folder.id} onMouseDown={(event) => { event.preventDefault(); chooseFolderMention(folder) }}><span className="mention-path"><Folder size={13} />@{folderPath(folder, folders)}</span><span className="mention-count">{folder.total_document_count}</span></button>)}</div>}<textarea ref={composerInput} rows={2} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => { if (mentionSuggestions.length) { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); setMentionIndex((current) => (current + (e.key === 'ArrowDown' ? 1 : mentionSuggestions.length - 1)) % mentionSuggestions.length); return } if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) { e.preventDefault(); chooseFolderMention(mentionSuggestions[mentionIndex]); return } if (e.key === 'Escape') { e.preventDefault(); setInput(input.replace(/@([^@\n]*)$/, '')); return } } if (commands.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); setCommandIndex((current) => (current + (e.key === 'ArrowDown' ? 1 : commands.length - 1)) % commands.length); return } if (commands.length && e.key === 'Tab') { e.preventDefault(); const command = commands[commandIndex]; setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : '')); return } if (e.key === 'Escape') { setInput(input.startsWith('/') ? '' : input); return } if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (commands.length && !commands.some((command) => command.name === input.trim().toLowerCase())) { const command = commands[commandIndex]; setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : '')); return } e.currentTarget.form?.requestSubmit() } }} placeholder="提问，输入 @ 限定文件夹，或输入 / 查看命令…" /><div className="composer-toolbar"><div className="model-controls"><select ref={modelSelect} aria-label="对话模型" value={profileId} onChange={(e) => { setProfileId(e.target.value); void patchConversation({ chat_profile_id: e.target.value }) }}>{profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name} · {profile.model}</option>)}</select><span className={`thinking-select ${thinking ? 'active' : ''}`}><Brain size={13} /><select aria-label="Thinking 强度" value={thinking ? effort : 'off'} onChange={(e) => { const value = e.target.value as 'off' | 'low' | 'medium' | 'high' | 'xhigh'; const enabled = value !== 'off'; setThinking(enabled); if (enabled) setEffort(value); void patchConversation({ thinking_enabled: enabled, ...(enabled ? { thinking_effort: value } : {}) }) }}><option value="off">Thinking 关</option><option value="low">Thinking 低</option><option value="medium">Thinking 中</option><option value="high">Thinking 高</option><option value="xhigh">Thinking 极高</option></select></span><span><Database size={13} />动态证据预算</span></div><button className="send-button" disabled={sending || !input.trim() || messages.some((message) => message.role === 'assistant' && ['queued', 'running'].includes(message.status || ''))}><Send size={17} /></button></div></form>
      </section>
      <aside className="evidence-panel">
        <div className="evidence-heading"><div><span className="eyebrow">EVIDENCE</span><h3>证据与检索</h3></div><div className="evidence-actions">{trace && <span>{trace.elapsed_ms} ms</span>}<button onClick={() => setConfirmClear(true)}>清空</button></div></div>
        {trace ? <><div className="query-rewrite"><small>{trace.route === 'multi' ? `多查询 · ${trace.intent}` : `单查询 · ${trace.intent}`}</small><p>{trace.standalone_question}</p>{trace.subqueries.length > 1 && <ul>{trace.subqueries.map((query) => <li key={query}>{query}</li>)}</ul>}</div>{trace.selected_evidence.map((hit, index) => <article className="evidence-hit" key={hit.chunk_id}><span>{index + 1}</span><div><strong>{hit.document_name}</strong><p>{hit.support_text}</p><small>{hit.token_count} tokens · 重排 {hit.rerank_score?.toFixed(3)}</small><a target="_blank" rel="noreferrer" href={`/api/documents/${hit.document_id}/source${hit.page ? `#page=${hit.page}` : ''}`}>打开原始资料<ArrowRight size={12} /></a></div></article>)}</> : <div className="panel-placeholder"><Search size={26} /><p>发送问题后，这里会展示实际提供给模型的证据。</p></div>}
      </aside>
      {renameItem && <TextInputDialog title="重命名会话" value={renameTitle} onChange={setRenameTitle} onClose={() => setRenameItem(null)} onConfirm={() => void renameConversation()} />}
      {deleteItem && <ConfirmDialog title="删除会话" description={`确定删除“${deleteItem.title}”及其聊天记录？`} onClose={() => setDeleteItem(null)} onConfirm={() => void removeConversation(deleteItem)} />}
      {confirmClear && <ConfirmDialog title="清空当前会话" description="确定清空当前会话的全部消息和已继承的检索范围？" onClose={() => setConfirmClear(false)} onConfirm={() => void clearConversation()} />}
      {evaluationMessageId && <Modal title="加入评测集" onClose={() => setEvaluationMessageId(null)}><label>评测集<select value={evaluationDatasetId} onChange={(event) => setEvaluationDatasetId(event.target.value)}>{evaluationDatasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}</select></label><p>将保存该轮实际检索文件夹范围，并以草稿状态等待审核。</p><button className="primary wide" onClick={() => void addMessageToEvaluation()}>加入评测</button></Modal>}
    </div>
  )
}

function TraceSection({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  return <details className="trace-section" open><summary><span><strong>{title}</strong><small>{count} 项</small></span><ChevronDown size={16} /></summary><div className="trace-list">{children}</div></details>
}

function RetrievalPage() {
  const { knowledgeBases } = useApp()
  const [kbId, setKbId] = useState('')
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [folderIds, setFolderIds] = useState<string[]>([])
  const [tags, setTags] = useState<DocumentTag[]>([])
  const [tagIds, setTagIds] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [trace, setTrace] = useState<RetrievalTrace | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { if (!kbId && knowledgeBases[0]) setKbId(knowledgeBases[0].id) }, [kbId, knowledgeBases])
  useEffect(() => {
    setFolderIds([])
    setTagIds([])
    if (!kbId) { setFolders([]); setTags([]); return }
    void Promise.all([api<DocumentFolder[]>(`/knowledge-bases/${kbId}/folders`), api<DocumentTag[]>(`/knowledge-bases/${kbId}/tags`)]).then(([folderData, tagData]) => { setFolders(folderData); setTags(tagData) })
  }, [kbId])
  const run = async (event: FormEvent) => { event.preventDefault(); setBusy(true); setError(''); try { setTrace(await api('/retrieval/debug', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kbId, query, retrieval_folder_ids: folderIds, retrieval_tag_ids: tagIds }) })) } catch (value) { setError((value as Error).message) } finally { setBusy(false) } }
  return <div className="page"><PageHeader eyebrow="RETRIEVAL LAB" title="检索调试" description="验证问题如何被改写、哪些候选被召回，以及最终哪些证据真正进入模型。" /><form className="search-console" onSubmit={run}><label className="retrieval-control"><span>知识库</span><select value={kbId} onChange={(e) => setKbId(e.target.value)} required><option value="">选择知识库</option>{knowledgeBases.map((kb) => <option key={kb.id} value={kb.id}>{kb.name}</option>)}</select></label><label className="retrieval-control retrieval-query"><span>检索问题</span><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="例如：动态网络下 TPSN 的局限是什么？" required /></label><button className="primary retrieval-run" disabled={busy}>{busy ? <LoaderCircle className="spin" size={17} /> : <Search size={17} />}运行检索</button><fieldset className="retrieval-scope retrieval-folder-list"><legend>文件夹范围 · {folderIds.length ? `已选择 ${folderIds.length} 个` : '全部资料'}</legend><button type="button" className={!folderIds.length ? 'active' : ''} onClick={() => setFolderIds([])}><Database size={14} /><span>全部资料</span></button>{folders.map((folder) => { const selected = folderIds.includes(folder.id); return <button type="button" aria-pressed={selected} className={selected ? 'active' : ''} key={folder.id} onClick={() => setFolderIds((items) => selected ? items.filter((id) => id !== folder.id) : [...items, folder.id])}>{selected ? <Check size={14} /> : <Folder size={14} />}<span>@{folderPath(folder, folders)}</span><small>{folder.total_document_count}</small></button> })}</fieldset>{tags.length > 0 && <fieldset className="retrieval-scope retrieval-folder-list"><legend>标签范围 · {tagIds.length ? `已选择 ${tagIds.length} 个` : '不限标签'}</legend>{tags.map((tag) => { const selected = tagIds.includes(tag.id); return <button type="button" aria-pressed={selected} className={selected ? 'active' : ''} key={tag.id} onClick={() => setTagIds((items) => selected ? items.filter((id) => id !== tag.id) : [...items, tag.id])}>{selected ? <Check size={14} /> : <Plus size={14} />}<span>#{tag.name}</span><small>{tag.document_count}</small></button> })}</fieldset>}<p className="retrieval-guide">文件夹和标签同时选择时取交集。候选内容用于检查召回与排序；实际入模证据才会提供给回答模型。</p></form>{error && <ErrorNote>{error}</ErrorNote>}{trace ? <section className="trace-results"><div className="trace-summary"><div><small>原始问题</small><p>{trace.original_query}</p></div><ArrowRight size={18} /><div><small>{trace.route} · {trace.intent}</small><p>{trace.standalone_question}</p></div><span>{trace.elapsed_ms} ms</span></div><TraceSection title="候选内容" count={trace.candidates.length}>{trace.candidates.map((hit, index) => <article className="trace-item" key={hit.chunk_id}><header><span className="trace-index">{index + 1}</span><div><strong>{hit.document_name}</strong><small>{hit.heading_path || hit.locator || '未标注位置'}</small></div><b>{hit.rerank_score?.toFixed(3) ?? '—'}</b></header><p>{hit.text}</p><footer><span>向量 {hit.vector_rank ? `#${hit.vector_rank}` : '—'}</span><span>全文 {hit.fts_rank ? `#${hit.fts_rank}` : '—'}</span><span>RRF {hit.rrf_score.toFixed(4)}</span></footer></article>)}</TraceSection><TraceSection title="实际入模证据" count={trace.selected_evidence.length}>{trace.selected_evidence.map((item, index) => <article className="trace-item selected" key={item.chunk_id}><header><span className="trace-index">{index + 1}</span><div><strong>{item.document_name}</strong><small>{item.heading_path || item.locator || '未标注位置'}</small></div><b>{item.token_count} tokens</b></header><p>{item.support_text}</p><footer><span>重排 {item.rerank_score?.toFixed(3) ?? '—'}</span><span>文档证据</span></footer></article>)}</TraceSection></section> : <div className="blank-canvas"><FileSearch size={34} /><h3>尚未运行检索</h3><p>运行后可分别展开候选内容和实际入模证据，定位召回、排序或证据预算问题。</p></div>}</div>
}

function EvaluationPage() {
  const { knowledgeBases } = useApp()
  const [kbId, setKbId] = useState('')
  const [datasets, setDatasets] = useState<EvaluationDataset[]>([])
  const [datasetId, setDatasetId] = useState('')
  const [cases, setCases] = useState<EvaluationCase[]>([])
  const [runs, setRuns] = useState<EvaluationRun[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [folderIds, setFolderIds] = useState<string[]>([])
  const [profiles, setProfiles] = useState<ModelProfile[]>([])
  const [answerProfileId, setAnswerProfileId] = useState('')
  const [judgeProfileId, setJudgeProfileId] = useState('')
  const [plannerProfileId, setPlannerProfileId] = useState('')
  const [budgetPolicy, setBudgetPolicy] = useState<'adaptive' | 'economy' | 'local_12k'>('adaptive')
  const [datasetName, setDatasetName] = useState('')
  const [question, setQuestion] = useState('')
  const [reference, setReference] = useState('')
  const [relevantDocs, setRelevantDocs] = useState('')
  const [expectedEvidence, setExpectedEvidence] = useState('')
  const [tags, setTags] = useState('')
  const [notes, setNotes] = useState('')
  const [answerable, setAnswerable] = useState(true)
  const [caseStatus, setCaseStatus] = useState<'draft' | 'approved'>('draft')
  const importInput = useRef<HTMLInputElement>(null)
  useEffect(() => { if (!kbId && knowledgeBases[0]) setKbId(knowledgeBases[0].id) }, [kbId, knowledgeBases])
  useEffect(() => { void api<ModelProfile[]>('/model-profiles').then((items) => { const chat = items.filter((item) => item.kind === 'chat'); setProfiles(chat); const preferred = chat.find((item) => item.is_default)?.id || chat[0]?.id || ''; setAnswerProfileId(preferred); setJudgeProfileId(preferred); setPlannerProfileId(preferred) }) }, [])
  useEffect(() => { setFolderIds([]); if (!kbId) { setFolders([]); return }; void api<DocumentFolder[]>(`/knowledge-bases/${kbId}/folders`).then(setFolders) }, [kbId])
  const refresh = useCallback(async () => {
    const [data, runData, caseData] = await Promise.all([
      api<EvaluationDataset[]>(`/evaluations/datasets${kbId ? `?knowledge_base_id=${kbId}` : ''}`),
      api<EvaluationRun[]>(`/evaluations/runs${datasetId ? `?dataset_id=${datasetId}` : ''}`),
      datasetId ? api<EvaluationCase[]>(`/evaluations/datasets/${datasetId}/cases`) : Promise.resolve([]),
    ])
    setDatasets(data); setRuns(runData); setCases(caseData)
    if (!datasetId && data[0]) setDatasetId(data[0].id)
  }, [datasetId, kbId])
  useEffect(() => { void refresh(); const timer = setInterval(() => void refresh(), 3000); return () => clearInterval(timer) }, [refresh])
  const createDataset = async (e: FormEvent) => { e.preventDefault(); const created = await api<EvaluationDataset>('/evaluations/datasets', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kbId, name: datasetName }) }); setDatasetName(''); setDatasetId(created.id); await refresh() }
  const addCase = async (e: FormEvent) => {
    e.preventDefault()
    await api(`/evaluations/datasets/${datasetId}/cases`, { method: 'POST', body: JSON.stringify({ question, reference_answer: reference, answerable, expected_document_ids: relevantDocs.split(',').map((item) => item.trim()).filter(Boolean), expected_evidence_texts: expectedEvidence.split('\n').map((item) => item.trim()).filter(Boolean), retrieval_folder_ids: folderIds, tags: tags.split(',').map((item) => item.trim()).filter(Boolean), notes, status: caseStatus }) })
    setQuestion(''); setReference(''); setRelevantDocs(''); setExpectedEvidence(''); setTags(''); setNotes(''); setFolderIds([]); setCaseStatus('draft'); await refresh()
  }
  const approveCase = async (item: EvaluationCase) => { await api(`/evaluations/cases/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: 'approved' }) }); await refresh() }
  const importCases = async (file: File) => { const body = new FormData(); body.append('file', file); await api(`/evaluations/datasets/${datasetId}/cases/import`, { method: 'POST', body }); if (importInput.current) importInput.current.value = ''; await refresh() }
  const startRun = async () => { await api(`/evaluations/datasets/${datasetId}/runs`, { method: 'POST', body: JSON.stringify({ answer_profile_id: answerProfileId, judge_profile_id: judgeProfileId, planner_profile_id: plannerProfileId, context_budget_policy: budgetPolicy }) }); await refresh() }
  return <div className="page"><PageHeader eyebrow="EVALUATION" title="评测实验" description="端到端比较检索、回答、引用、拒答和 token 成本。" actions={<button className="primary" disabled={!datasetId || !answerProfileId || !judgeProfileId || !plannerProfileId || !cases.some((item) => item.status === 'approved')} onClick={() => void startRun()}><FlaskConical size={17} />运行评测</button>} /><div className="evaluation-grid"><section className="eval-builder"><h3>评测集</h3><label>知识库<select value={kbId} onChange={(e) => { setKbId(e.target.value); setDatasetId('') }}><option value="">选择知识库</option>{knowledgeBases.map((kb) => <option value={kb.id} key={kb.id}>{kb.name}</option>)}</select></label><form className="inline-form" onSubmit={createDataset}><input value={datasetName} onChange={(e) => setDatasetName(e.target.value)} placeholder="新评测集名称" required /><button><Plus size={16} />创建</button></form><label>当前评测集<select value={datasetId} onChange={(e) => setDatasetId(e.target.value)}><option value="">请选择</option>{datasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}</select></label><div className="eval-transfer"><button type="button" disabled={!datasetId} onClick={() => importInput.current?.click()}><Upload size={14} />导入 JSON/CSV</button><input ref={importInput} hidden type="file" accept=".json,.csv" onChange={(event) => { const file = event.target.files?.[0]; if (file) void importCases(file) }} />{datasetId && <><a href={`/api/evaluations/datasets/${datasetId}/cases/export?format=json`}>导出 JSON</a><a href={`/api/evaluations/datasets/${datasetId}/cases/export?format=csv`}>导出 CSV</a></>}</div><label>被测模型<select value={answerProfileId} onChange={(e) => setAnswerProfileId(e.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>裁判模型<select value={judgeProfileId} onChange={(e) => setJudgeProfileId(e.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>规划模型<select value={plannerProfileId} onChange={(e) => setPlannerProfileId(e.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>上下文预算<select value={budgetPolicy} onChange={(e) => setBudgetPolicy(e.target.value as 'adaptive' | 'economy' | 'local_12k')}><option value="adaptive">自适应 8K/16K/32K</option><option value="economy">经济模式 4K/8K/16K</option><option value="local_12k">本地 12K</option></select></label><hr /><h3>添加评测问题</h3><form className="form-stack" onSubmit={addCase}><label>问题<textarea value={question} onChange={(e) => setQuestion(e.target.value)} required /></label><label>参考答案<textarea value={reference} onChange={(e) => setReference(e.target.value)} /></label><label>预期文档 ID<input value={relevantDocs} onChange={(e) => setRelevantDocs(e.target.value)} placeholder="多个 ID 用逗号分隔" /></label><label>预期证据（每行一条）<textarea value={expectedEvidence} onChange={(e) => setExpectedEvidence(e.target.value)} /></label><label>标签<input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="fact, manual, code" /></label><label>备注<textarea value={notes} onChange={(e) => setNotes(e.target.value)} /></label><fieldset className="retrieval-scope"><legend>用例检索范围 · {folderIds.length ? `${folderIds.length} 个文件夹` : '全部资料'}</legend>{folders.map((folder) => <label key={folder.id}><input type="checkbox" checked={folderIds.includes(folder.id)} onChange={() => setFolderIds((items) => items.includes(folder.id) ? items.filter((id) => id !== folder.id) : [...items, folder.id])} />@{folderPath(folder, folders)}</label>)}</fieldset><label className="checkbox-line"><input type="checkbox" checked={answerable} onChange={(e) => setAnswerable(e.target.checked)} />资料中可回答</label><label>状态<select value={caseStatus} onChange={(e) => setCaseStatus(e.target.value as 'draft' | 'approved')}><option value="draft">草稿（推荐先审核）</option><option value="approved">已审核</option></select></label><button disabled={!datasetId}>添加用例</button></form></section><section className="eval-results"><div className="panel-heading"><div><span className="eyebrow">CASES</span><h2>用例与运行</h2></div><span>{cases.filter((item) => item.status === 'approved').length}/{cases.length} 已审核</span></div><div className="eval-case-list">{cases.map((item) => <article className="run-card" key={item.id}><div className="run-card-head"><strong>{item.question}</strong><StatusBadge status={item.status} /></div><small>{item.answerable ? '可回答' : '应拒答'} · {item.retrieval_folder_ids.length ? `${item.retrieval_folder_ids.length} 个文件夹` : '全部资料'}</small>{item.status === 'draft' && <button onClick={() => void approveCase(item)}><Check size={14} />审核通过</button>}</article>)}</div><div className="panel-heading"><div><span className="eyebrow">RUNS</span><h2>评测结果</h2></div></div>{runs.map((run) => { const metrics = JSON.parse(run.metrics_json || '{}'); return <article className="run-card" key={run.id}><div className="run-card-head"><div><StatusBadge status={run.status} /><time>{new Date(run.created_at).toLocaleString()}</time></div><code>{run.id.slice(0, 8)}</code></div>{run.status === 'succeeded' && <div className="metric-grid">{Object.entries(metrics).map(([name, value]) => <div key={name}><small>{name.replace('_', '@')}</small><strong>{typeof value === 'number' ? value.toFixed(3) : String(value)}</strong></div>)}</div>}{run.error && <ErrorNote>{run.error}</ErrorNote>}</article>})}{!runs.length && <div className="blank-canvas compact"><FlaskConical size={30} /><h3>暂无评测运行</h3><p>审核用例后开始第一次评测。</p></div>}</section></div></div>
}

const openCodeGoModels = [
  'glm-5.2',
  'glm-5.1',
  'kimi-k2.7-code',
  'kimi-k2.6',
  'deepseek-v4-pro',
  'deepseek-v4-flash',
  'mimo-v2.5',
  'mimo-v2.5-pro',
]

function SettingsPage() {
  const { knowledgeBases, refreshKnowledgeBases } = useApp()
  const [profiles, setProfiles] = useState<ModelProfile[]>([])
  const [localModels, setLocalModels] = useState<string[]>([])
  const emptyForm = { name: '', kind: 'chat', provider: 'ollama', base_url: 'http://localhost:11434/v1', model: '', dimensions: '', context_window: '12000', api_key: '' }
  const [form, setForm] = useState(emptyForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [deleteProfile, setDeleteProfile] = useState<ModelProfile | null>(null)
  const [showApiKey, setShowApiKey] = useState(false)
  const editRequest = useRef(0)
  const providerUrls: Record<string, string> = { ollama: 'http://localhost:11434/v1', openai: 'https://api.openai.com/v1', deepseek: 'https://api.deepseek.com', siliconflow: 'https://api.siliconflow.cn/v1', opencode_go: 'https://opencode.ai/zen/go/v1', openai_compatible: '' }
  const refresh = useCallback(async () => setProfiles(await api<ModelProfile[]>('/model-profiles')), [])
  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => { void api<string[]>('/local-models').then(setLocalModels) }, [])
  const save = async (e: FormEvent) => {
    e.preventDefault(); setMessage('')
    const payload = { ...form, dimensions: form.kind === 'embedding' ? Number(form.dimensions) : null, context_window: form.kind === 'chat' ? Number(form.context_window) : null, api_key: form.api_key || null }
    try {
      await api(editingId ? `/model-profiles/${editingId}` : '/model-profiles', { method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(payload) })
      setEditingId(null); setForm(emptyForm); setShowApiKey(false); await refresh()
    } catch (value) { setMessage((value as Error).message) }
  }
  const edit = async (profile: ModelProfile) => {
    const request = ++editRequest.current
    setEditingId(profile.id)
    setForm({ name: profile.name, kind: profile.kind, provider: profile.provider, base_url: profile.base_url, model: profile.model, dimensions: profile.dimensions?.toString() || '', context_window: profile.context_window?.toString() || (profile.provider === 'ollama' ? '12000' : '200000'), api_key: '' })
    setShowApiKey(false)
    setMessage('')
    try {
      const secret = await api<{ api_key: string }>(`/model-profiles/${profile.id}/api-key`)
      if (editRequest.current === request) setForm((current) => ({ ...current, api_key: secret.api_key }))
    } catch (value) {
      if (editRequest.current === request) setMessage(`API Key 加载失败：${(value as Error).message}`)
    }
  }
  const cancelEdit = () => { editRequest.current += 1; setEditingId(null); setForm(emptyForm); setShowApiKey(false) }
  const test = async (id: string) => { try { const result = await api<{ ok: boolean; tools_supported?: boolean }>(`/model-profiles/${id}/test`, { method: 'POST' }); setMessage(result.ok ? `连接测试成功${result.tools_supported === false ? '，但该模型不支持 Agent Tool Call' : ''}` : '连接失败') } catch (value) { setMessage((value as Error).message) } }
  const makeDefault = async (id: string) => { await api(`/model-profiles/${id}/default`, { method: 'POST' }); await refresh() }
  const remove = async (profile: ModelProfile) => { try { await api(`/model-profiles/${profile.id}`, { method: 'DELETE' }); setDeleteProfile(null); await refresh() } catch (value) { setMessage((value as Error).message) } }
  const modelList = form.provider === 'ollama' ? 'local-models' : form.provider === 'opencode_go' ? 'opencode-go-models' : undefined
  const lockedBaseUrl = ['deepseek', 'opencode_go'].includes(form.provider)
  return (
    <div className="page">
      <PageHeader eyebrow="MODEL PROFILES" title="模型设置" description="统一管理本地 Ollama 与 OpenAI 兼容供应商；API Key 会保存在本机密钥存储中。" />
      <div className="settings-grid">
        <section>
          <div className="panel-heading"><div><h2>已配置模型</h2><p>对话模型可在每个会话和 Agent 中独立选择。</p></div></div>
          <div className="profile-list">
            {profiles.map((profile) => (
              <article key={profile.id} className={`profile-card ${editingId === profile.id ? 'editing' : ''}`}>
                <span className="profile-icon">{profile.kind === 'chat' ? <Bot size={20} /> : <Database size={20} />}</span>
                <div><strong>{profile.name}{profile.is_default && <em>默认</em>}</strong><p>{profile.model}</p><small>{profile.provider} · {profile.base_url}{profile.dimensions ? ` · ${profile.dimensions} 维` : ''}{profile.context_window ? ` · ${profile.context_window.toLocaleString()} ctx` : ''}{profile.has_api_key ? ' · 已保存密钥' : ''}</small></div>
                <div className="profile-actions"><button onClick={() => void edit(profile)}><Pencil size={12} />编辑</button><button onClick={() => void test(profile.id)}>测试</button>{!profile.is_default && <button onClick={() => void makeDefault(profile.id)}>设为默认</button>}{!profile.is_default && <button className="danger" onClick={() => setDeleteProfile(profile)}><Trash2 size={13} /></button>}</div>
              </article>
            ))}
          </div>
          {message && <div className="toast-note">{message}<button onClick={() => setMessage('')}><X size={14} /></button></div>}
        </section>
        <aside className="settings-form">
          <h3>{editingId ? '编辑模型配置' : '添加供应商 / 模型'}</h3>
          <form className="form-stack" onSubmit={save}>
            <label>供应商<select value={form.provider} onChange={(e) => { const provider = e.target.value; setForm({ ...form, provider, base_url: providerUrls[provider], model: provider === 'opencode_go' ? 'deepseek-v4-flash' : form.model, context_window: provider === 'ollama' ? '12000' : '200000' }) }}><option value="ollama">Ollama（本地）</option><option value="openai">OpenAI</option><option value="deepseek">DeepSeek</option><option value="siliconflow">SiliconFlow</option><option value="opencode_go">OpenCode Go</option><option value="openai_compatible">其他 OpenAI 兼容服务</option></select></label>
            <label>显示名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required /></label>
            <label>用途<select disabled={!!editingId} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}><option value="chat">对话生成</option><option value="embedding">Embedding</option></select></label>
            <label>Base URL<input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} disabled={lockedBaseUrl} required /></label>
            <label>模型名称<input list={modelList} value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder={form.provider === 'opencode_go' || form.provider === 'deepseek' ? 'deepseek-v4-flash' : 'qwen3.5:4b-rag'} required /><datalist id="local-models">{localModels.map((model) => <option value={model} key={model} />)}</datalist><datalist id="opencode-go-models">{openCodeGoModels.map((model) => <option value={model} key={model} />)}</datalist></label>
            {form.kind === 'embedding' && <label>向量维度<input type="number" value={form.dimensions} onChange={(e) => setForm({ ...form, dimensions: e.target.value })} required /></label>}
            {form.kind === 'chat' && <label>上下文窗口<input type="number" min="4096" max="2000000" value={form.context_window} onChange={(e) => setForm({ ...form, context_window: e.target.value })} required /><small>Ollama 默认 12000；DeepSeek、OpenCode 与远程 API 默认 200000，可按模型实际能力修改。</small></label>}
            <label>API Key<div className="secret-input"><input type={showApiKey ? 'text' : 'password'} value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} placeholder={form.provider === 'ollama' ? '本地 Ollama 可留空' : '输入供应商 API Key'} /><button type="button" aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'} onClick={() => setShowApiKey((value) => !value)}>{showApiKey ? <EyeOff size={16} /> : <Eye size={16} />}</button></div></label>
            <div className="button-row">{editingId && <button type="button" onClick={cancelEdit}>取消</button>}<button className="primary wide">{editingId ? '保存修改' : '保存配置'}</button></div>
          </form>
        </aside>
      </div>
      <section className="section-block"><div className="section-title"><div><span className="eyebrow">RAG ROUTING</span><h2>知识库规划与兜底模型</h2></div></div><div className="profile-list">{knowledgeBases.map((kb) => <article className="run-card kb-routing" key={kb.id}><strong>{kb.name}</strong><label>查询规划模型<select value={kb.planner_profile_id || ''} onChange={async (event) => { await api(`/knowledge-bases/${kb.id}`, { method: 'PATCH', body: JSON.stringify({ planner_profile_id: event.target.value || null }) }); await refreshKnowledgeBases() }}><option value="">默认对话模型</option>{profiles.filter((item) => item.kind === 'chat').map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>12K 本地兜底<select value={kb.local_fallback_profile_id || ''} onChange={async (event) => { await api(`/knowledge-bases/${kb.id}`, { method: 'PATCH', body: JSON.stringify({ local_fallback_profile_id: event.target.value || null }) }); await refreshKnowledgeBases() }}><option value="">未配置</option>{profiles.filter((item) => item.kind === 'chat' && (item.context_window || 0) <= 16000).map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label></article>)}</div></section>
      {deleteProfile && <ConfirmDialog title="删除模型配置" description={`确定删除“${deleteProfile.name}”？`} onClose={() => setDeleteProfile(null)} onConfirm={() => void remove(deleteProfile)} />}
    </div>
  )
}

function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) { return <div className="modal-backdrop" onMouseDown={onClose}><div className="modal" onMouseDown={(e) => e.stopPropagation()}><div className="modal-head"><h2>{title}</h2><button className="icon-button" onClick={onClose}><X size={19} /></button></div>{children}</div></div> }
function ErrorNote({ children }: { children: ReactNode }) { return <div className="error-note"><CircleAlert size={16} />{children}</div> }
function Loading({ label }: { label: string }) { return <div className="full-loading"><LoaderCircle className="spin" /><span>{label}</span></div> }

export default App
