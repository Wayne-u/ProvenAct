import { Database, FolderOpen, Globe2, Search, Sparkles, SquareTerminal, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import { ConfirmDialog } from '../../shared/Dialog'
import { MarkdownContent } from '../../shared/MarkdownContent'
import { api } from '../../shared/api'
import type { KnowledgeBase, Project, SkillDetail, SkillSummary } from '../../shared/types'
import { useApp } from '../../app/AppContext'
import { ShellPolicyPanel } from './ShellPolicyPanel'
import { NetworkSettingsPanel } from './NetworkSettingsPanel'

type Tab = 'skills' | 'knowledge' | 'network' | 'shell'
type Filter = 'all' | 'enabled' | 'disabled' | 'invalid'
const skillSourceLabels = { project: '项目', user: '用户', system: '内置' } as const

function KnowledgePanel({ project }: { project: Project }) {
  const { knowledgeBases, upsertProject } = useApp()
  const [selected, setSelected] = useState(project.knowledge_bases.map(({ id }) => id))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    setSelected(project.knowledge_bases.map(({ id }) => id))
  }, [project.knowledge_bases])

  const save = async () => {
    if (saving) return
    setSaving(true); setError('')
    try {
      const updated = await api<Project>(`/projects/${project.id}/knowledge-bases`, {
        method: 'PUT',
        body: JSON.stringify({ knowledge_base_ids: selected }),
      })
      upsertProject(updated)
    } catch (reason) { setError((reason as Error).message) }
    finally { setSaving(false) }
  }

  return <section className="project-settings-panel">
    <div className="project-mount-list">
      {knowledgeBases.map((knowledgeBase: KnowledgeBase) => <label key={knowledgeBase.id}>
        <input type="checkbox" disabled={saving} checked={selected.includes(knowledgeBase.id)} onChange={() => setSelected((current) => current.includes(knowledgeBase.id) ? current.filter((id) => id !== knowledgeBase.id) : [...current, knowledgeBase.id])} />
        <span><strong>{knowledgeBase.name}</strong><small>{knowledgeBase.retrieval_available ? '可检索' : knowledgeBase.retrieval_unavailable_reason || 'RAG 不可用'}</small></span>
      </label>)}
      {!knowledgeBases.length && <p>还没有可挂载的知识库。</p>}
    </div>
    {error && <p className="tool-error" role="alert">{error}</p>}
    <div className="dialog-actions"><button className="primary" disabled={saving} onClick={() => void save()}>{saving ? '正在保存…' : '保存挂载关系'}</button></div>
  </section>
}

