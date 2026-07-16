import {
  ArrowRight,
  Check,
  ChevronDown,
  Database,
  FileSearch,
  Folder,
  FlaskConical,
  LoaderCircle,
  Menu,
  Plus,
  Search,
  Upload,
} from 'lucide-react'
import {
  FormEvent,
  ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { Navigate, Route, Routes, useLocation, useParams } from 'react-router-dom'
import { LoginPage, ChangePasswordPage, type AuthUser } from '../features/auth/AuthScreens'
import { folderPath } from '../features/chat/mentions'
import { DocumentsPanel } from '../features/documents/DocumentsPanel'
import { KnowledgeHomePage } from '../features/knowledge/KnowledgeHomePage'
import { ModelSettingsPage } from '../features/models/ModelSettingsPage'
import { ProjectChatPage } from '../features/projects/ProjectChatPage'
import { RagStatusNotice } from '../features/rag/RagStatusNotice'
import { ErrorNote, Loading, PageHeader, StatusBadge } from './AppPrimitives'
import { api, getModelProfiles } from '../shared/api'
import type {
  DocumentFolder,
  DocumentTag,
  Conversation,
  EvaluationDataset,
  EvaluationCase,
  EvaluationRun,
  KnowledgeBase,
  Health,
  ModelProfile,
  Project,
  RetrievalTrace,
} from '../shared/types'
import { AppContext, useApp } from './AppContext'
import { ProjectSidebar } from './ProjectSidebar'

function App() {
  const [user, setUser] = useState<AuthUser | null | undefined>(undefined)
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBase[]>([])
  const [projects, setProjects] = useState<Project[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [modelProfiles, setModelProfiles] = useState<ModelProfile[]>([])
  const [health, setHealth] = useState<Health | null>(null)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem('layout.sidebarCollapsed') === 'true')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const mobileSidebarButton = useRef<HTMLButtonElement>(null)
  const location = useLocation()

  const refreshKnowledgeBases = useCallback(async () => {
    setKnowledgeBases(await api<KnowledgeBase[]>('/knowledge-bases'))
  }, [])
  const refreshProjects = useCallback(async () => {
    setProjects(await api<Project[]>('/projects'))
  }, [])
  const upsertProject = useCallback((project: Project) => {
    setProjects((current) => [project, ...current.filter((item) => item.id !== project.id)]
      .sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at)))
  }, [])
  const refreshConversations = useCallback(async () => {
    setConversations(await api<Conversation[]>('/conversations'))
  }, [])
  const refreshModelProfiles = useCallback(async (force = false) => {
    setModelProfiles(await getModelProfiles(force))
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
    void Promise.all([
      refreshKnowledgeBases(),
      refreshProjects(),
      refreshConversations(),
      refreshModelProfiles(),
    ])
    const refreshHealth = () => void Promise.all([
      api<Health>('/health'),
      api<KnowledgeBase[]>('/knowledge-bases'),
    ]).then(([nextHealth, nextKnowledgeBases]) => {
      setHealth(nextHealth)
      setKnowledgeBases(nextKnowledgeBases)
    }).catch(() => setHealth(null))
    refreshHealth()
    const timer = window.setInterval(refreshHealth, 5_000)
    return () => window.clearInterval(timer)
  }, [refreshConversations, refreshKnowledgeBases, refreshModelProfiles, refreshProjects, user])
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
  const logout = async () => { await api('/auth/logout', { method: 'POST' }); setUser(null); setKnowledgeBases([]); setProjects([]); setConversations([]); setModelProfiles([]) }

  return (
    <AppContext.Provider value={{ knowledgeBases, refreshKnowledgeBases, projects, refreshProjects, upsertProject, conversations, refreshConversations, upsertConversation, removeConversation, modelProfiles, refreshModelProfiles, health, user, logout }}>
      <div className={`app-shell ${sidebarCollapsed ? 'sidebar-collapsed' : ''} ${sidebarOpen ? 'mobile-sidebar-open' : ''}`}>
        <button ref={mobileSidebarButton} className="mobile-sidebar-button" aria-label="打开导航" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)}><Menu size={20} /></button>
        <button className="sidebar-backdrop" aria-label="关闭导航" onClick={() => { setSidebarOpen(false); mobileSidebarButton.current?.focus() }} />
        <ProjectSidebar collapsed={sidebarCollapsed} onCollapsed={setSidebarCollapsed} />
        <main className="main-content">
          <Routes>
            <Route path="/" element={<Navigate replace to="/knowledge-bases" />} />
            <Route path="/knowledge-bases" element={<KnowledgeHomePage knowledgeBases={knowledgeBases} refreshKnowledgeBases={refreshKnowledgeBases} refreshProjects={refreshProjects} health={health} />} />
            <Route path="/knowledge-bases/:kbId" element={<KnowledgeBasePage />} />
            <Route path="/knowledge-bases/:kbId/documents" element={<KnowledgeBasePage />} />
            <Route path="/projects/:projectId/chat" element={<ProjectChatPage />} />
            <Route path="/projects/:projectId/chat/:conversationId" element={<ProjectChatPage />} />
            <Route path="/retrieval" element={<RetrievalPage />} />
            <Route path="/evaluations" element={<EvaluationPage />} />
            <Route path="/settings" element={<ModelSettingsPage profiles={modelProfiles} refreshModelProfiles={refreshModelProfiles} />} />
          </Routes>
        </main>
      </div>
    </AppContext.Provider>
  )
}

