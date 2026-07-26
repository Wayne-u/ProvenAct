import { Archive, Database, FolderCode, LoaderCircle, Plus, Settings } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useApp } from '../../app/AppContext'
import { ConfirmDialog } from '../../shared/Dialog'
import { api } from '../../shared/api'
import type { SkillSummary } from '../../shared/types'
import { ChatPanel } from '../chat/ChatPanel'
import { ProjectSettingsDrawer } from './ProjectSettingsDrawer'

export function ProjectChatPage() {
  const { projectId = '', conversationId } = useParams()
  const {
    projects, knowledgeBases, conversations, refreshConversations,
    upsertConversation, removeProject, modelProfiles,
    applicationDataLoadState, refreshApplicationData,
  } = useApp()
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [skills, setSkills] = useState<SkillSummary[]>([])
  const [skillError, setSkillError] = useState('')
  const skillRequest = useRef(0)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [archiveBusy, setArchiveBusy] = useState(false)
  const [archiveError, setArchiveError] = useState('')
  const navigate = useNavigate()
  const project = projects.find((item) => item.id === projectId)
  const resourceFailed = (resource: 'projects' | 'conversations') => applicationDataLoadState.status === 'error'
    && applicationDataLoadState.errors.some((item) => item.resource === resource)
  const chatProfiles = useMemo(
    () => modelProfiles.filter((item) => item.kind === 'chat' && item.is_enabled),
    [modelProfiles],
  )
  const refreshSkills = useCallback(async () => {
    const request = ++skillRequest.current
    setSkillError('')
    try {
      const value = await api<SkillSummary[]>(`/projects/${projectId}/skills`)
      if (request === skillRequest.current) setSkills(value)
    } catch (reason) {
      if (request !== skillRequest.current) return
      setSkills([])
      setSkillError(`Skill 目录加载失败：${(reason as Error).message}`)
    }
  }, [projectId])
  useEffect(() => {
    void refreshSkills()
    return () => { skillRequest.current += 1 }
  }, [refreshSkills])
  if (!project && applicationDataLoadState.status === 'loading') {
    return <div className="blank-canvas"><LoaderCircle className="spin" size={34} /><h3>正在读取项目</h3></div>
  }
  if (!project && resourceFailed('projects')) {
    return <div className="blank-canvas"><FolderCode size={34} /><h3>项目加载失败</h3><p>请重新加载项目和对话后再继续。</p><button className="primary" type="button" onClick={() => void refreshApplicationData()}>重新加载</button></div>
  }
  if (!project) return <div className="blank-canvas"><FolderCode size={34} /><h3>项目不存在或已归档</h3><p>请从侧栏选择一个可用项目。</p></div>
  const projectConversations = conversations.filter((item) => item.project_id === project.id)
  const activeConversation = projectConversations.find((item) => item.id === conversationId)
  if (conversationId && !activeConversation && applicationDataLoadState.status === 'loading') {
    return <div className="blank-canvas"><LoaderCircle className="spin" size={34} /><h3>正在读取对话</h3></div>
  }
  if (conversationId && !activeConversation && resourceFailed('conversations')) {
    return <div className="blank-canvas"><FolderCode size={34} /><h3>对话加载失败</h3><p>当前无法确认对话归属，请重新加载。</p><button className="primary" type="button" onClick={() => void refreshApplicationData()}>重新加载</button></div>
  }
  if (conversationId && !activeConversation) {
    return <div className="blank-canvas"><FolderCode size={34} /><h3>对话不属于当前项目</h3><p>请从当前项目的会话列表重新选择。</p></div>
  }
  const mountedKnowledgeBases = project.knowledge_bases.map((mounted) => ({
    mounted,
    knowledgeBase: knowledgeBases.find((item) => item.id === mounted.id),
  }))
  const archiveProject = async () => {
    if (archiveBusy) return
    setArchiveBusy(true)
    setArchiveError('')
    try {
      await api(`/projects/${project.id}/archive`, { method: 'POST' })
      removeProject(project.id)
      setArchiveOpen(false)
      navigate('/projects/archived', { replace: true })
    } catch (reason) {
      setArchiveError((reason as Error).message)
    } finally {
      setArchiveBusy(false)
    }
  }
  return (
    <div className="workspace-page">
      <div className="workspace-topbar project-topbar">
        <div><span className="kb-avatar small"><FolderCode size={16} /></span><div><strong>{activeConversation?.title || project.name}</strong><small title={project.root_path}>{project.root_path}</small></div></div>
        <div className="project-topbar-scope">
          <div className="project-mount-summary">
            {mountedKnowledgeBases.map(({ mounted, knowledgeBase }) => <span className={knowledgeBase?.retrieval_available ? '' : 'unavailable'} key={mounted.id}><Database size={12} />{mounted.name}</span>)}
            {!mountedKnowledgeBases.length && <span>未挂载知识库</span>}
          </div>
          <button className="button-link" type="button" onClick={() => { setSettingsOpen(true); void refreshSkills() }}><Settings size={15} />项目设置</button>
          <button className="button-link" type="button" onClick={() => { setArchiveError(''); setArchiveOpen(true) }}><Archive size={15} />归档项目</button>
          <Link className="button-link primary" to={`/projects/${project.id}/chat`}><Plus size={15} />新建任务</Link>
        </div>
      </div>
      <ChatPanel project={project} knowledgeBases={knowledgeBases} conversationId={conversationId} conversations={projectConversations} profiles={chatProfiles} skills={skills} refreshConversations={refreshConversations} upsertConversation={upsertConversation} />
      {settingsOpen && <ProjectSettingsDrawer project={project} skills={skills} skillError={skillError} onSkills={setSkills} onClose={() => setSettingsOpen(false)} />}
      {archiveOpen && <ConfirmDialog title="归档项目" description={`归档“${project.name}”后将暂时隐藏其聊天，但不会修改本地文件。`} confirmLabel="确认归档" busy={archiveBusy} error={archiveError} onClose={() => { if (!archiveBusy) setArchiveOpen(false) }} onConfirm={() => void archiveProject()} />}
    </div>
  )
}
