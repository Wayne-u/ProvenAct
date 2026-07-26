import {
  Archive,
  ChevronRight,
  Database,
  Folder,
  Gauge,
  LogOut,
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
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, useLocation, useMatch, useNavigate } from 'react-router-dom'
import { ConfirmDialog, TextInputDialog } from '../shared/Dialog'
import { api } from '../shared/api'
import type { Conversation, Project } from '../shared/types'
import { useApp } from './AppContext'
import { ProjectDirectoryPicker } from '../features/projects/ProjectDirectoryPicker'

function storedExpandedProjects() {
  try {
    const value = JSON.parse(localStorage.getItem('layout.expandedProjects') || '[]')
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
  } catch { return [] }
}

export function ProjectSidebar({ collapsed, onCollapsed }: {
  collapsed: boolean
  onCollapsed: (value: boolean) => void
}) {
  const {
    projects, refreshProjects, upsertProject, conversations, upsertConversation, removeConversation,
    applicationDataLoadState, refreshApplicationData, health, user, logout,
  } = useApp()
  const [expandedProjects, setExpandedProjects] = useState<string[]>(storedExpandedProjects)
  const [showAll, setShowAll] = useState<string[]>([])
  const [searching, setSearching] = useState(false)
  const [query, setQuery] = useState('')
  const [renameItem, setRenameItem] = useState<Conversation | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [deleteItem, setDeleteItem] = useState<Conversation | null>(null)
  const [creatingProject, setCreatingProject] = useState(false)
  const [busyAction, setBusyAction] = useState('')
  const [error, setError] = useState('')
  const searchInput = useRef<HTMLInputElement>(null)
  const actionLock = useRef('')
  const navigate = useNavigate()
  const location = useLocation()
  const chatMatch = useMatch('/projects/:projectId/chat/:conversationId?')
  const activeProjectId = chatMatch?.params.projectId
  const activeConversationId = chatMatch?.params.conversationId
  const projectLoadFailed = applicationDataLoadState.status === 'error'
    && applicationDataLoadState.errors.some((item) => item.resource === 'projects')
  const projectsUnavailable = !projects.length && (applicationDataLoadState.status === 'loading' || projectLoadFailed)
  const navigation = [
    { to: '/knowledge-bases', label: '知识库', icon: Database },
    { to: '/projects/archived', label: '归档项目', icon: Archive },
    { to: '/settings', label: '供应商设置', icon: Settings },
  ]

  useEffect(() => {
    if (!activeProjectId) return
    setExpandedProjects((current) => current.includes(activeProjectId) ? current : [...current, activeProjectId])
  }, [activeProjectId])
  useEffect(() => { localStorage.setItem('layout.expandedProjects', JSON.stringify(expandedProjects)) }, [expandedProjects])
  useEffect(() => { if (searching) searchInput.current?.focus() }, [searching])
  useEffect(() => { setSearching(false); setQuery('') }, [location.pathname])

  const normalizedQuery = query.trim().toLocaleLowerCase()
  const visibleProjects = projects.filter((project) => {
    if (!normalizedQuery) return true
    return project.name.toLocaleLowerCase().includes(normalizedQuery)
      || conversations.some((item) => item.project_id === project.id && item.title.toLocaleLowerCase().includes(normalizedQuery))
  })
  const toggleProject = (projectId: string) => {
    setExpandedProjects((current) => current.includes(projectId) ? current.filter((id) => id !== projectId) : [...current, projectId])
  }
  const performAction = async (key: string, action: () => Promise<void>) => {
    if (actionLock.current) return
    actionLock.current = key
    setBusyAction(key)
    setError('')
    try { await action() }
    catch (reason) { setError((reason as Error).message) }
    finally { actionLock.current = ''; setBusyAction('') }
  }
  const renameConversation = async () => {
    if (!renameItem || !renameTitle.trim()) return
    await performAction('rename', async () => {
      const updated = await api<Conversation>(`/conversations/${renameItem.id}`, { method: 'PATCH', body: JSON.stringify({ title: renameTitle.trim() }) })
      upsertConversation(updated); setRenameItem(null)
    })
  }
  const deleteConversation = async () => {
    if (!deleteItem) return
    await performAction('delete', async () => {
      await api(`/conversations/${deleteItem.id}`, { method: 'DELETE' })
      removeConversation(deleteItem.id)
      if (deleteItem.id === activeConversationId) navigate(`/projects/${deleteItem.project_id}/chat`, { replace: true })
      setDeleteItem(null)
    })
  }
  const createProject = async (rootPath: string) => {
    const created = await api<Project>('/projects', { method: 'POST', body: JSON.stringify({ root_path: rootPath }) })
    upsertProject(created)
    setCreatingProject(false)
    navigate(`/projects/${created.id}/chat`)
    try {
      await refreshProjects()
    } catch (reason) {
      setError(`项目已创建，但列表刷新失败：${(reason as Error).message}`)
    }
  }
  const newTask = () => {
    if (projectsUnavailable) return
    const target = projects.find((item) => item.id === activeProjectId) || projects[0]
    if (target) navigate(`/projects/${target.id}/chat`)
    else setCreatingProject(true)
  }
  const logoutAccount = () => performAction('logout', logout)

  return (
    <aside className="sidebar" aria-label="全局导航">
      <div className="sidebar-header">
        <Link className="brand" to="/knowledge-bases" title="Local Agent"><span className="brand-mark"><Sparkles size={18} /></span><span><strong>Local Agent</strong><small>Workspace first</small></span></Link>
        <button className="sidebar-icon-button sidebar-collapse" aria-label={collapsed ? '展开侧栏' : '折叠侧栏'} onClick={() => onCollapsed(!collapsed)}>{collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button>
      </div>
      <button className="sidebar-search-button sidebar-new-task" disabled={projectsUnavailable} onClick={newTask}><MessageSquarePlus size={18} /><span>新建任务</span></button>
      <button className="sidebar-search-button" aria-label="搜索项目和对话" onClick={() => { if (collapsed) onCollapsed(false); setSearching(true) }}><Search size={18} /><span>搜索</span></button>
      {searching && <div className="sidebar-search"><Search size={15} /><input ref={searchInput} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索项目或对话" /><button aria-label="关闭搜索" onClick={() => { setSearching(false); setQuery('') }}><X size={14} /></button></div>}
      <nav className="primary-nav">
        {navigation.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to}><Icon size={18} /><span>{label}</span></NavLink>)}
      </nav>
      <div className="sidebar-section project-section">
        <div className="sidebar-label"><span>项目</span><button type="button" aria-label="添加项目" disabled={projectsUnavailable} onClick={() => setCreatingProject(true)}><Plus size={12} /></button></div>
        <div className="project-list">
          {visibleProjects.map((project) => {
            const projectConversations = conversations.filter((item) => item.project_id === project.id)
            const projectMatches = project.name.toLocaleLowerCase().includes(normalizedQuery)
            const filtered = normalizedQuery && !projectMatches
              ? projectConversations.filter((item) => item.title.toLocaleLowerCase().includes(normalizedQuery))
              : projectConversations
            const expanded = expandedProjects.includes(project.id) || Boolean(normalizedQuery)
            const expandedAll = showAll.includes(project.id) || Boolean(normalizedQuery)
            const visible = expandedAll ? filtered : filtered.slice(0, 5)
            return <div className={`project-item ${activeProjectId === project.id && !activeConversationId ? 'active' : ''}`} key={project.id}>
              <div className="project-row">
                <button className="project-toggle" aria-label={`${expanded ? '收起' : '展开'} ${project.name}`} aria-expanded={expanded} onClick={() => toggleProject(project.id)}><ChevronRight size={14} /></button>
                <Link className="project-link" to={`/projects/${project.id}/chat`} title={project.root_path}><Folder size={16} /><span>{project.name}</span></Link>
              </div>
              {expanded && <div className="conversation-tree">
                <NavLink className="start-chat-link" end to={`/projects/${project.id}/chat`}><MessageSquarePlus size={14} /><span>新建任务</span></NavLink>
                {visible.map((item) => <div className={`conversation-row ${activeConversationId === item.id ? 'active' : ''}`} key={item.id}>
                  <NavLink to={`/projects/${project.id}/chat/${item.id}`} title={item.title}><MessageSquareText size={13} /><span>{item.title}</span></NavLink>
                  <div className="conversation-actions"><button disabled={Boolean(busyAction)} title="重命名" aria-label={`重命名 ${item.title}`} onClick={() => { setError(''); setRenameItem(item); setRenameTitle(item.title) }}><Pencil size={11} /></button><button disabled={Boolean(busyAction)} title="删除" aria-label={`删除 ${item.title}`} onClick={() => { setError(''); setDeleteItem(item) }}><Trash2 size={11} /></button></div>
                </div>)}
                {!filtered.length && <span className="conversation-empty">暂无对话</span>}
                {!normalizedQuery && filtered.length > 5 && <button className="show-conversations" onClick={() => setShowAll((current) => current.includes(project.id) ? current.filter((id) => id !== project.id) : [...current, project.id])}>{expandedAll ? '收起' : `展开显示（${filtered.length}）`}</button>}
              </div>}
            </div>
          })}
          {!projects.length && applicationDataLoadState.status === 'loading' && <span className="conversation-empty">正在读取项目…</span>}
          {!projects.length && projectLoadFailed && <button className="empty-project-action" type="button" onClick={() => void refreshApplicationData()}><Gauge size={15} />重新加载项目</button>}
          {!projects.length && applicationDataLoadState.status !== 'loading' && !projectLoadFailed && <button className="empty-project-action" type="button" onClick={() => setCreatingProject(true)}><Gauge size={15} />选择文件夹创建项目</button>}
          {!!projects.length && !visibleProjects.length && <p className="empty-small">没有匹配结果</p>}
        </div>
      </div>
      <div className="system-status"><span className={`status-light ${health?.status === 'ok' ? 'online' : ''}`} /><div><strong>{health?.status === 'ok' ? '后端已连接' : '后端未连接'}</strong><small>{health?.status === 'ok' ? '服务运行正常' : '无法访问后端服务'}</small></div></div>
      <div className="sidebar-account"><span className="account-avatar">{user.username.slice(0, 1).toUpperCase()}</span><span className="account-name" title={user.username}>{user.username}</span><button disabled={Boolean(busyAction)} title={`退出 ${user.username}`} aria-label={`退出 ${user.username}`} onClick={() => void logoutAccount()}><LogOut size={15} /></button></div>
      {error && !renameItem && !deleteItem && <div className="sidebar-error"><span>{error}</span><button aria-label="关闭错误提示" onClick={() => setError('')}><X size={13} /></button></div>}
      {renameItem && <TextInputDialog title="重命名会话" value={renameTitle} busy={busyAction === 'rename'} error={error} onChange={setRenameTitle} onClose={() => setRenameItem(null)} onConfirm={() => void renameConversation()} />}
      {deleteItem && <ConfirmDialog title="删除会话" description={`确定删除“${deleteItem.title}”及其聊天记录？`} busy={busyAction === 'delete'} error={error} onClose={() => { if (!busyAction) setDeleteItem(null) }} onConfirm={() => void deleteConversation()} />}
      {creatingProject && <ProjectDirectoryPicker onClose={() => setCreatingProject(false)} onSelect={createProject} />}
    </aside>
  )
}
