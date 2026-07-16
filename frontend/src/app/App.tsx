import { Menu } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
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
import { AppContext, type KnowledgeBasesLoadState } from './AppContext'
import { Loading } from './AppPrimitives'
import { ProjectSidebar } from './ProjectSidebar'

function App() {
  const [user, setUser] = useState<AuthUser | null | undefined>(undefined)
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBase[]>([])
  const [knowledgeBasesLoadState, setKnowledgeBasesLoadState] = useState<KnowledgeBasesLoadState>({ status: 'loading' })
  const [projects, setProjects] = useState<Project[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [modelProfiles, setModelProfiles] = useState<ModelProfile[]>([])
  const [health, setHealth] = useState<Health | null>(null)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem('layout.sidebarCollapsed') === 'true')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const mobileSidebarButton = useRef<HTMLButtonElement>(null)
  const location = useLocation()

  const refreshKnowledgeBases = useCallback(async () => {
    try {
      setKnowledgeBases(await api<KnowledgeBase[]>('/knowledge-bases'))
      setKnowledgeBasesLoadState({ status: 'ready' })
    } catch (value) {
      setKnowledgeBasesLoadState((current) => current.status === 'ready'
        ? current
        : { status: 'error', message: (value as Error).message })
      throw value
    }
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
    void Promise.all([refreshProjects(), refreshConversations(), refreshModelProfiles()])
    const refreshHealth = () => {
      void api<Health>('/health').then(setHealth).catch(() => setHealth(null))
      void refreshKnowledgeBases().catch(() => undefined)
    }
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
  const logout = async () => {
    await api('/auth/logout', { method: 'POST' })
    setUser(null)
    setKnowledgeBases([])
    setKnowledgeBasesLoadState({ status: 'loading' })
    setProjects([])
    setConversations([])
    setModelProfiles([])
  }

  return (
    <AppContext.Provider value={{ knowledgeBases, knowledgeBasesLoadState, refreshKnowledgeBases, projects, refreshProjects, upsertProject, conversations, refreshConversations, upsertConversation, removeConversation, modelProfiles, refreshModelProfiles, health, user, logout }}>
      <div className={`app-shell ${sidebarCollapsed ? 'sidebar-collapsed' : ''} ${sidebarOpen ? 'mobile-sidebar-open' : ''}`}>
        <button ref={mobileSidebarButton} className="mobile-sidebar-button" aria-label="打开导航" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)}><Menu size={20} /></button>
        <button className="sidebar-backdrop" aria-label="关闭导航" onClick={() => { setSidebarOpen(false); mobileSidebarButton.current?.focus() }} />
        <ProjectSidebar collapsed={sidebarCollapsed} onCollapsed={setSidebarCollapsed} />
        <main className="main-content">
          <Routes>
            <Route path="/" element={<Navigate replace to="/knowledge-bases" />} />
            <Route path="/knowledge-bases" element={<KnowledgeHomePage knowledgeBases={knowledgeBases} loadState={knowledgeBasesLoadState} refreshKnowledgeBases={refreshKnowledgeBases} refreshProjects={refreshProjects} health={health} />} />
            <Route path="/knowledge-bases/:kbId" element={<KnowledgeBasePage />}>
              <Route index element={<Navigate replace to="documents" />} />
              <Route path="documents" element={<KnowledgeDocumentsPage />} />
              <Route path="retrieval" element={<RetrievalPage />} />
              <Route path="evaluations" element={<EvaluationPage />} />
            </Route>
            <Route path="/projects/archived" element={<ArchivedProjectsPage onProjectsChanged={() => Promise.all([refreshProjects(), refreshConversations()]).then(() => undefined)} />} />
            <Route path="/projects/:projectId/chat" element={<ProjectChatPage />} />
            <Route path="/projects/:projectId/chat/:conversationId" element={<ProjectChatPage />} />
            <Route path="/settings" element={<ModelSettingsPage profiles={modelProfiles} refreshModelProfiles={refreshModelProfiles} />} />
          </Routes>
        </main>
      </div>
    </AppContext.Provider>
  )
}

export default App
