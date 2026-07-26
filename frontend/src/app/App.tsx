import { Menu } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { ChangePasswordPage, LoginPage, type AuthUser } from '../features/auth/AuthScreens'
import { EvaluationPage } from '../features/knowledge/EvaluationPage'
import { KnowledgeBasePage, KnowledgeDocumentsPage } from '../features/knowledge/KnowledgeBasePage'
import { KnowledgeHomePage } from '../features/knowledge/KnowledgeHomePage'
import { RetrievalPage } from '../features/knowledge/RetrievalPage'
import { ModelSettingsPage } from '../features/models/ModelSettingsPage'
import { ArchivedProjectsPage } from '../features/projects/ArchivedProjectsPage'
import { ProjectChatPage } from '../features/projects/ProjectChatPage'
import { api, getModelProfiles } from '../shared/api'
import type { Conversation, Health, KnowledgeBase, ModelProfile, Project } from '../shared/types'
import { AppContext, type ApplicationDataLoadState, type KnowledgeBasesLoadState } from './AppContext'
import { Loading } from './AppPrimitives'
import { ProjectSidebar } from './ProjectSidebar'

const loadProjects = () => api<Project[]>('/projects')
const loadConversations = () => api<Conversation[]>('/conversations')

function App() {
  const [user, setUser] = useState<AuthUser | null | undefined>(undefined)
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBase[]>([])
  const [knowledgeBasesLoadState, setKnowledgeBasesLoadState] = useState<KnowledgeBasesLoadState>({ status: 'loading' })
  const [projects, setProjects] = useState<Project[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [modelProfiles, setModelProfiles] = useState<ModelProfile[]>([])
  const [applicationDataLoadState, setApplicationDataLoadState] = useState<ApplicationDataLoadState>({ status: 'loading' })
  const [health, setHealth] = useState<Health | null>(null)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem('layout.sidebarCollapsed') === 'true')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const mobileSidebarButton = useRef<HTMLButtonElement>(null)
  const applicationDataRequest = useRef(0)
  const resourceRequests = useRef({ knowledgeBases: 0, projects: 0, conversations: 0, profiles: 0 })
  const location = useLocation()

  const refreshKnowledgeBases = useCallback(async () => {
    const request = ++resourceRequests.current.knowledgeBases
    try {
      const items = await api<KnowledgeBase[]>('/knowledge-bases')
      if (request !== resourceRequests.current.knowledgeBases) return
      setKnowledgeBases(items)
      setKnowledgeBasesLoadState({ status: 'ready' })
    } catch (value) {
      if (request !== resourceRequests.current.knowledgeBases) return
      setKnowledgeBasesLoadState((current) => current.status === 'ready'
        ? current
        : { status: 'error', message: (value as Error).message })
      throw value
    }
  }, [])
  const upsertKnowledgeBase = useCallback((knowledgeBase: KnowledgeBase) => {
    resourceRequests.current.knowledgeBases += 1
    setKnowledgeBases((current) => [knowledgeBase, ...current.filter((item) => item.id !== knowledgeBase.id)]
      .sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at)))
  }, [])
  const removeKnowledgeBase = useCallback((knowledgeBaseId: string) => {
    resourceRequests.current.knowledgeBases += 1
    resourceRequests.current.projects += 1
    setKnowledgeBases((current) => current.filter((item) => item.id !== knowledgeBaseId))
    setProjects((current) => current.map((project) => ({
      ...project,
      knowledge_bases: project.knowledge_bases.filter((item) => item.id !== knowledgeBaseId),
    })))
  }, [])
  const refreshProjects = useCallback(async () => {
    const request = ++resourceRequests.current.projects
    const items = await loadProjects()
    if (request === resourceRequests.current.projects) setProjects(items)
  }, [])
  const upsertProject = useCallback((project: Project) => {
    resourceRequests.current.projects += 1
    setProjects((current) => [project, ...current.filter((item) => item.id !== project.id)]
      .sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at)))
  }, [])
  const removeProject = useCallback((projectId: string) => {
    resourceRequests.current.projects += 1
    resourceRequests.current.conversations += 1
    setProjects((current) => current.filter((item) => item.id !== projectId))
    setConversations((current) => current.filter((item) => item.project_id !== projectId))
  }, [])
  const refreshConversations = useCallback(async () => {
    const request = ++resourceRequests.current.conversations
    const items = await loadConversations()
    if (request === resourceRequests.current.conversations) setConversations(items)
  }, [])
  const refreshModelProfiles = useCallback(async (force = false) => {
    const request = ++resourceRequests.current.profiles
    const items = await getModelProfiles(force)
    if (request === resourceRequests.current.profiles) setModelProfiles(items)
  }, [])
  const upsertConversation = useCallback((conversation: Conversation) => {
    resourceRequests.current.conversations += 1
    setConversations((current) => [conversation, ...current.filter((item) => item.id !== conversation.id)]
      .sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at)))
  }, [])
  const removeConversation = useCallback((conversationId: string) => {
    resourceRequests.current.conversations += 1
    setConversations((current) => current.filter((item) => item.id !== conversationId))
  }, [])
  const refreshApplicationData = useCallback(async () => {
    const request = ++applicationDataRequest.current
    const generations = {
      projects: ++resourceRequests.current.projects,
      conversations: ++resourceRequests.current.conversations,
      profiles: ++resourceRequests.current.profiles,
    }
    setApplicationDataLoadState({ status: 'loading' })
    const results = await Promise.allSettled([
      loadProjects(),
      loadConversations(),
      getModelProfiles(true),
    ])
    if (request !== applicationDataRequest.current) return
    if (results[0].status === 'fulfilled' && generations.projects === resourceRequests.current.projects) setProjects(results[0].value)
    if (results[1].status === 'fulfilled' && generations.conversations === resourceRequests.current.conversations) setConversations(results[1].value)
    if (results[2].status === 'fulfilled' && generations.profiles === resourceRequests.current.profiles) setModelProfiles(results[2].value)
    const resources = [
      { resource: 'projects' as const, label: '项目', generation: generations.projects },
      { resource: 'conversations' as const, label: '对话', generation: generations.conversations },
      { resource: 'profiles' as const, label: '模型配置', generation: generations.profiles },
    ]
    const errors = results.flatMap((result, index) => (
      result.status === 'rejected' && resources[index].generation === resourceRequests.current[resources[index].resource]
        ? [{
            resource: resources[index].resource,
            message: `${resources[index].label}加载失败：${result.reason instanceof Error ? result.reason.message : String(result.reason)}`,
          }]
        : []
    ))
    setApplicationDataLoadState(errors.length ? { status: 'error', errors } : { status: 'ready' })
  }, [])

  useEffect(() => { void api<AuthUser>('/auth/me').then(setUser).catch(() => setUser(null)) }, [])
  useEffect(() => {
    if (!user || user.must_change_password) return
    void refreshApplicationData()
    const refreshHealth = () => {
      void api<Health>('/health').then(setHealth).catch(() => setHealth(null))
      void refreshKnowledgeBases().catch(() => undefined)
      void refreshConversations().catch(() => undefined)
    }
    refreshHealth()
    const timer = window.setInterval(refreshHealth, 5_000)
    return () => window.clearInterval(timer)
  }, [refreshApplicationData, refreshConversations, refreshKnowledgeBases, user])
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
  const logout = async () => {
    await api('/auth/logout', { method: 'POST' })
    setUser(null)
    setKnowledgeBases([])
    setKnowledgeBasesLoadState({ status: 'loading' })
    setProjects([])
    setConversations([])
    setModelProfiles([])
    applicationDataRequest.current += 1
    resourceRequests.current.knowledgeBases += 1
    resourceRequests.current.projects += 1
    resourceRequests.current.conversations += 1
    resourceRequests.current.profiles += 1
    setApplicationDataLoadState({ status: 'loading' })
  }

  return (
    <AppContext.Provider value={{ knowledgeBases, knowledgeBasesLoadState, refreshKnowledgeBases, upsertKnowledgeBase, removeKnowledgeBase, projects, refreshProjects, upsertProject, removeProject, conversations, refreshConversations, upsertConversation, removeConversation, modelProfiles, refreshModelProfiles, applicationDataLoadState, refreshApplicationData, health, user, logout }}>
      <div className={`app-shell ${sidebarCollapsed ? 'sidebar-collapsed' : ''} ${sidebarOpen ? 'mobile-sidebar-open' : ''}`}>
        <button ref={mobileSidebarButton} className="mobile-sidebar-button" aria-label="打开导航" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)}><Menu size={20} /></button>
        <button className="sidebar-backdrop" aria-label="关闭导航" onClick={() => { setSidebarOpen(false); mobileSidebarButton.current?.focus() }} />
        <ProjectSidebar collapsed={sidebarCollapsed} onCollapsed={setSidebarCollapsed} />
        <main className="main-content">
          <Routes>
            <Route path="/" element={<Navigate replace to="/knowledge-bases" />} />
            <Route path="/knowledge-bases" element={<KnowledgeHomePage knowledgeBases={knowledgeBases} loadState={knowledgeBasesLoadState} upsertKnowledgeBase={upsertKnowledgeBase} removeKnowledgeBase={removeKnowledgeBase} health={health} />} />
            <Route path="/knowledge-bases/:kbId" element={<KnowledgeBasePage />}>
              <Route index element={<Navigate replace to="documents" />} />
              <Route path="documents" element={<KnowledgeDocumentsPage />} />
              <Route path="retrieval" element={<RetrievalPage />} />
              <Route path="evaluations" element={<EvaluationPage />} />
            </Route>
            <Route path="/projects/archived" element={<ArchivedProjectsPage activeProjects={projects} onProjectsChanged={() => Promise.all([refreshProjects(), refreshConversations()]).then(() => undefined)} />} />
            <Route path="/projects/:projectId/chat" element={<ProjectChatPage />} />
            <Route path="/projects/:projectId/chat/:conversationId" element={<ProjectChatPage />} />
            <Route path="/settings" element={<ModelSettingsPage profiles={modelProfiles} refreshModelProfiles={refreshModelProfiles} health={health} />} />
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </main>
        {applicationDataLoadState.status === 'error' && (
          <div className="app-data-error" role="alert">
            <span>{applicationDataLoadState.errors.map((error) => error.message).join('；')}</span>
            <button type="button" onClick={() => void refreshApplicationData()}>重新加载</button>
          </div>
        )}
      </div>
    </AppContext.Provider>
  )
}

function NotFoundPage() {
  return <div className="blank-canvas full-page"><h3>页面不存在</h3><p>该地址无对应功能，可能来自旧书签。</p><Link className="button-link primary" to="/knowledge-bases">返回知识库</Link></div>
}

export default App
