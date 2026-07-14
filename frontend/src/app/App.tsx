import {
  Activity,
  ArrowRight,
  BookOpen,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Database,
  Eye,
  EyeOff,
  FileSearch,
  FileText,
  Folder,
  FlaskConical,
  Gauge,
  HardDrive,
  LogOut,
  LoaderCircle,
  Menu,
  MessageSquarePlus,
  MessageSquareText,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Plus,
  Search,
  Settings,
  Sparkles,
  Trash2,
  Upload,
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
import { Link, NavLink, Route, Routes, useLocation, useMatch, useNavigate, useParams } from 'react-router-dom'
import { LoginPage, ChangePasswordPage, type AuthUser } from '../features/auth/AuthScreens'
import { ChatPanel } from '../features/chat/ChatPanel'
import { folderPath } from '../features/chat/mentions'
import { DocumentsPanel } from '../features/documents/DocumentsPanel'
import { ErrorNote, Loading, Modal, PageHeader, StatusBadge } from './AppPrimitives'
import { api, getModelProfiles } from '../shared/api'
import type {
  DocumentFolder,
  DocumentTag,
  Conversation,
  EvaluationDataset,
  EvaluationCase,
  EvaluationRun,
  KnowledgeBase,
  ModelProfile,
  RetrievalTrace,
} from '../shared/types'

interface Health {
  status: string
  database: boolean
  ollama: boolean
  ollama_enabled: boolean
  chat_model: string
  embedding_model: string
}

interface AppState {
  knowledgeBases: KnowledgeBase[]
  refreshKnowledgeBases: () => Promise<void>
  conversations: Conversation[]
  refreshConversations: () => Promise<void>
  upsertConversation: (conversation: Conversation) => void
  removeConversation: (conversationId: string) => void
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
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [health, setHealth] = useState<Health | null>(null)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem('layout.sidebarCollapsed') === 'true')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const mobileSidebarButton = useRef<HTMLButtonElement>(null)
  const location = useLocation()

  const refreshKnowledgeBases = useCallback(async () => {
    setKnowledgeBases(await api<KnowledgeBase[]>('/knowledge-bases'))
  }, [])
  const refreshConversations = useCallback(async () => {
    setConversations(await api<Conversation[]>('/conversations'))
  }, [])
  const upsertConversation = useCallback((conversation: Conversation) => {
    setConversations((current) => [conversation, ...current.filter((item) => item.id !== conversation.id)]
      .sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at)))
  }, [])
  const removeConversation = useCallback((conversationId: string) => {
    setConversations((current) => current.filter((item) => item.id !== conversationId))
  }, [])

  useEffect(() => { void api<AuthUser>('/auth/me').then(setUser).catch(() => setUser(null)) }, [])
  useEffect(() => {
    if (!user || user.must_change_password) return
    void Promise.all([refreshKnowledgeBases(), refreshConversations()])
    const refreshHealth = () => void api<Health>('/health').then(setHealth).catch(() => setHealth(null))
    refreshHealth()
    const timer = window.setInterval(refreshHealth, 15_000)
    return () => window.clearInterval(timer)
  }, [refreshConversations, refreshKnowledgeBases, user])
  useEffect(() => { localStorage.setItem('layout.sidebarCollapsed', String(sidebarCollapsed)) }, [sidebarCollapsed])
  useEffect(() => {
    const compact = window.matchMedia('(max-width: 1100px)')
    const collapse = (event: MediaQueryListEvent) => { if (event.matches) setSidebarCollapsed(true) }
    if (compact.matches) setSidebarCollapsed(true)
    compact.addEventListener('change', collapse)
    return () => compact.removeEventListener('change', collapse)
  }, [])
  useEffect(() => { setSidebarOpen(false) }, [location.pathname])
  useEffect(() => {
    if (!sidebarOpen) return
    const close = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setSidebarOpen(false)
      mobileSidebarButton.current?.focus()
    }
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    window.addEventListener('keydown', close)
    return () => { document.body.style.overflow = overflow; window.removeEventListener('keydown', close) }
  }, [sidebarOpen])

  if (user === undefined) return <Loading label="正在检查登录状态…" />
  if (!user) return <LoginPage onLogin={setUser} />
  if (user.must_change_password) return <ChangePasswordPage user={user} onChanged={setUser} />
  const logout = async () => { await api('/auth/logout', { method: 'POST' }); setUser(null); setKnowledgeBases([]); setConversations([]) }

  return (
    <AppContext.Provider value={{ knowledgeBases, refreshKnowledgeBases, conversations, refreshConversations, upsertConversation, removeConversation, health, user, logout }}>
      <div className={`app-shell ${sidebarCollapsed ? 'sidebar-collapsed' : ''} ${sidebarOpen ? 'mobile-sidebar-open' : ''}`}>
        <button ref={mobileSidebarButton} className="mobile-sidebar-button" aria-label="打开导航" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)}><Menu size={20} /></button>
        <button className="sidebar-backdrop" aria-label="关闭导航" onClick={() => { setSidebarOpen(false); mobileSidebarButton.current?.focus() }} />
        <Sidebar collapsed={sidebarCollapsed} onCollapsed={setSidebarCollapsed} />
        <main className="main-content">
          <Routes>
            <Route path="/" element={<HomePage />} />
            <Route path="/kb/:kbId" element={<KnowledgeBasePage view="documents" />} />
            <Route path="/kb/:kbId/documents" element={<KnowledgeBasePage view="documents" />} />
            <Route path="/kb/:kbId/chat" element={<KnowledgeBasePage view="chat" />} />
            <Route path="/kb/:kbId/chat/:conversationId" element={<KnowledgeBasePage view="chat" />} />
            <Route path="/retrieval" element={<RetrievalPage />} />
            <Route path="/evaluations" element={<EvaluationPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>
      </div>
    </AppContext.Provider>
  )
}

