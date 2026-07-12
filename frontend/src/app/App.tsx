import {
  Activity,
  ArrowRight,
  BookOpen,
  Bot,
  Brain,
  Check,
  CircleAlert,
  Database,
  FileSearch,
  FileText,
  FlaskConical,
  FolderUp,
  Gauge,
  HardDrive,
  Eye,
  EyeOff,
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
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { ConfirmDialog, TextInputDialog } from '../shared/Dialog'
import { MarkdownContent } from '../shared/MarkdownContent'
import { Link, NavLink, Route, Routes, useNavigate, useParams } from 'react-router-dom'
import { LoginPage, ChangePasswordPage, type AuthUser } from '../features/auth/AuthScreens'
import { AgentPage } from '../features/agent/AgentPage'
import { CommandMenu } from '../features/chat/CommandMenu'
import { matchingCommands, slashCommands } from '../features/chat/commands'
import { api, streamChat } from '../shared/api'
import type {
  Conversation,
  Document,
  EvaluationDataset,
  EvaluationRun,
  Job,
  KnowledgeBase,
  Message,
  ModelProfile,
  RetrievalTrace,
  ZoteroSyncResult,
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

  const refreshKnowledgeBases = async () => {
    setKnowledgeBases(await api<KnowledgeBase[]>('/knowledge-bases'))
  }

  useEffect(() => { void api<AuthUser>('/auth/me').then(setUser).catch(() => setUser(null)) }, [])
  useEffect(() => {
    if (!user || user.must_change_password) return
    void Promise.all([
      refreshKnowledgeBases(),
      api<Health>('/health').then(setHealth).catch(() => setHealth(null)),
    ])
  }, [user?.must_change_password])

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

function DocumentsPanel({ kb }: { kb: KnowledgeBase }) {
  const [documents, setDocuments] = useState<Document[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [url, setUrl] = useState('')
  const [uploading, setUploading] = useState(false)
  const [importingWeb, setImportingWeb] = useState(false)
  const [syncingZotero, setSyncingZotero] = useState(false)
  const [deleteId, setDeleteId] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [zoteroMessage, setZoteroMessage] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)

  const refresh = async () => {
    const [docs, currentJobs] = await Promise.all([
      api<Document[]>(`/knowledge-bases/${kb.id}/documents`),
      api<Job[]>(`/jobs?knowledge_base_id=${kb.id}`),
    ])
    setDocuments(docs); setJobs(currentJobs)
  }
  useEffect(() => { void refresh(); const timer = setInterval(() => void refresh(), 2500); return () => clearInterval(timer) }, [kb.id])

  const upload = async (files: FileList | null) => {
    if (!files?.length) return
    setUploading(true); setError('')
    const form = new FormData(); Array.from(files).forEach((file) => form.append('files', file, file.webkitRelativePath || file.name))
    try { await api(`/knowledge-bases/${kb.id}/documents`, { method: 'POST', body: form }); await refresh() }
    catch (value) { setError((value as Error).message) }
    finally { setUploading(false) }
  }
  const importUrl = async (event: FormEvent) => {
    event.preventDefault(); setImportingWeb(true); setError('')
    try { await api(`/knowledge-bases/${kb.id}/sources/web`, { method: 'POST', body: JSON.stringify({ url }) }); setUrl(''); await refresh() }
    catch (value) { setError((value as Error).message) }
    finally { setImportingWeb(false) }
  }
  const syncZotero = async () => {
    setSyncingZotero(true); setError(''); setZoteroMessage('')
    try {
      const result = await api<ZoteroSyncResult>(`/knowledge-bases/${kb.id}/sources/zotero`, { method: 'POST' })
      setZoteroMessage(`扫描 ${result.total} 篇：新增 ${result.imported}，更新 ${result.updated}，未变化 ${result.unchanged}${result.skipped ? `，跳过 ${result.skipped}` : ''}`)
      await refresh()
    } catch (value) { setError((value as Error).message) }
    finally { setSyncingZotero(false) }
  }
  const remove = async (id: string) => {
    try { await api(`/documents/${id}`, { method: 'DELETE' }); setDeleteId(null); await refresh() }
    catch (value) { setError((value as Error).message) }
  }
  const activeJobs = jobs.filter((job) => job.job_type === 'ingest' && ['queued', 'running'].includes(job.status))
  const runningJob = activeJobs.find((job) => job.status === 'running') || activeJobs[0]
  const runningCount = activeJobs.filter((job) => job.status === 'running').length
  const queuedCount = activeJobs.filter((job) => job.status === 'queued').length
  const failedCount = documents.filter((doc) => doc.status === 'failed').length
  const finishedCount = documents.filter((doc) => ['succeeded', 'failed'].includes(doc.status)).length
  const overallProgress = documents.length
    ? Math.round(100 * (finishedCount + (runningJob?.progress || 0) / 100) / documents.length)
    : 0
  const retryFailed = async () => {
    setError('')
    try { await api(`/knowledge-bases/${kb.id}/jobs/retry-failed`, { method: 'POST' }); await refresh() }
    catch (value) { setError((value as Error).message) }
  }

  return (
    <div className="documents-layout">
      <section className="document-main">
        <div className="panel-heading"><div><span className="eyebrow">SOURCES</span><h2>资料与索引</h2><p>上传后会自动解析、切分并建立混合检索索引。</p></div><div className="button-row"><button disabled={uploading} onClick={() => folderInput.current?.click()}><FolderUp size={16} />导入目录</button><button className="primary" disabled={uploading} onClick={() => fileInput.current?.click()}>{uploading ? <LoaderCircle className="spin" size={16} /> : <Upload size={16} />}上传文件</button></div></div>
        <input hidden multiple ref={fileInput} type="file" onChange={(e) => void upload(e.target.files)} />
        <input hidden multiple ref={folderInput} type="file" {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} onChange={(e) => void upload(e.target.files)} />
        {error && <ErrorNote>{error}</ErrorNote>}
        {zoteroMessage && <div className="toast-note">{zoteroMessage}<button onClick={() => setZoteroMessage('')}><X size={14} /></button></div>}
        {runningJob && <div className="job-strip"><LoaderCircle className="spin" size={17} /><div><strong>资料导入 · 已完成 {finishedCount}/{documents.length}，{runningCount} 个进行中，{queuedCount} 个等待</strong><span><i style={{ width: `${overallProgress}%` }} /></span></div><b>{overallProgress}%</b></div>}
        {failedCount > 0 && <div className="retry-strip"><span>{failedCount} 篇处理失败</span><button onClick={() => void retryFailed()}><RefreshCw size={14} />重试失败项</button></div>}
        <div className="document-table">
          <div className="table-row table-head"><span>资料</span><span>状态</span><span>文本块</span><span>更新时间</span><span /></div>
          {documents.map((doc) => (
            <div className="table-row" key={doc.id}>
              <span className="document-name"><FileText size={18} /><span><strong>{doc.name}</strong><small>{doc.source_type === 'web' ? doc.source_uri : doc.mime_type || '文件'}</small></span></span>
              <span><StatusBadge status={doc.status} /></span><span>{doc.chunk_count || '—'}</span><span>{new Date(doc.updated_at).toLocaleString()}</span>
              <button className="icon-button danger" title="删除" onClick={() => setDeleteId(doc.id)}><Trash2 size={16} /></button>
              {doc.error && <small className="row-error" title={doc.error}>{doc.error}</small>}
            </div>
          ))}
          {!documents.length && <div className="table-empty"><FileText size={28} /><strong>还没有资料</strong><span>支持 PDF、Office、Markdown、图片和常见源码</span></div>}
        </div>
      </section>
      <aside className="source-aside">
        <div className="aside-card"><span className="aside-icon"><BookOpen size={18} /></span><h3>Zotero 文献库</h3><p>把本机 Zotero 中的全部文献及 PDF 附件同步到当前知识库；再次点击会更新变化的文献。</p><button className="primary wide" disabled={syncingZotero || importingWeb} onClick={() => void syncZotero()}>{syncingZotero ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}一键导入 / 更新</button></div>
        <div className="aside-card"><span className="aside-icon"><LinkIcon size={18} /></span><h3>导入网页</h3><p>抓取一个公开页面并保存为本地资料，不递归爬取站点。</p><form onSubmit={importUrl}><input type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" required /><button className="primary wide" disabled={importingWeb || syncingZotero}>{importingWeb && <LoaderCircle className="spin" size={16} />}导入网页</button></form></div>
        <div className="aside-card tip"><span className="aside-icon"><Sparkles size={18} /></span><h3>结构化解析</h3><p>Office、PDF 和图片由 Docling 提取标题、页码、表格与 OCR 内容；代码按符号切分。</p></div>
      </aside>
      {deleteId && <ConfirmDialog title="删除资料" description="将删除该文档及它的全部索引，此操作无法撤销。" onClose={() => setDeleteId(null)} onConfirm={() => void remove(deleteId)} />}
    </div>
  )
}

function StatusBadge({ status }: { status: string }) {
  const map: Record<string, string> = { queued: '等待', running: '处理中', succeeded: '可用', failed: '失败', canceled: '已取消' }
  return <span className={`status-badge ${status}`}>{status === 'running' && <LoaderCircle className="spin" size={12} />}{map[status] || status}</span>
}

function ChatPanel({ kb }: { kb: KnowledgeBase }) {
  const navigate = useNavigate()
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [profiles, setProfiles] = useState<ModelProfile[]>([])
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
  const modelSelect = useRef<HTMLSelectElement>(null)
  const [commandIndex, setCommandIndex] = useState(0)
  const [renameItem, setRenameItem] = useState<Conversation | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [deleteItem, setDeleteItem] = useState<Conversation | null>(null)
  const commands = matchingCommands(input)

  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages])
  useEffect(() => { setCommandIndex(0) }, [input])
  useEffect(() => {
    let active = true
    setConversation(null); setMessages([]); setTrace(null)
    void Promise.all([
      api<Conversation[]>(`/conversations?knowledge_base_id=${kb.id}`),
      api<ModelProfile[]>('/model-profiles'),
    ]).then(async ([items, modelProfiles]) => {
      if (!active) return
      const chatProfiles = modelProfiles.filter((item) => item.kind === 'chat')
      setConversations(items); setProfiles(chatProfiles)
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
  }, [conversation?.id])

  const refreshConversations = async () => {
    const items = await api<Conversation[]>(`/conversations?knowledge_base_id=${kb.id}`)
    setConversations(items)
    if (conversation) setConversation(items.find((item) => item.id === conversation.id) || conversation)
  }
  const openConversation = async (item: Conversation) => {
    if (sending) return
    setConversation(item); setTrace(null)
    setProfileId(item.chat_profile_id || profiles.find((profile) => profile.is_default)?.id || '')
    setThinking(item.thinking_enabled); setEffort(item.thinking_effort)
    setMessages(await api<Message[]>(`/conversations/${item.id}/messages`))
  }
  const createConversation = async (title = '新对话') => {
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
    if (!conversation) { setMessages([]); setTrace(null); return }
    await api(`/conversations/${conversation.id}/messages`, { method: 'DELETE' })
    setMessages([]); setTrace(null); await refreshConversations()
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
    if (question.startsWith('/')) {
      const [command, ...rest] = question.split(/\s+/); const argument = rest.join(' ').trim()
      setInput('')
      if (command === '/clear') { await clearConversation(); return }
      if (command === '/new') { await createConversation(argument || '新对话'); return }
      if (command === '/rename') {
        if (!conversation || !argument) { setMessages((items) => [...items, { role: 'assistant', content: '用法：/rename <名称>', citations: [] }]); return }
        await patchConversation({ title: argument }); return
      }
      if (command === '/model') { modelSelect.current?.focus(); return }
      if (command === '/thinking') {
        const levels = ['off', 'low', 'medium', 'high', 'xhigh']
        if (!levels.includes(argument)) { setMessages((items) => [...items, { role: 'assistant', content: '用法：/thinking <off|low|medium|high|xhigh>', citations: [] }]); return }
        const enabled = argument !== 'off'; setThinking(enabled)
        if (enabled) setEffort(argument as 'low' | 'medium' | 'high' | 'xhigh')
        await patchConversation({ thinking_enabled: enabled, ...(enabled ? { thinking_effort: argument as 'low' | 'medium' | 'high' | 'xhigh' } : {}) }); return
      }
      if (command === '/help') { setMessages((items) => [...items, { role: 'assistant', content: slashCommands.map((item) => `${item.usage} — ${item.description}`).join('\n'), citations: [] }]); return }
      if (command === '/agent') {
        if (!argument) { navigate('/agents?create=1'); return }
        const created = await api<{ id: string }>('/agent/tasks', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kb.id, conversation_id: conversation?.id || null, objective: argument, model_profile_id: profileId, thinking_effort: thinking ? effort : 'off' }) })
        navigate(`/agents/${created.id}`); return
      }
      setMessages((items) => [...items, { role: 'assistant', content: `未知命令：${command}。输入 /help 查看可用命令。`, citations: [] }]); return
    }
    setInput(''); setSending(true); setTrace(null)
    const selectedProfile = profiles.find((profile) => profile.id === profileId)
    setMessages((current) => [...current, { role: 'user', content: question, citations: [], status: 'succeeded' }, { role: 'assistant', content: '', citations: [], model_label: selectedProfile ? `${selectedProfile.name} · ${selectedProfile.model}` : '', status: 'queued' }])
    try {
      const currentConversation = await ensureConversation()
      await streamChat(currentConversation.id, question, {
        retrieval: setTrace,
        token: (token, replace) => setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, content: replace ? token : message.content + token, status: 'succeeded' } : message)),
        citations: (citations) => setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, citations } : message)),
        done: () => void refreshConversations(),
      }, { chat_profile_id: profileId, thinking_enabled: thinking, thinking_effort: effort })
    } catch (value) {
      setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, content: `请求失败：${(value as Error).message}` } : message))
    } finally { setSending(false) }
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
        <div className="chat-view-toolbar"><button onClick={() => setRenderMarkdown((value) => !value)}>{renderMarkdown ? 'Markdown' : '纯文本'}</button></div>
        <div className="chat-scroll">
          {!messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>从知识库开始提问</h2><p>回答会严格依据检索到的资料，并附上可追溯引用。</p><div className="prompt-suggestions">{['总结这批资料的核心内容', '有哪些值得注意的关键结论？', '比较不同文档中的相关观点'].map((text) => <button key={text} onClick={() => setInput(text)}>{text}<ArrowRight size={14} /></button>)}</div></div>}
          {messages.map((message, index) => (
            <article key={index} className={`message ${message.role}`}>
              <div className="message-avatar">{message.role === 'user' ? '你' : <Bot size={17} />}</div>
              <div className="message-body"><div className="message-label">{message.role === 'user' ? '你' : 'Local RAG'}</div><MarkdownContent enabled={message.role === 'assistant' && renderMarkdown} text={message.content || (message.status === 'failed' ? `生成失败：${message.error || '未知错误'}` : ['queued', 'running'].includes(message.status || '') ? '正在后台检索与组织答案…' : sending ? '正在提交后台任务…' : '')} />{message.citations.length > 0 && <div className="citation-chips">{message.citations.map((citation) => <a key={`${citation.chunk_id}-${citation.index}`} href={`/api/documents/${citation.document_id}/source${citation.page ? `#page=${citation.page}` : ''}`} target="_blank" rel="noreferrer"><span>{citation.index}</span>{citation.document_name}{citation.page ? ` · 第 ${citation.page} 页` : ''}</a>)}</div>}{message.role === 'assistant' && message.model_label && <small className="message-model">{message.model_label}</small>}</div>
            </article>
          ))}
          <div ref={bottom} />
        </div>
        <form className="chat-composer" onSubmit={send}><CommandMenu commands={commands} activeIndex={commandIndex} onSelect={(command) => setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : ''))} /><textarea rows={2} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => { if (commands.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); setCommandIndex((current) => (current + (e.key === 'ArrowDown' ? 1 : commands.length - 1)) % commands.length); return } if (commands.length && e.key === 'Tab') { e.preventDefault(); const command = commands[commandIndex]; setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : '')); return } if (e.key === 'Escape') { setInput(input.startsWith('/') ? '' : input); return } if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (commands.length && !commands.some((command) => command.name === input.trim())) { const command = commands[commandIndex]; setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : '')); return } e.currentTarget.form?.requestSubmit() } }} placeholder="提问，或输入 / 查看命令…" /><div className="composer-toolbar"><div className="model-controls"><select ref={modelSelect} aria-label="对话模型" value={profileId} onChange={(e) => { setProfileId(e.target.value); void patchConversation({ chat_profile_id: e.target.value }) }}>{profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name} · {profile.model}</option>)}</select><span className={`thinking-select ${thinking ? 'active' : ''}`}><Brain size={13} /><select aria-label="Thinking 强度" value={thinking ? effort : 'off'} onChange={(e) => { const value = e.target.value as 'off' | 'low' | 'medium' | 'high' | 'xhigh'; const enabled = value !== 'off'; setThinking(enabled); if (enabled) setEffort(value); void patchConversation({ thinking_enabled: enabled, ...(enabled ? { thinking_effort: value } : {}) }) }}><option value="off">Thinking 关</option><option value="low">Thinking 低</option><option value="medium">Thinking 中</option><option value="high">Thinking 高</option><option value="xhigh">Thinking 极高</option></select></span><span><Database size={13} />最多 8 条证据</span></div><button className="send-button" disabled={sending || !input.trim() || messages.some((message) => message.role === 'assistant' && ['queued', 'running'].includes(message.status || ''))}><Send size={17} /></button></div></form>
      </section>
      <aside className="evidence-panel">
        <div className="evidence-heading"><div><span className="eyebrow">EVIDENCE</span><h3>证据与检索</h3></div><div className="evidence-actions">{trace && <span>{trace.elapsed_ms} ms</span>}<button onClick={() => void clearConversation()}>清空</button></div></div>
        {trace ? <><div className="query-rewrite"><small>检索问题</small><p>{trace.rewritten_query}</p></div>{trace.hits.slice(0, 8).map((hit, index) => <article className="evidence-hit" key={hit.chunk_id}><span>{index + 1}</span><div><strong>{hit.document_name}</strong><p>{hit.text}</p><small>重排 {hit.rerank_score?.toFixed(3)} · RRF {hit.rrf_score.toFixed(4)}</small><a target="_blank" rel="noreferrer" href={`/api/documents/${hit.document_id}/source${hit.page ? `#page=${hit.page}` : ''}`}>打开原始资料<ArrowRight size={12} /></a></div></article>)}</> : <div className="panel-placeholder"><Search size={26} /><p>发送问题后，这里会展示实际提供给模型的证据。</p></div>}
      </aside>
      {renameItem && <TextInputDialog title="重命名会话" value={renameTitle} onChange={setRenameTitle} onClose={() => setRenameItem(null)} onConfirm={() => void renameConversation()} />}
      {deleteItem && <ConfirmDialog title="删除会话" description={`确定删除“${deleteItem.title}”及其聊天记录？`} onClose={() => setDeleteItem(null)} onConfirm={() => void removeConversation(deleteItem)} />}
    </div>
  )
}

function RetrievalPage() {
  const { knowledgeBases } = useApp()
  const [kbId, setKbId] = useState('')
  const [query, setQuery] = useState('')
  const [trace, setTrace] = useState<RetrievalTrace | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { if (!kbId && knowledgeBases[0]) setKbId(knowledgeBases[0].id) }, [knowledgeBases])
  const run = async (event: FormEvent) => { event.preventDefault(); setBusy(true); setError(''); try { setTrace(await api('/retrieval/debug', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kbId, query }) })) } catch (value) { setError((value as Error).message) } finally { setBusy(false) } }
  return <div className="page"><PageHeader eyebrow="RETRIEVAL LAB" title="检索调试" description="查看向量、全文、RRF 融合和重排阶段的真实结果。" /><form className="search-console" onSubmit={run}><select value={kbId} onChange={(e) => setKbId(e.target.value)} required><option value="">选择知识库</option>{knowledgeBases.map((kb) => <option key={kb.id} value={kb.id}>{kb.name}</option>)}</select><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="输入需要检索的问题或关键词" required /><button className="primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={17} /> : <Search size={17} />}运行检索</button></form>{error && <ErrorNote>{error}</ErrorNote>}{trace ? <section className="trace-results"><div className="trace-summary"><div><small>原始问题</small><p>{trace.original_query}</p></div><ArrowRight size={18} /><div><small>独立检索问题</small><p>{trace.rewritten_query}</p></div><span>{trace.elapsed_ms} ms</span></div><div className="trace-table"><div className="trace-row trace-head"><span>#</span><span>命中内容</span><span>向量</span><span>全文</span><span>RRF</span><span>重排</span></div>{trace.hits.map((hit, index) => <div className="trace-row" key={hit.chunk_id}><span>{index + 1}</span><span><strong>{hit.document_name}</strong><small>{hit.section || hit.locator}</small><p>{hit.text}</p></span><span>{hit.vector_rank ? `#${hit.vector_rank}` : '—'}</span><span>{hit.fts_rank ? `#${hit.fts_rank}` : '—'}</span><span>{hit.rrf_score.toFixed(4)}</span><span className="score-strong">{hit.rerank_score?.toFixed(3)}</span></div>)}</div></section> : <div className="blank-canvas"><FileSearch size={34} /><h3>检索过程会完整显示在这里</h3><p>适合排查“为什么搜到这段”以及调整知识库阈值。</p></div>}</div>
}

