import {
  Archive,
  Database,
  Folder,
  FolderOpen,
  Gauge,
  LoaderCircle,
  LogOut,
  MessageSquareText,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Plus,
  Search,
  Settings,
  SquarePen,
  Sparkles,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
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
    projects, refreshProjects, upsertProject, removeProject, conversations, upsertConversation, removeConversation,
    applicationDataLoadState, refreshApplicationData, health, user, logout,
  } = useApp()
  const [expandedProjects, setExpandedProjects] = useState<string[]>(storedExpandedProjects)
  const [showAll, setShowAll] = useState<string[]>([])
  const [searching, setSearching] = useState(false)
  const [query, setQuery] = useState('')
  const [renameItem, setRenameItem] = useState<Conversation | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [archiveConversationItem, setArchiveConversationItem] = useState<Conversation | null>(null)
  const [archiveProjectItem, setArchiveProjectItem] = useState<Project | null>(null)
  const [projectMenu, setProjectMenu] = useState<{ id: string; left: number; top: number } | null>(null)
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
    { to: '/projects/archived', label: '归档', icon: Archive },
    { to: '/settings', label: '供应商设置', icon: Settings },
  ]

  useEffect(() => {
    if (!activeProjectId) return
    setExpandedProjects((current) => current.includes(activeProjectId) ? current : [...current, activeProjectId])
  }, [activeProjectId])
  useEffect(() => { localStorage.setItem('layout.expandedProjects', JSON.stringify(expandedProjects)) }, [expandedProjects])
  useEffect(() => { if (searching) searchInput.current?.focus() }, [searching])
  useEffect(() => { setSearching(false); setQuery(''); setProjectMenu(null) }, [location.pathname])
  useEffect(() => {
    if (!projectMenu) return
    const close = (event: PointerEvent) => {
      if (!(event.target as Element).closest(`[data-project-menu="${projectMenu.id}"]`)) {
        setProjectMenu(null)
      }
    }
    const closeOnLayoutChange = () => setProjectMenu(null)
    document.addEventListener('pointerdown', close)
    window.addEventListener('resize', closeOnLayoutChange)
    document.addEventListener('scroll', closeOnLayoutChange, true)
    return () => {
      document.removeEventListener('pointerdown', close)
      window.removeEventListener('resize', closeOnLayoutChange)
      document.removeEventListener('scroll', closeOnLayoutChange, true)
    }
  }, [projectMenu])

  const normalizedQuery = query.trim().toLocaleLowerCase()
  const visibleProjects = projects.filter((project) => {
    if (!normalizedQuery) return true
    return project.name.toLocaleLowerCase().includes(normalizedQuery)
      || conversations.some((item) => item.project_id === project.id && item.title.toLocaleLowerCase().includes(normalizedQuery))
  })
  const toggleProject = (projectId: string) => {
    setExpandedProjects((current) => current.includes(projectId) ? current.filter((id) => id !== projectId) : [...current, projectId])
  }
  const toggleProjectMenu = (projectId: string, anchor: HTMLButtonElement) => {
    if (projectMenu?.id === projectId) {
      setProjectMenu(null)
      return
    }
    const rect = anchor.getBoundingClientRect()
    const width = 176
    const height = 80
    const margin = 8
    const top = window.innerHeight - rect.bottom >= height + margin
      ? rect.bottom + 4
      : rect.top - height - 4
    setProjectMenu({
      id: projectId,
      left: Math.min(Math.max(rect.right - width, margin), window.innerWidth - width - margin),
      top: Math.min(Math.max(top, margin), window.innerHeight - height - margin),
    })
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
  const archiveConversation = async () => {
    if (!archiveConversationItem) return
    await performAction('archive-conversation', async () => {
      await api(`/conversations/${archiveConversationItem.id}/archive`, { method: 'POST' })
      removeConversation(archiveConversationItem.id)
      navigate('/projects/archived', { replace: true })
      setArchiveConversationItem(null)
    })
  }
  const archiveProject = async () => {
    if (!archiveProjectItem) return
    await performAction('archive-project', async () => {
      await api(`/projects/${archiveProjectItem.id}/archive`, { method: 'POST' })
      removeProject(archiveProjectItem.id)
      navigate('/projects/archived', { replace: true })
      setArchiveProjectItem(null)
    })
  }
  const revealProject = (project: Project) => performAction(`reveal:${project.id}`, async () => {
    await api(`/projects/${project.id}/reveal`, { method: 'POST' })
    setProjectMenu(null)
  })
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
  const logoutAccount = () => performAction('logout', logout)

  return (
    <aside className="sidebar" aria-label="全局导航">
      <div className="sidebar-header">
        <Link className="brand" to="/knowledge-bases" title="Local Agent"><span className="brand-mark"><Sparkles size={18} /></span><span><strong>Local Agent</strong><small>Workspace first</small></span></Link>
        <button className="sidebar-icon-button sidebar-collapse" aria-label={collapsed ? '展开侧栏' : '折叠侧栏'} onClick={() => onCollapsed(!collapsed)}>{collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button>
      </div>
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
                <button className="project-link" type="button" aria-label={`${expanded ? '收起' : '展开'} ${project.name}`} aria-expanded={expanded} title={project.root_path} onClick={() => toggleProject(project.id)}><Folder size={16} /><span>{project.name}</span></button>
                <div className="project-row-actions" data-project-menu={project.id}>
                  <button type="button" aria-label={`${project.name} 项目操作`} aria-expanded={projectMenu?.id === project.id} onClick={(event) => toggleProjectMenu(project.id, event.currentTarget)}><MoreHorizontal size={14} /></button>
                  <button type="button" aria-label={`在 ${project.name} 新建任务`} onClick={() => navigate(`/projects/${project.id}/chat`)}><SquarePen size={14} /></button>
                  {projectMenu?.id === project.id && createPortal(<div className="project-row-menu" data-project-menu={project.id} style={{ left: projectMenu.left, top: projectMenu.top }}>
                    <button type="button" onClick={() => { setProjectMenu(null); setArchiveProjectItem(project) }}><Archive size={14} />归档项目</button>
                    <button type="button" onClick={() => void revealProject(project)}><FolderOpen size={14} />在资源管理器打开</button>
                  </div>, document.body)}
                </div>
              </div>
              {expanded && <div className="conversation-tree">
                {visible.map((item) => <div className={`conversation-row ${activeConversationId === item.id ? 'active' : ''}`} key={item.id}>
                  <NavLink to={`/projects/${project.id}/chat/${item.id}`} title={item.title}>{item.active_run_status ? <LoaderCircle className="spin conversation-run-icon" aria-label="正在运行" size={13} /> : <MessageSquareText size={13} />}<span>{item.title}</span></NavLink>
                  <div className="conversation-actions"><button disabled={Boolean(busyAction)} title="重命名" aria-label={`重命名 ${item.title}`} onClick={() => { setError(''); setRenameItem(item); setRenameTitle(item.title) }}><Pencil size={11} /></button><button disabled={Boolean(busyAction)} title="归档" aria-label={`归档 ${item.title}`} onClick={() => { setError(''); setArchiveConversationItem(item) }}><Archive size={11} /></button></div>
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
      {error && !renameItem && !archiveConversationItem && !archiveProjectItem && <div className="sidebar-error"><span>{error}</span><button aria-label="关闭错误提示" onClick={() => setError('')}><X size={13} /></button></div>}
      {renameItem && <TextInputDialog title="重命名会话" value={renameTitle} busy={busyAction === 'rename'} error={error} onChange={setRenameTitle} onClose={() => setRenameItem(null)} onConfirm={() => void renameConversation()} />}
      {archiveConversationItem && <ConfirmDialog title="归档会话" description={`归档“${archiveConversationItem.title}”后将从当前项目列表中隐藏，但聊天记录仍会保留。`} confirmLabel="确认归档" busy={busyAction === 'archive-conversation'} error={error} onClose={() => { if (!busyAction) setArchiveConversationItem(null) }} onConfirm={() => void archiveConversation()} />}
      {archiveProjectItem && <ConfirmDialog title="归档项目" description={`归档“${archiveProjectItem.name}”后将暂时隐藏其聊天，但不会修改本地文件。`} confirmLabel="确认归档" busy={busyAction === 'archive-project'} error={error} onClose={() => { if (!busyAction) setArchiveProjectItem(null) }} onConfirm={() => void archiveProject()} />}
      {creatingProject && <ProjectDirectoryPicker onClose={() => setCreatingProject(false)} onSelect={createProject} />}
    </aside>
  )
}