function SkillPanel({ projectId, skills, onSkills }: {
  projectId: string
  skills: SkillSummary[]
  onSkills: (skills: SkillSummary[]) => void
}) {
  const [selected, setSelected] = useState('')
  const [detail, setDetail] = useState<SkillDetail | null>(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [removing, setRemoving] = useState<SkillSummary | null>(null)
  const selectedSha = skills.find((skill) => skill.name === selected)?.sha256 || ''
  const filtered = useMemo(() => {
    const term = query.trim().toLocaleLowerCase()
    return skills.filter((skill) => {
      if (term && !`${skill.name} ${skill.description}`.toLocaleLowerCase().includes(term)) return false
      if (filter === 'enabled') return skill.enabled && skill.valid
      if (filter === 'disabled') return !skill.enabled
      if (filter === 'invalid') return !skill.valid
      return true
    })
  }, [filter, query, skills])

  useEffect(() => {
    if (!selected || !filtered.some((skill) => skill.name === selected)) {
      setSelected(filtered[0]?.name || '')
    }
  }, [filtered, selected])
  useEffect(() => {
    if (!selected) { setDetail(null); return }
    let active = true
    setDetail(null)
    setError('')
    api<SkillDetail>(`/projects/${projectId}/skills/${selected}`)
      .then((value) => { if (active) setDetail(value) })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [projectId, selected, selectedSha])

  const toggle = async (skill: SkillSummary) => {
    if (busy || !skill.valid) return
    setBusy(skill.name); setError('')
    try {
      const updated = await api<SkillSummary>(`/projects/${projectId}/skills/${skill.name}`, {
        method: 'PUT',
        body: JSON.stringify({ enabled: !skill.enabled, expected_sha256: skill.sha256 }),
      })
      onSkills(skills.map((item) => item.name === updated.name ? updated : item))
      if (detail?.name === updated.name) setDetail({ ...detail, ...updated })
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy('') }
  }
  const remove = async () => {
    if (!removing || busy) return
    setBusy(removing.name); setError('')
    try {
      await api(`/projects/${projectId}/skills/${encodeURIComponent(removing.name)}?expected_sha256=${encodeURIComponent(removing.sha256)}`, {
        method: 'DELETE',
      })
      const updated = await api<SkillSummary[]>(`/projects/${projectId}/skills`)
      onSkills(updated)
      setDetail(null)
      setRemoving(null)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy('') }
  }
  const reveal = async (skill: SkillDetail) => {
    if (busy) return
    setBusy(skill.name); setError('')
    try {
      await api(`/projects/${projectId}/skills/${encodeURIComponent(skill.name)}/reveal`, {
        method: 'POST',
      })
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy('') }
  }

  return <section className="skill-settings">
    <div className="skill-list-column">
      <label className="skill-search"><Search size={14} /><input aria-label="搜索 Skill" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索 Skill" /></label>
      <div className="skill-filters">{(['all', 'enabled', 'disabled', 'invalid'] as Filter[]).map((value) => <button type="button" aria-pressed={filter === value} key={value} onClick={() => setFilter(value)}>{{ all: '全部', enabled: '启用', disabled: '禁用', invalid: '无效' }[value]}</button>)}</div>
      <div className="skill-list">{filtered.map((skill) => <div className={`skill-list-item ${skill.name === selected ? 'selected' : ''}`} key={skill.name}>
        <button type="button" className="skill-select" onClick={() => setSelected(skill.name)}>
          <strong>{skill.name}</strong><small>{skill.description || skill.errors[0]}</small>
        </button>
        {skill.valid
          ? <button className="toggle-switch compact" type="button" role="switch" aria-label={`在列表中${skill.enabled ? '禁用' : '启用'} ${skill.name}`} aria-checked={skill.enabled} disabled={Boolean(busy)} onClick={() => void toggle(skill)}><span /></button>
          : <span className="skill-state invalid">无效</span>}
      </div>)}{!filtered.length && <p>没有符合条件的 Skill。</p>}</div>
    </div>
    <div className="skill-detail">
      {detail ? <>
        <header><div><h3>{detail.name}</h3><p>{detail.description}</p></div><div className="skill-detail-actions"><button className="icon-button" type="button" aria-label={`在资源管理器打开 ${detail.name}`} title="在资源管理器打开" disabled={Boolean(busy)} onClick={() => void reveal(detail)}><FolderOpen size={15} /></button><button className="icon-button danger" type="button" aria-label={detail.removable ? `卸载 ${detail.name}` : `应用管理 Skill 不可卸载 ${detail.name}`} title={detail.removable ? '卸载 Skill' : '应用管理 Skill 不可卸载'} disabled={Boolean(busy) || !detail.removable} onClick={() => setRemoving(detail)}><Trash2 size={15} /></button></div></header>
        <dl><div><dt>来源</dt><dd>{skillSourceLabels[detail.source]}</dd></div><div><dt>路径</dt><dd>{detail.relative_path}</dd></div>{detail.version && <div><dt>版本</dt><dd>{detail.version}</dd></div>}<div><dt>SHA</dt><dd>{detail.sha256.slice(0, 12)}</dd></div><div><dt>工具</dt><dd>{detail.allowed_tools.join('、') || '当前运行工具'}</dd></div><div><dt>调用</dt><dd>{[detail.user_invocable && '显式', detail.model_invocable && '自动'].filter(Boolean).join('、') || '不允许'}</dd></div></dl>
        {detail.errors.map((message) => <p className="tool-error" key={message}>{message}</p>)}
        <div className="skill-content"><MarkdownContent enabled text={detail.content} /></div>
      </> : <p className="dialog-description">选择一个 Skill 查看内容。</p>}
      {error && <p className="tool-error" role="alert">{error}</p>}
    </div>
    {removing && <ConfirmDialog title={`卸载 ${removing.name}`} description={removing.source === 'user' ? '这个用户级 Skill 将从所有项目中移除；已经开始的运行继续使用原快照。' : '这个项目级 Skill 将从当前项目目录中删除；已经开始的运行继续使用原快照。'} confirmLabel="确认卸载" busy={busy === removing.name} error={error} onClose={() => { if (!busy) setRemoving(null) }} onConfirm={() => void remove()} />}
  </section>
}

export function ProjectSettingsDrawer({ project, skills, skillError, onSkills, onClose }: {
  project: Project
  skills: SkillSummary[]
  skillError: string
  onSkills: (skills: SkillSummary[]) => void
  onClose: () => void
}) {
  const [tab, setTab] = useState<Tab>('skills')
  const tabs = [
    { id: 'skills' as const, label: 'Skills', icon: Sparkles },
    { id: 'knowledge' as const, label: '知识库', icon: Database },
    { id: 'network' as const, label: '联网', icon: Globe2 },
    { id: 'shell' as const, label: 'Shell', icon: SquareTerminal },
  ]
  return <Modal className="project-settings-drawer" title="项目设置" onClose={onClose}>
    <div className="project-settings-tabs">{tabs.map((item) => <button type="button" data-tab={item.id} aria-pressed={tab === item.id} key={item.id} onClick={() => setTab(item.id)}><item.icon size={16} />{item.label}</button>)}</div>
    <div className="project-settings-content">
      {tab === 'skills' && <>
        {skillError && <p className="tool-error" role="alert">{skillError}</p>}
        <SkillPanel projectId={project.id} skills={skills} onSkills={onSkills} />
      </>}
      {tab === 'knowledge' && <KnowledgePanel project={project} />}
      {tab === 'network' && <NetworkSettingsPanel projectId={project.id} />}
      {tab === 'shell' && <ShellPolicyPanel projectId={project.id} />}
    </div>
  </Modal>
}
