import { ArchiveRestore, FolderArchive, LoaderCircle, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { ErrorNote, Modal, PageHeader } from '../../app/AppPrimitives'
import { api } from '../../shared/api'
import type { Project } from '../../shared/types'

export interface ArchivedProjectsPageProps {
  onProjectsChanged: () => void | Promise<void>
}

export function ArchivedProjectsPage({ onProjectsChanged }: ArchivedProjectsPageProps) {
  const location = useLocation()
  const [projects, setProjects] = useState<Project[]>([])
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState('')
  const [error, setError] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null)

  useEffect(() => {
    let active = true
    api<Project[]>('/projects?archived=true')
      .then((items) => { if (active) setProjects(items) })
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

  return (
    <div className="page">
      <PageHeader
        eyebrow="ARCHIVED PROJECTS"
        title="归档项目"
        description="恢复仍需使用的项目，或永久删除已归档项目的聊天和运行记录。项目文件夹不会被删除。"
      />
      {error && !deleteTarget && <ErrorNote>{error}</ErrorNote>}
      {loading ? (
        <div className="blank-canvas compact"><LoaderCircle className="spin" /><p>正在加载归档项目…</p></div>
      ) : error && !projects.length ? null : projects.length ? (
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
      ) : (
        <div className="blank-canvas compact"><FolderArchive size={32} /><h3>没有归档项目</h3><p>归档的项目会显示在这里。</p></div>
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
    </div>
  )
}
