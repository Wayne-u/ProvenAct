import { Database, Globe2, Search, Sparkles, SquareTerminal } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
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

  return <section className="skill-settings">
    <div className="skill-list-column">
      <label className="skill-search"><Search size={14} /><input aria-label="搜索 Skill" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索 Skill" /></label>
      <div className="skill-filters">{(['all', 'enabled', 'disabled', 'invalid'] as Filter[]).map((value) => <button type="button" aria-pressed={filter === value} key={value} onClick={() => setFilter(value)}>{{ all: '全部', enabled: '启用', disabled: '禁用', invalid: '无效' }[value]}</button>)}</div>
      <div className="skill-list">{filtered.map((skill) => <button type="button" className={skill.name === selected ? 'selected' : ''} key={skill.name} onClick={() => setSelected(skill.name)}>
        <span><strong>{skill.name}</strong><small>{skill.description || skill.errors[0]}</small></span>
        <span className={`skill-state ${skill.valid ? skill.enabled ? 'enabled' : 'disabled' : 'invalid'}`}>{skill.valid ? skill.enabled ? '启用' : '禁用' : '无效'}</span>
      </button>)}{!filtered.length && <p>没有符合条件的 Skill。</p>}</div>
    </div>
    <div className="skill-detail">
      {detail ? <>
        <header><div><h3>{detail.name}</h3><p>{detail.description}</p></div><button className="neutral-switch" type="button" role="switch" aria-label={`${detail.enabled ? '禁用' : '启用'} ${detail.name}`} aria-checked={detail.enabled} disabled={Boolean(busy) || !detail.valid} onClick={() => void toggle(detail)}><span /></button></header>
        <dl><div><dt>来源</dt><dd>{skillSourceLabels[detail.source]}</dd></div><div><dt>路径</dt><dd>{detail.relative_path}</dd></div>{detail.version && <div><dt>版本</dt><dd>{detail.version}</dd></div>}<div><dt>SHA</dt><dd>{detail.sha256.slice(0, 12)}</dd></div><div><dt>工具</dt><dd>{detail.allowed_tools.join('、') || '当前运行工具'}</dd></div></dl>
        {detail.errors.map((message) => <p className="tool-error" key={message}>{message}</p>)}
        <div className="skill-content"><MarkdownContent enabled text={detail.content} /></div>
      </> : <p className="dialog-description">选择一个 Skill 查看内容。</p>}
      {error && <p className="tool-error" role="alert">{error}</p>}
    </div>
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
