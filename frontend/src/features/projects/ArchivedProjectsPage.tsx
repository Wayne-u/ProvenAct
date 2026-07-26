import { ArchiveRestore, FolderArchive, LoaderCircle, MessageSquareText, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { ErrorNote, Modal, PageHeader } from '../../app/AppPrimitives'
import { api } from '../../shared/api'
import type { Conversation, Project } from '../../shared/types'

export interface ArchivedProjectsPageProps {
  activeProjects: Project[]
  onProjectsChanged: () => void | Promise<void>
}

export function ArchivedProjectsPage({ activeProjects, onProjectsChanged }: ArchivedProjectsPageProps) {
  const location = useLocation()
  const [projects, setProjects] = useState<Project[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState('')
  const [error, setError] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null)
  const [deleteConversationTarget, setDeleteConversationTarget] = useState<Conversation | null>(null)

  useEffect(() => {
    let active = true
    Promise.all([
      api<Project[]>('/projects?archived=true'),
      api<Conversation[]>('/conversations?archived=true'),
    ])
      .then(([projectItems, conversationItems]) => {
        if (!active) return
        setProjects(projectItems)
        setConversations(conversationItems)
      })
      .catch((reason: Error) => { if (active) setError(reason.message) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [location.key])

  const refreshAfterMutation = async (successMessage: string) => {
    try {
      await onProjectsChanged()
    } catch (reason) {
      setError(`${successMessage}，但列表刷新失败：${(reason as Error).message}`)
    }
  }

  const restore = async (project: Project) => {
    if (busyAction) return
    const action = `restore:${project.id}`
    setBusyAction(action)
    setError('')
    try {
      await api<Project>(`/projects/${project.id}/restore`, { method: 'POST' })
      setProjects((current) => current.filter((item) => item.id !== project.id))
      await refreshAfterMutation('项目已恢复')
      setConversations(await api<Conversation[]>('/conversations?archived=true'))
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusyAction('')
    }
  }

  const restoreConversation = async (conversation: Conversation) => {
    if (busyAction) return
    const action = `restore-conversation:${conversation.id}`
    setBusyAction(action)
    setError('')
    try {
      await api<Conversation>(`/conversations/${conversation.id}/restore`, { method: 'POST' })
      setConversations((current) => current.filter((item) => item.id !== conversation.id))
      await refreshAfterMutation('会话已恢复')
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusyAction('')
    }
  }

  const remove = async () => {
    if (!deleteTarget || busyAction) return
    const target = deleteTarget
    const action = `delete:${target.id}`
    setBusyAction(action)
    setError('')
    try {
      await api<void>(`/projects/${target.id}`, { method: 'DELETE' })
      setProjects((current) => current.filter((item) => item.id !== target.id))
      setDeleteTarget(null)
      await refreshAfterMutation('项目已永久删除')
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusyAction('')
    }
  }

  const removeConversation = async () => {
    if (!deleteConversationTarget || busyAction) return
    const target = deleteConversationTarget
    const action = `delete-conversation:${target.id}`
    setBusyAction(action)
    setError('')
    try {
      await api<void>(`/conversations/${target.id}`, { method: 'DELETE' })
      setConversations((current) => current.filter((item) => item.id !== target.id))
      setDeleteConversationTarget(null)
      await refreshAfterMutation('会话已永久删除')
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusyAction('')
    }
  }

  return (
    <div className="page">
      <PageHeader
        eyebrow="ARCHIVE"
        title="归档"
        description="查看和恢复归档会话；归档项目还可以永久删除，但不会删除本地文件夹。"
      />
      {error && !deleteTarget && !deleteConversationTarget && <ErrorNote>{error}</ErrorNote>}
      {loading ? (
        <div className="blank-canvas compact"><LoaderCircle className="spin" /><p>正在加载归档内容…</p></div>
      ) : error && !projects.length && !conversations.length ? null : (
        <div className="archive-sections">
          <section className="archive-section" aria-labelledby="archived-conversations-title">
            <div className="archive-section-head">
              <h2 id="archived-conversations-title">归档会话</h2>
              <span>{conversations.length}</span>
            </div>
            {conversations.length ? (
              <div className="profile-list" aria-label="归档会话列表">
                {conversations.map((conversation) => {
                  const restoring = busyAction === `restore-conversation:${conversation.id}`
                  const projectName = activeProjects.find((item) => item.id === conversation.project_id)?.name || '未知项目'
                  return (
                    <article className="profile-card" key={conversation.id}>
                      <span className="profile-icon"><MessageSquareText size={18} /></span>
                      <div className="profile-details">
                        <strong>{conversation.title}</strong><em>{projectName}</em>
                        <small>{conversation.archived_at ? `归档于 ${new Date(conversation.archived_at).toLocaleString()}` : '已归档'}</small>
                      </div>
                      <div className="profile-actions">
                        <button type="button" disabled={Boolean(busyAction)} onClick={() => void restoreConversation(conversation)}>
                          {restoring ? <LoaderCircle className="spin" size={14} /> : <ArchiveRestore size={14} />}
                          {restoring ? '正在恢复…' : '恢复'}
                        </button>
                        <button className="danger" type="button" disabled={Boolean(busyAction)} onClick={() => { setError(''); setDeleteConversationTarget(conversation) }}>
                          <Trash2 size={14} />永久删除
                        </button>
                      </div>
                    </article>
                  )
                })}
              </div>
            ) : <p className="archive-empty">没有归档会话。</p>}
          </section>
          <section className="archive-section" aria-labelledby="archived-projects-title">
            <div className="archive-section-head">
              <h2 id="archived-projects-title">归档项目</h2>
              <span>{projects.length}</span>
            </div>
            {projects.length ? (
              <div className="archived-project-list profile-list" aria-label="归档项目列表">
                {projects.map((project) => {
                  const restoring = busyAction === `restore:${project.id}`
                  return (
                    <article className="archived-project-card profile-card" key={project.id}>
                      <span className="archived-project-icon profile-icon"><FolderArchive size={19} /></span>
                      <div className="archived-project-details profile-details">
                        <strong>{project.name}</strong><em>已归档</em>
                        <p title={project.root_path}>{project.root_path}</p>
                        <small>{project.archived_at ? `归档于 ${new Date(project.archived_at).toLocaleString()}` : '已归档'}</small>
                      </div>
                      <div className="archived-project-actions profile-actions">
                        <button type="button" disabled={Boolean(busyAction)} onClick={() => void restore(project)}>
                          {restoring ? <LoaderCircle className="spin" size={14} /> : <ArchiveRestore size={14} />}
                          {restoring ? '正在恢复…' : '恢复'}
                        </button>
                        <button className="danger" type="button" disabled={Boolean(busyAction)} onClick={() => { setError(''); setDeleteTarget(project) }}>
                          <Trash2 size={14} />永久删除
                        </button>
                      </div>
                    </article>
                  )
                })}
              </div>
            ) : <p className="archive-empty">没有归档项目。</p>}
          </section>
        </div>
      )}
      {deleteTarget && (
        <Modal title="永久删除项目" onClose={() => { if (!busyAction) setDeleteTarget(null) }}>
          <p>将永久删除“{deleteTarget.name}”的聊天、记忆和运行产物。此操作不可撤销，但不会删除本地项目文件夹。</p>
          <p><strong>{deleteTarget.root_path}</strong></p>
          {error && <ErrorNote>{error}</ErrorNote>}
          <div className="button-row">
            <button type="button" disabled={Boolean(busyAction)} onClick={() => setDeleteTarget(null)}>取消</button>
            <button className="danger" type="button" disabled={Boolean(busyAction)} onClick={() => void remove()}>
              {busyAction === `delete:${deleteTarget.id}` ? '正在删除…' : '确认永久删除'}
            </button>
          </div>
        </Modal>
      )}
      {deleteConversationTarget && (
        <Modal title="永久删除会话" onClose={() => { if (!busyAction) setDeleteConversationTarget(null) }}>
          <p>将永久删除“{deleteConversationTarget.title}”的聊天、记忆和运行产物。此操作不可撤销。</p>
          {error && <ErrorNote>{error}</ErrorNote>}
          <div className="button-row">
            <button type="button" disabled={Boolean(busyAction)} onClick={() => setDeleteConversationTarget(null)}>取消</button>
            <button className="danger" type="button" disabled={Boolean(busyAction)} onClick={() => void removeConversation()}>
              {busyAction === `delete-conversation:${deleteConversationTarget.id}` ? '正在删除…' : '确认永久删除'}
            </button>
          </div>
        </Modal>
      )}
    </div>
  )
}