function EvaluationPage() {
  const { knowledgeBases } = useApp()
  const [kbId, setKbId] = useState('')
  const [datasets, setDatasets] = useState<EvaluationDataset[]>([])
  const [datasetId, setDatasetId] = useState('')
  const [runs, setRuns] = useState<EvaluationRun[]>([])
  const [datasetName, setDatasetName] = useState('')
  const [question, setQuestion] = useState('')
  const [reference, setReference] = useState('')
  const [relevantDocs, setRelevantDocs] = useState('')
  useEffect(() => { if (!kbId && knowledgeBases[0]) setKbId(knowledgeBases[0].id) }, [knowledgeBases])
  const refresh = async () => { const [data, runData] = await Promise.all([api<EvaluationDataset[]>(`/evaluations/datasets${kbId ? `?knowledge_base_id=${kbId}` : ''}`), api<EvaluationRun[]>(`/evaluations/runs${datasetId ? `?dataset_id=${datasetId}` : ''}`)]); setDatasets(data); setRuns(runData); if (!datasetId && data[0]) setDatasetId(data[0].id) }
  useEffect(() => { void refresh(); const timer = setInterval(() => void refresh(), 3000); return () => clearInterval(timer) }, [kbId, datasetId])
  const createDataset = async (e: FormEvent) => { e.preventDefault(); const created = await api<EvaluationDataset>('/evaluations/datasets', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kbId, name: datasetName }) }); setDatasetName(''); setDatasetId(created.id); await refresh() }
  const addCase = async (e: FormEvent) => { e.preventDefault(); await api(`/evaluations/datasets/${datasetId}/cases`, { method: 'POST', body: JSON.stringify({ question, reference_answer: reference, relevant_document_ids: relevantDocs.split(',').map((item) => item.trim()).filter(Boolean) }) }); setQuestion(''); setReference(''); setRelevantDocs('') }
  const startRun = async () => { await api(`/evaluations/datasets/${datasetId}/runs`, { method: 'POST' }); await refresh() }
  return <div className="page"><PageHeader eyebrow="EVALUATION" title="评测实验" description="用固定问题集比较检索召回与答案忠实度，保存每次配置快照。" actions={<button className="primary" disabled={!datasetId} onClick={() => void startRun()}><FlaskConical size={17} />运行评测</button>} /><div className="evaluation-grid"><section className="eval-builder"><h3>评测集</h3><label>知识库<select value={kbId} onChange={(e) => { setKbId(e.target.value); setDatasetId('') }}><option value="">选择知识库</option>{knowledgeBases.map((kb) => <option value={kb.id} key={kb.id}>{kb.name}</option>)}</select></label><form className="inline-form" onSubmit={createDataset}><input value={datasetName} onChange={(e) => setDatasetName(e.target.value)} placeholder="新评测集名称" required /><button><Plus size={16} />创建</button></form><label>当前评测集<select value={datasetId} onChange={(e) => setDatasetId(e.target.value)}><option value="">请选择</option>{datasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}</select></label><hr /><h3>添加问题</h3><form className="form-stack" onSubmit={addCase}><label>问题<textarea value={question} onChange={(e) => setQuestion(e.target.value)} required /></label><label>参考答案<textarea value={reference} onChange={(e) => setReference(e.target.value)} /></label><label>相关文档 ID<input value={relevantDocs} onChange={(e) => setRelevantDocs(e.target.value)} placeholder="多个 ID 用逗号分隔" /></label><button disabled={!datasetId}>添加用例</button></form></section><section className="eval-results"><div className="panel-heading"><div><span className="eyebrow">RUNS</span><h2>评测结果</h2></div></div>{runs.map((run) => { const metrics = JSON.parse(run.metrics_json || '{}'); return <article className="run-card" key={run.id}><div className="run-card-head"><div><StatusBadge status={run.status} /><time>{new Date(run.created_at).toLocaleString()}</time></div><code>{run.id.slice(0, 8)}</code></div>{run.status === 'succeeded' && <div className="metric-grid">{Object.entries(metrics).map(([name, value]) => <div key={name}><small>{name.replace('_', '@')}</small><strong>{Number(value).toFixed(3)}</strong></div>)}</div>}{run.error && <ErrorNote>{run.error}</ErrorNote>}</article>})}{!runs.length && <div className="blank-canvas compact"><FlaskConical size={30} /><h3>暂无评测运行</h3><p>添加用例后开始第一次评测。</p></div>}</section></div></div>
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
  const [localModels, setLocalModels] = useState<string[]>([])
  const emptyForm = { name: '', kind: 'chat', provider: 'ollama', base_url: 'http://localhost:11434/v1', model: '', dimensions: '', api_key: '' }
  const [form, setForm] = useState(emptyForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [deleteProfile, setDeleteProfile] = useState<ModelProfile | null>(null)
  const [showApiKey, setShowApiKey] = useState(false)
  const editRequest = useRef(0)
  const providerUrls: Record<string, string> = { ollama: 'http://localhost:11434/v1', openai: 'https://api.openai.com/v1', deepseek: 'https://api.deepseek.com', siliconflow: 'https://api.siliconflow.cn/v1', opencode_go: 'https://opencode.ai/zen/go/v1', openai_compatible: '' }
  const refresh = async () => setProfiles(await api<ModelProfile[]>('/model-profiles'))
  useEffect(() => { void refresh() }, [])
  useEffect(() => { void api<string[]>('/local-models').then(setLocalModels) }, [])
  const save = async (e: FormEvent) => {
    e.preventDefault(); setMessage('')
    const payload = { ...form, dimensions: form.kind === 'embedding' ? Number(form.dimensions) : null, api_key: form.api_key || null }
    try {
      await api(editingId ? `/model-profiles/${editingId}` : '/model-profiles', { method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(payload) })
      setEditingId(null); setForm(emptyForm); setShowApiKey(false); await refresh()
    } catch (value) { setMessage((value as Error).message) }
  }
  const edit = async (profile: ModelProfile) => {
    const request = ++editRequest.current
    setEditingId(profile.id)
    setForm({ name: profile.name, kind: profile.kind, provider: profile.provider, base_url: profile.base_url, model: profile.model, dimensions: profile.dimensions?.toString() || '', api_key: '' })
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
                <div><strong>{profile.name}{profile.is_default && <em>默认</em>}</strong><p>{profile.model}</p><small>{profile.provider} · {profile.base_url}{profile.dimensions ? ` · ${profile.dimensions} 维` : ''}{profile.has_api_key ? ' · 已保存密钥' : ''}</small></div>
                <div className="profile-actions"><button onClick={() => void edit(profile)}><Pencil size={12} />编辑</button><button onClick={() => void test(profile.id)}>测试</button>{!profile.is_default && <button onClick={() => void makeDefault(profile.id)}>设为默认</button>}{!profile.is_default && <button className="danger" onClick={() => setDeleteProfile(profile)}><Trash2 size={13} /></button>}</div>
              </article>
            ))}
          </div>
          {message && <div className="toast-note">{message}<button onClick={() => setMessage('')}><X size={14} /></button></div>}
        </section>
        <aside className="settings-form">
          <h3>{editingId ? '编辑模型配置' : '添加供应商 / 模型'}</h3>
          <form className="form-stack" onSubmit={save}>
            <label>供应商<select value={form.provider} onChange={(e) => { const provider = e.target.value; setForm({ ...form, provider, base_url: providerUrls[provider], model: provider === 'opencode_go' ? 'deepseek-v4-flash' : form.model }) }}><option value="ollama">Ollama（本地）</option><option value="openai">OpenAI</option><option value="deepseek">DeepSeek</option><option value="siliconflow">SiliconFlow</option><option value="opencode_go">OpenCode Go</option><option value="openai_compatible">其他 OpenAI 兼容服务</option></select></label>
            <label>显示名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required /></label>
            <label>用途<select disabled={!!editingId} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}><option value="chat">对话生成</option><option value="embedding">Embedding</option></select></label>
            <label>Base URL<input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} disabled={lockedBaseUrl} required /></label>
            <label>模型名称<input list={modelList} value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder={form.provider === 'opencode_go' || form.provider === 'deepseek' ? 'deepseek-v4-flash' : 'qwen3.5:4b-rag'} required /><datalist id="local-models">{localModels.map((model) => <option value={model} key={model} />)}</datalist><datalist id="opencode-go-models">{openCodeGoModels.map((model) => <option value={model} key={model} />)}</datalist></label>
            {form.kind === 'embedding' && <label>向量维度<input type="number" value={form.dimensions} onChange={(e) => setForm({ ...form, dimensions: e.target.value })} required /></label>}
            <label>API Key<div className="secret-input"><input type={showApiKey ? 'text' : 'password'} value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} placeholder={form.provider === 'ollama' ? '本地 Ollama 可留空' : '输入供应商 API Key'} /><button type="button" aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'} onClick={() => setShowApiKey((value) => !value)}>{showApiKey ? <EyeOff size={16} /> : <Eye size={16} />}</button></div></label>
            <div className="button-row">{editingId && <button type="button" onClick={cancelEdit}>取消</button>}<button className="primary wide">{editingId ? '保存修改' : '保存配置'}</button></div>
          </form>
        </aside>
      </div>
      {deleteProfile && <ConfirmDialog title="删除模型配置" description={`确定删除“${deleteProfile.name}”？`} onClose={() => setDeleteProfile(null)} onConfirm={() => void remove(deleteProfile)} />}
    </div>
  )
}

function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) { return <div className="modal-backdrop" onMouseDown={onClose}><div className="modal" onMouseDown={(e) => e.stopPropagation()}><div className="modal-head"><h2>{title}</h2><button className="icon-button" onClick={onClose}><X size={19} /></button></div>{children}</div></div> }
function ErrorNote({ children }: { children: ReactNode }) { return <div className="error-note"><CircleAlert size={16} />{children}</div> }
function Loading({ label }: { label: string }) { return <div className="full-loading"><LoaderCircle className="spin" /><span>{label}</span></div> }

export default App