function storedExpandedKnowledgeBases() {
  try {
    const value = JSON.parse(localStorage.getItem('layout.expandedKnowledgeBases') || '[]')
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
  } catch { return [] }
}

function Sidebar({ collapsed, onCollapsed }: { collapsed: boolean; onCollapsed: (value: boolean) => void }) {
  const { knowledgeBases, conversations, upsertConversation, removeConversation, health, user, logout } = useApp()
  const [expandedKnowledgeBases, setExpandedKnowledgeBases] = useState<string[]>(storedExpandedKnowledgeBases)
  const [showAll, setShowAll] = useState<string[]>([])
  const [searching, setSearching] = useState(false)
  const [query, setQuery] = useState('')
  const [renameItem, setRenameItem] = useState<Conversation | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [deleteItem, setDeleteItem] = useState<Conversation | null>(null)
  const [error, setError] = useState('')
  const searchInput = useRef<HTMLInputElement>(null)
  const navigate = useNavigate()
  const location = useLocation()
  const workspaceMatch = useMatch('/kb/:kbId/:tab?')
  const chatMatch = useMatch('/kb/:kbId/chat/:conversationId?')
  const activeDocumentsKbId = workspaceMatch?.params.tab === 'chat' ? undefined : workspaceMatch?.params.kbId
  const activeKbId = chatMatch?.params.kbId || activeDocumentsKbId
  const activeConversationId = chatMatch?.params.conversationId
  const navigation = [
    { to: '/', label: '概览', icon: Gauge },
    { to: '/retrieval', label: '检索调试', icon: FileSearch },
    { to: '/evaluations', label: '评测实验', icon: FlaskConical },
    { to: '/settings', label: '模型设置', icon: Settings },
  ]
  useEffect(() => {
    if (!activeKbId) return
    setExpandedKnowledgeBases((current) => current.includes(activeKbId) ? current : [...current, activeKbId])
  }, [activeKbId])
  useEffect(() => { localStorage.setItem('layout.expandedKnowledgeBases', JSON.stringify(expandedKnowledgeBases)) }, [expandedKnowledgeBases])
  useEffect(() => { if (searching) searchInput.current?.focus() }, [searching])
  useEffect(() => { setSearching(false); setQuery('') }, [location.pathname])

  const normalizedQuery = query.trim().toLocaleLowerCase()
  const visibleKnowledgeBases = knowledgeBases.filter((kb) => {
    if (!normalizedQuery) return true
    return kb.name.toLocaleLowerCase().includes(normalizedQuery)
      || conversations.some((item) => item.knowledge_base_id === kb.id && item.title.toLocaleLowerCase().includes(normalizedQuery))
  })
  const toggleKnowledgeBase = (kbId: string) => {
    setExpandedKnowledgeBases((current) => current.includes(kbId) ? current.filter((id) => id !== kbId) : [...current, kbId])
  }
  const renameConversation = async () => {
    if (!renameItem || !renameTitle.trim()) return
    try {
      const updated = await api<Conversation>(`/conversations/${renameItem.id}`, { method: 'PATCH', body: JSON.stringify({ title: renameTitle.trim() }) })
      upsertConversation(updated)
      setRenameItem(null)
    } catch (value) { setError((value as Error).message) }
  }
  const deleteConversation = async () => {
    if (!deleteItem) return
    try {
      await api(`/conversations/${deleteItem.id}`, { method: 'DELETE' })
      removeConversation(deleteItem.id)
      if (deleteItem.id === activeConversationId) navigate(`/kb/${deleteItem.knowledge_base_id}/chat`, { replace: true })
      setDeleteItem(null)
    } catch (value) { setDeleteItem(null); setError((value as Error).message) }
  }
  return (
    <aside className="sidebar" aria-label="全局导航">
      <div className="sidebar-header">
        <Link className="brand" to="/" title="Local RAG">
          <span className="brand-mark"><Sparkles size={18} /></span>
          <span><strong>Local RAG</strong><small>Private knowledge</small></span>
        </Link>
        <button className="sidebar-icon-button sidebar-collapse" aria-label={collapsed ? '展开侧栏' : '折叠侧栏'} onClick={() => onCollapsed(!collapsed)}>{collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button>
      </div>
      <button className="sidebar-search-button" aria-label="搜索知识库和对话" onClick={() => { if (collapsed) onCollapsed(false); setSearching(true) }}><Search size={18} /><span>搜索</span></button>
      {searching && <div className="sidebar-search"><Search size={15} /><input ref={searchInput} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索知识库或对话" /><button aria-label="关闭搜索" onClick={() => { setSearching(false); setQuery('') }}><X size={14} /></button></div>}
      <nav className="primary-nav">
        {navigation.map(({ to, label, icon: Icon }) => (
          <NavLink key={to} to={to} end={to === '/'}>
            <Icon size={18} /><span>{label}</span>
          </NavLink>
        ))}
      </nav>
      <div className="sidebar-section project-section">
        <div className="sidebar-label"><span>知识库</span><span>{knowledgeBases.length}</span></div>
        <div className="project-list">
          {visibleKnowledgeBases.map((kb) => {
            const kbConversations = conversations.filter((item) => item.knowledge_base_id === kb.id)
            const kbMatches = kb.name.toLocaleLowerCase().includes(normalizedQuery)
            const filteredConversations = normalizedQuery && !kbMatches
              ? kbConversations.filter((item) => item.title.toLocaleLowerCase().includes(normalizedQuery))
              : kbConversations
            const expanded = expandedKnowledgeBases.includes(kb.id) || Boolean(normalizedQuery)
            const expandedAll = showAll.includes(kb.id) || Boolean(normalizedQuery)
            const visibleConversations = expandedAll ? filteredConversations : filteredConversations.slice(0, 5)
            return <div className={`project-item ${activeDocumentsKbId === kb.id ? 'active' : ''}`} key={kb.id}>
              <div className="project-row">
                <button className="project-toggle" aria-label={`${expanded ? '收起' : '展开'} ${kb.name}`} aria-expanded={expanded} onClick={() => toggleKnowledgeBase(kb.id)}><ChevronRight size={14} /></button>
                <Link className="project-link" to={`/kb/${kb.id}/documents`} title={kb.name}><Folder size={16} /><span>{kb.name}</span></Link>
              </div>
              {expanded && <div className="conversation-tree">
                <NavLink className="start-chat-link" end to={`/kb/${kb.id}/chat`}><MessageSquarePlus size={14} /><span>开始问答</span></NavLink>
                {visibleConversations.map((item) => <div className={`conversation-row ${activeConversationId === item.id ? 'active' : ''}`} key={item.id}>
                  <NavLink to={`/kb/${kb.id}/chat/${item.id}`} title={item.title}><MessageSquareText size={13} /><span>{item.title}</span></NavLink>
                  <div className="conversation-actions"><button title="重命名" aria-label={`重命名 ${item.title}`} onClick={() => { setRenameItem(item); setRenameTitle(item.title) }}><Pencil size={11} /></button><button title="删除" aria-label={`删除 ${item.title}`} onClick={() => setDeleteItem(item)}><Trash2 size={11} /></button></div>
                </div>)}
                {!filteredConversations.length && <span className="conversation-empty">暂无对话</span>}
                {!normalizedQuery && filteredConversations.length > 5 && <button className="show-conversations" onClick={() => setShowAll((current) => current.includes(kb.id) ? current.filter((id) => id !== kb.id) : [...current, kb.id])}>{expandedAll ? '收起' : `展开显示（${filteredConversations.length}）`}</button>}
              </div>}
            </div>
          })}
          {!knowledgeBases.length && <p className="empty-small">还没有知识库</p>}
          {!!knowledgeBases.length && !visibleKnowledgeBases.length && <p className="empty-small">没有匹配结果</p>}
        </div>
      </div>
      <div className="system-status">
        <span className={`status-light ${health?.status === 'ok' ? 'online' : ''}`} />
        <div><strong>{health?.status === 'ok' ? '后端已连接' : '后端未连接'}</strong><small>{health?.status === 'ok' ? '服务运行正常' : '无法访问后端服务'}</small></div>
      </div>
      <div className="sidebar-account"><span className="account-avatar">{user.username.slice(0, 1).toUpperCase()}</span><span className="account-name" title={user.username}>{user.username}</span><button title={`退出 ${user.username}`} aria-label={`退出 ${user.username}`} onClick={() => void logout()}><LogOut size={15} /></button></div>
      {error && <div className="sidebar-error"><span>{error}</span><button aria-label="关闭错误提示" onClick={() => setError('')}><X size={13} /></button></div>}
      {renameItem && <TextInputDialog title="重命名会话" value={renameTitle} onChange={setRenameTitle} onClose={() => setRenameItem(null)} onConfirm={() => void renameConversation()} />}
      {deleteItem && <ConfirmDialog title="删除会话" description={`确定删除“${deleteItem.title}”及其聊天记录？`} onClose={() => setDeleteItem(null)} onConfirm={() => void deleteConversation()} />}
    </aside>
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
          <StatusRow label="Ollama" value={health?.ollama ? '已连接' : health?.ollama_enabled ? '连接失败' : '未启用'} ok={!!health && (health.ollama || !health.ollama_enabled)} />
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
      <Link className="kb-card-link" to={`/kb/${kb.id}/documents`}>
        <div className="kb-card-top"><span className="kb-avatar">{kb.name.slice(0, 1)}</span></div>
        <h3>{kb.name}</h3><p>{kb.description || '尚未添加说明'}</p>
      </Link>
      <div className="kb-card-foot"><Link className="kb-start-chat" to={`/kb/${kb.id}/chat`}><MessageSquareText size={14} />开始问答</Link><time>{new Date(kb.updated_at).toLocaleDateString()}</time></div>
      <button className="icon-button danger kb-delete" title="删除知识库" onClick={() => setConfirming(true)}><Trash2 size={16} /></button>
      {confirming && <ConfirmDialog title="删除知识库" description={`确定删除“${kb.name}”及其中的全部资料和索引？此操作无法撤销。`} onClose={() => setConfirming(false)} onConfirm={() => void remove()} />}
    </article>
  )
}

function KnowledgeBasePage({ view }: { view: 'documents' | 'chat' }) {
  const { kbId = '', conversationId } = useParams()
  const { knowledgeBases, conversations, refreshConversations, upsertConversation } = useApp()
  const kb = knowledgeBases.find((item) => item.id === kbId)
  if (!kb) return <Loading label="正在读取知识库" />
  const chatConversations = conversations.filter((item) => item.knowledge_base_id === kb.id)
  const activeConversation = chatConversations.find((item) => item.id === conversationId)
  const isChat = view === 'chat'
  return (
    <div className="workspace-page">
      <div className="workspace-topbar">
        <div><span className="kb-avatar small">{kb.name.slice(0, 1)}</span><div><strong>{isChat ? activeConversation?.title || '开始问答' : kb.name}</strong><small>{isChat ? kb.name : kb.description || '本地知识库'}</small></div></div>
        {isChat && <div className="workspace-actions"><Link className="button-link" to={`/kb/${kbId}/documents`}><FileText size={15} />资料管理</Link><Link className="button-link primary" to={`/kb/${kbId}/chat`}><Plus size={15} />开始新问答</Link></div>}
      </div>
      {isChat
        ? <ChatPanel kb={kb} conversationId={conversationId} conversations={chatConversations} refreshConversations={refreshConversations} upsertConversation={upsertConversation} />
        : <DocumentsPanel kb={kb} />}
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
  useEffect(() => { void getModelProfiles().then((items) => { const chat = items.filter((item) => item.kind === 'chat' && item.is_enabled); setProfiles(chat); const preferred = chat.find((item) => item.is_default)?.id || chat[0]?.id || ''; setAnswerProfileId(preferred); setJudgeProfileId(preferred); setPlannerProfileId(preferred) }) }, [])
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
  const [profiles, setProfiles] = useState<ModelProfile[]>([])
  const emptyForm = { name: '', kind: 'chat', provider: 'ollama', base_url: 'http://localhost:11434/v1', model: '', dimensions: '', context_window: '12000', max_output_tokens: '4096', api_key: '' }
  const [form, setForm] = useState(emptyForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [deleteProfile, setDeleteProfile] = useState<ModelProfile | null>(null)
  const [showApiKey, setShowApiKey] = useState(false)
  const editRequest = useRef(0)
  const providerUrls: Record<string, string> = { ollama: 'http://localhost:11434/v1', openai: 'https://api.openai.com/v1', deepseek: 'https://api.deepseek.com', siliconflow: 'https://api.siliconflow.cn/v1', opencode_go: 'https://opencode.ai/zen/go/v1', openai_compatible: '' }
  const refresh = useCallback(async (force = false) => setProfiles(await getModelProfiles(force)), [])
  useEffect(() => { void refresh() }, [refresh])
  const save = async (e: FormEvent) => {
    e.preventDefault(); setMessage('')
    const payload = { ...form, dimensions: form.kind === 'embedding' ? Number(form.dimensions) : null, context_window: form.kind === 'chat' ? Number(form.context_window) : null, max_output_tokens: form.kind === 'chat' ? Number(form.max_output_tokens) : null, api_key: form.api_key || null }
    try {
      await api(editingId ? `/model-profiles/${editingId}` : '/model-profiles', { method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(payload) })
      setEditingId(null); setForm(emptyForm); setShowApiKey(false); await refresh(true)
    } catch (value) { setMessage((value as Error).message) }
  }
  const edit = async (profile: ModelProfile) => {
    const request = ++editRequest.current
    setEditingId(profile.id)
    setForm({ name: profile.name, kind: profile.kind, provider: profile.provider, base_url: profile.base_url, model: profile.model, dimensions: profile.dimensions?.toString() || '', context_window: profile.context_window?.toString() || (profile.provider === 'ollama' ? '12000' : '200000'), max_output_tokens: profile.max_output_tokens?.toString() || (profile.provider === 'ollama' ? '4096' : '16000'), api_key: '' })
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
  const makeDefault = async (id: string) => { await api(`/model-profiles/${id}/default`, { method: 'POST' }); await refresh(true) }
  const toggle = async (profile: ModelProfile) => { await api(`/model-profiles/${profile.id}`, { method: 'PATCH', body: JSON.stringify({ is_enabled: !profile.is_enabled }) }); await refresh(true) }
  const remove = async (profile: ModelProfile) => { try { await api(`/model-profiles/${profile.id}`, { method: 'DELETE' }); setDeleteProfile(null); await refresh(true) } catch (value) { setMessage((value as Error).message) } }
  const modelList = form.provider === 'opencode_go' ? 'opencode-go-models' : undefined
  const lockedBaseUrl = ['deepseek', 'opencode_go'].includes(form.provider)
  return (
    <div className="page">
      <PageHeader eyebrow="MODEL PROFILES" title="模型设置" description="统一管理本地 Ollama 与 OpenAI 兼容供应商；API Key 会保存在本机密钥存储中。" />
      <div className="settings-grid">
        <section className="settings-column">
          <div className="panel-heading column-heading"><div><span className="eyebrow">PROFILES</span><h2>已配置模型</h2><p>查看连接信息，设置默认模型并执行测试。</p></div></div>
          <div className="profile-list">
            {profiles.map((profile) => (
              <article key={profile.id} className={`profile-card ${editingId === profile.id ? 'editing' : ''} ${profile.is_enabled ? '' : 'disabled'}`}>
                <span className="profile-icon">{profile.kind === 'chat' ? <Bot size={20} /> : <Database size={20} />}</span>
                <div className="profile-details"><strong>{profile.name}{profile.is_default && <em>默认</em>}{!profile.is_enabled && <em>已禁用</em>}</strong><p>{profile.model}</p><small>{profile.provider} · {profile.base_url}{profile.dimensions ? ` · ${profile.dimensions} 维` : ''}{profile.context_window ? ` · ${profile.context_window.toLocaleString()} ctx` : ''}{profile.has_api_key ? ' · 已保存密钥' : ''}</small></div>
                <div className="profile-actions"><button onClick={() => void edit(profile)}><Pencil size={12} />编辑</button><button onClick={() => void test(profile.id)}>测试</button><button onClick={() => void toggle(profile)}>{profile.is_enabled ? '禁用' : '启用'}</button>{profile.is_enabled && !profile.is_default && <button onClick={() => void makeDefault(profile.id)}>设为默认</button>}{!profile.is_default && <button className="danger" onClick={() => setDeleteProfile(profile)}><Trash2 size={13} /></button>}</div>
              </article>
            ))}
          </div>
          {message && <div className="toast-note">{message}<button onClick={() => setMessage('')}><X size={14} /></button></div>}
        </section>
        <aside className="settings-column">
          <div className="panel-heading column-heading"><div><span className="eyebrow">CONFIGURATION</span><h2>{editingId ? '编辑模型配置' : '添加模型'}</h2><p>{editingId ? '修改当前配置与密钥。' : '连接本地或 OpenAI 兼容服务。'}</p></div></div>
          <form className="settings-form form-stack" onSubmit={save}>
            <label>供应商<select value={form.provider} onChange={(e) => { const provider = e.target.value; setForm({ ...form, provider, base_url: providerUrls[provider], model: provider === 'opencode_go' ? 'deepseek-v4-flash' : form.model, context_window: provider === 'ollama' ? '12000' : '200000', max_output_tokens: provider === 'ollama' ? '4096' : '16000' }) }}><option value="ollama">Ollama（本地）</option><option value="openai">OpenAI</option><option value="deepseek">DeepSeek</option><option value="siliconflow">SiliconFlow</option><option value="opencode_go">OpenCode Go</option><option value="openai_compatible">其他 OpenAI 兼容服务</option></select></label>
            <label>显示名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required /></label>
            <label>用途<select disabled={!!editingId} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}><option value="chat">对话生成</option><option value="embedding">Embedding</option></select></label>
            <label>Base URL<input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} disabled={lockedBaseUrl} required /></label>
            <label>模型名称<input list={modelList} value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder={form.provider === 'opencode_go' || form.provider === 'deepseek' ? 'deepseek-v4-flash' : 'qwen3.5:4b-rag'} required /><datalist id="opencode-go-models">{openCodeGoModels.map((model) => <option value={model} key={model} />)}</datalist></label>
            {form.kind === 'embedding' && <label>向量维度<input type="number" value={form.dimensions} onChange={(e) => setForm({ ...form, dimensions: e.target.value })} required /></label>}
            {form.kind === 'chat' && <label>上下文窗口<input type="number" min="4096" max="2000000" value={form.context_window} onChange={(e) => setForm({ ...form, context_window: e.target.value })} required /><small>Ollama 默认 12000；DeepSeek、OpenCode 与远程 API 默认 200000，可按模型实际能力修改。</small></label>}
            {form.kind === 'chat' && <label>最大输出 Token<input type="number" min="512" max="200000" value={form.max_output_tokens} onChange={(e) => setForm({ ...form, max_output_tokens: e.target.value })} required /><small>作为回答与思考预算的模型能力上限，实际运行可提前结束。</small></label>}
            <label>API Key<div className="secret-input"><input type={showApiKey ? 'text' : 'password'} value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} placeholder={form.provider === 'ollama' ? '本地 Ollama 可留空' : '输入供应商 API Key'} /><button type="button" aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'} onClick={() => setShowApiKey((value) => !value)}>{showApiKey ? <EyeOff size={16} /> : <Eye size={16} />}</button></div></label>
            <div className="button-row">{editingId && <button type="button" onClick={cancelEdit}>取消</button>}<button className="primary wide">{editingId ? '保存修改' : '保存配置'}</button></div>
          </form>
        </aside>
      </div>
      {deleteProfile && <ConfirmDialog title="删除模型配置" description={`确定删除“${deleteProfile.name}”？`} onClose={() => setDeleteProfile(null)} onConfirm={() => void remove(deleteProfile)} />}
    </div>
  )
}


export default App