function KnowledgeBasePage() {
  const { kbId = '' } = useParams()
  const { knowledgeBases } = useApp()
  const kb = knowledgeBases.find((item) => item.id === kbId)
  if (!kb) return <Loading label="正在读取知识库" />
  return (
    <div className="workspace-page">
      <div className="workspace-topbar">
        <div><span className="kb-avatar small">{kb.name.slice(0, 1)}</span><div><strong>{kb.name}</strong><small>{kb.description || '本地知识库'}</small></div></div>
      </div>
      <DocumentsPanel kb={kb} />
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
  const selectedKb = knowledgeBases.find((item) => item.id === kbId)
  useEffect(() => { if (!kbId && knowledgeBases[0]) setKbId(knowledgeBases[0].id) }, [kbId, knowledgeBases])
  useEffect(() => {
    setFolderIds([])
    setTagIds([])
    if (!kbId) { setFolders([]); setTags([]); return }
    void Promise.all([api<DocumentFolder[]>(`/knowledge-bases/${kbId}/folders`), api<DocumentTag[]>(`/knowledge-bases/${kbId}/tags`)]).then(([folderData, tagData]) => { setFolders(folderData); setTags(tagData) })
  }, [kbId])
  const run = async (event: FormEvent) => { event.preventDefault(); setBusy(true); setError(''); try { setTrace(await api('/retrieval/debug', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kbId, query, retrieval_folder_ids: folderIds, retrieval_tag_ids: tagIds }) })) } catch (value) { setError((value as Error).message) } finally { setBusy(false) } }
  return <div className="page"><PageHeader eyebrow="RETRIEVAL LAB" title="检索调试" description="验证问题如何被改写、哪些候选被召回，以及最终哪些证据真正进入模型。" />{selectedKb && <RagStatusNotice kb={selectedKb} />}<form className="search-console" onSubmit={run}><label className="retrieval-control"><span>知识库</span><select value={kbId} onChange={(e) => setKbId(e.target.value)} required><option value="">选择知识库</option>{knowledgeBases.map((kb) => <option key={kb.id} value={kb.id}>{kb.name}</option>)}</select></label><label className="retrieval-control retrieval-query"><span>检索问题</span><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="例如：动态网络下 TPSN 的局限是什么？" required /></label><button className="primary retrieval-run" title={selectedKb && !selectedKb.retrieval_available ? selectedKb.retrieval_unavailable_reason || 'RAG 当前不可用' : undefined} disabled={busy || !selectedKb?.retrieval_available}>{busy ? <LoaderCircle className="spin" size={17} /> : <Search size={17} />}运行检索</button><fieldset className="retrieval-scope retrieval-folder-list"><legend>文件夹范围 · {folderIds.length ? `已选择 ${folderIds.length} 个` : '全部资料'}</legend><button type="button" className={!folderIds.length ? 'active' : ''} onClick={() => setFolderIds([])}><Database size={14} /><span>全部资料</span></button>{folders.map((folder) => { const selected = folderIds.includes(folder.id); return <button type="button" aria-pressed={selected} className={selected ? 'active' : ''} key={folder.id} onClick={() => setFolderIds((items) => selected ? items.filter((id) => id !== folder.id) : [...items, folder.id])}>{selected ? <Check size={14} /> : <Folder size={14} />}<span>@{folderPath(folder, folders)}</span><small>{folder.total_document_count}</small></button> })}</fieldset>{tags.length > 0 && <fieldset className="retrieval-scope retrieval-folder-list"><legend>标签范围 · {tagIds.length ? `已选择 ${tagIds.length} 个` : '不限标签'}</legend>{tags.map((tag) => { const selected = tagIds.includes(tag.id); return <button type="button" aria-pressed={selected} className={selected ? 'active' : ''} key={tag.id} onClick={() => setTagIds((items) => selected ? items.filter((id) => id !== tag.id) : [...items, tag.id])}>{selected ? <Check size={14} /> : <Plus size={14} />}<span>#{tag.name}</span><small>{tag.document_count}</small></button> })}</fieldset>}<p className="retrieval-guide">文件夹和标签同时选择时取交集。候选内容用于检查召回与排序；实际入模证据才会提供给回答模型。</p></form>{error && <ErrorNote>{error}</ErrorNote>}{trace ? <section className="trace-results"><div className="trace-summary"><div><small>原始问题</small><p>{trace.original_query}</p></div><ArrowRight size={18} /><div><small>{trace.route} · {trace.intent}</small><p>{trace.standalone_question}</p></div><span>{trace.elapsed_ms} ms</span></div><TraceSection title="候选内容" count={trace.candidates.length}>{trace.candidates.map((hit, index) => <article className="trace-item" key={hit.chunk_id}><header><span className="trace-index">{index + 1}</span><div><strong>{hit.document_name}</strong><small>{hit.heading_path || hit.locator || '未标注位置'}</small></div><b>{hit.rerank_score?.toFixed(3) ?? '—'}</b></header><p>{hit.text}</p><footer><span>向量 {hit.vector_rank ? `#${hit.vector_rank}` : '—'}</span><span>全文 {hit.fts_rank ? `#${hit.fts_rank}` : '—'}</span><span>RRF {hit.rrf_score.toFixed(4)}</span></footer></article>)}</TraceSection><TraceSection title="实际入模证据" count={trace.selected_evidence.length}>{trace.selected_evidence.map((item, index) => <article className="trace-item selected" key={item.chunk_id}><header><span className="trace-index">{index + 1}</span><div><strong>{item.document_name}</strong><small>{item.heading_path || item.locator || '未标注位置'}</small></div><b>{item.token_count} tokens</b></header><p>{item.support_text}</p><footer><span>重排 {item.rerank_score?.toFixed(3) ?? '—'}</span><span>文档证据</span></footer></article>)}</TraceSection></section> : <div className="blank-canvas"><FileSearch size={34} /><h3>尚未运行检索</h3><p>运行后可分别展开候选内容和实际入模证据，定位召回、排序或证据预算问题。</p></div>}</div>
}

function EvaluationPage() {
  const { knowledgeBases, modelProfiles } = useApp()
  const [kbId, setKbId] = useState('')
  const [datasets, setDatasets] = useState<EvaluationDataset[]>([])
  const [datasetId, setDatasetId] = useState('')
  const [cases, setCases] = useState<EvaluationCase[]>([])
  const [runs, setRuns] = useState<EvaluationRun[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [folderIds, setFolderIds] = useState<string[]>([])
  const profiles = useMemo(
    () => modelProfiles.filter((item) => item.kind === 'chat' && item.is_enabled),
    [modelProfiles],
  )
  const [answerProfileId, setAnswerProfileId] = useState('')
  const [judgeProfileId, setJudgeProfileId] = useState('')
  const [plannerProfileId, setPlannerProfileId] = useState('')
  const [budgetPolicy, setBudgetPolicy] = useState<'adaptive' | 'economy'>('adaptive')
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
  const selectedKb = knowledgeBases.find((item) => item.id === kbId)
  useEffect(() => { if (!kbId && knowledgeBases[0]) setKbId(knowledgeBases[0].id) }, [kbId, knowledgeBases])
  useEffect(() => { const preferred = profiles.find((item) => item.is_default)?.id || profiles[0]?.id || ''; setAnswerProfileId((current) => profiles.some((item) => item.id === current) ? current : preferred); setJudgeProfileId((current) => profiles.some((item) => item.id === current) ? current : preferred); setPlannerProfileId((current) => profiles.some((item) => item.id === current) ? current : preferred) }, [profiles])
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
  return <div className="page"><PageHeader eyebrow="EVALUATION" title="评测实验" description="端到端比较检索、回答、引用、拒答和 token 成本。" actions={<button className="primary" disabled={!selectedKb?.retrieval_available || !datasetId || !answerProfileId || !judgeProfileId || !plannerProfileId || !cases.some((item) => item.status === 'approved')} onClick={() => void startRun()}><FlaskConical size={17} />运行评测</button>} />{selectedKb && <RagStatusNotice kb={selectedKb} />}<div className="evaluation-grid"><section className="eval-builder"><h3>评测集</h3><label>知识库<select value={kbId} onChange={(e) => { setKbId(e.target.value); setDatasetId('') }}><option value="">选择知识库</option>{knowledgeBases.map((kb) => <option value={kb.id} key={kb.id}>{kb.name}</option>)}</select></label><form className="inline-form" onSubmit={createDataset}><input value={datasetName} onChange={(e) => setDatasetName(e.target.value)} placeholder="新评测集名称" required /><button><Plus size={16} />创建</button></form><label>当前评测集<select value={datasetId} onChange={(e) => setDatasetId(e.target.value)}><option value="">请选择</option>{datasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}</select></label><div className="eval-transfer"><button type="button" disabled={!datasetId} onClick={() => importInput.current?.click()}><Upload size={14} />导入 JSON/CSV</button><input ref={importInput} hidden type="file" accept=".json,.csv" onChange={(event) => { const file = event.target.files?.[0]; if (file) void importCases(file) }} />{datasetId && <><a href={`/api/evaluations/datasets/${datasetId}/cases/export?format=json`}>导出 JSON</a><a href={`/api/evaluations/datasets/${datasetId}/cases/export?format=csv`}>导出 CSV</a></>}</div><label>被测模型<select value={answerProfileId} onChange={(e) => setAnswerProfileId(e.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>裁判模型<select value={judgeProfileId} onChange={(e) => setJudgeProfileId(e.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>规划模型<select value={plannerProfileId} onChange={(e) => setPlannerProfileId(e.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label><label>上下文预算<select value={budgetPolicy} onChange={(e) => setBudgetPolicy(e.target.value as 'adaptive' | 'economy')}><option value="adaptive">自适应 8K/16K/32K</option><option value="economy">经济模式 4K/8K/16K</option></select></label><hr /><h3>添加评测问题</h3><form className="form-stack" onSubmit={addCase}><label>问题<textarea value={question} onChange={(e) => setQuestion(e.target.value)} required /></label><label>参考答案<textarea value={reference} onChange={(e) => setReference(e.target.value)} /></label><label>预期文档 ID<input value={relevantDocs} onChange={(e) => setRelevantDocs(e.target.value)} placeholder="多个 ID 用逗号分隔" /></label><label>预期证据（每行一条）<textarea value={expectedEvidence} onChange={(e) => setExpectedEvidence(e.target.value)} /></label><label>标签<input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="fact, manual, code" /></label><label>备注<textarea value={notes} onChange={(e) => setNotes(e.target.value)} /></label><fieldset className="retrieval-scope"><legend>用例检索范围 · {folderIds.length ? `${folderIds.length} 个文件夹` : '全部资料'}</legend>{folders.map((folder) => <label key={folder.id}><input type="checkbox" checked={folderIds.includes(folder.id)} onChange={() => setFolderIds((items) => items.includes(folder.id) ? items.filter((id) => id !== folder.id) : [...items, folder.id])} />@{folderPath(folder, folders)}</label>)}</fieldset><label className="checkbox-line"><input type="checkbox" checked={answerable} onChange={(e) => setAnswerable(e.target.checked)} />资料中可回答</label><label>状态<select value={caseStatus} onChange={(e) => setCaseStatus(e.target.value as 'draft' | 'approved')}><option value="draft">草稿（推荐先审核）</option><option value="approved">已审核</option></select></label><button disabled={!datasetId}>添加用例</button></form></section><section className="eval-results"><div className="panel-heading"><div><span className="eyebrow">CASES</span><h2>用例与运行</h2></div><span>{cases.filter((item) => item.status === 'approved').length}/{cases.length} 已审核</span></div><div className="eval-case-list">{cases.map((item) => <article className="run-card" key={item.id}><div className="run-card-head"><strong>{item.question}</strong><StatusBadge status={item.status} /></div><small>{item.answerable ? '可回答' : '应拒答'} · {item.retrieval_folder_ids.length ? `${item.retrieval_folder_ids.length} 个文件夹` : '全部资料'}</small>{item.status === 'draft' && <button onClick={() => void approveCase(item)}><Check size={14} />审核通过</button>}</article>)}</div><div className="panel-heading"><div><span className="eyebrow">RUNS</span><h2>评测结果</h2></div></div>{runs.map((run) => { const metrics = JSON.parse(run.metrics_json || '{}'); return <article className="run-card" key={run.id}><div className="run-card-head"><div><StatusBadge status={run.status} /><time>{new Date(run.created_at).toLocaleString()}</time></div><code>{run.id.slice(0, 8)}</code></div>{run.status === 'succeeded' && <div className="metric-grid">{Object.entries(metrics).map(([name, value]) => <div key={name}><small>{name.replace('_', '@')}</small><strong>{typeof value === 'number' ? value.toFixed(3) : String(value)}</strong></div>)}</div>}{run.error && <ErrorNote>{run.error}</ErrorNote>}</article>})}{!runs.length && <div className="blank-canvas compact"><FlaskConical size={30} /><h3>暂无评测运行</h3><p>审核用例后开始第一次评测。</p></div>}</section></div></div>
}


export default App
