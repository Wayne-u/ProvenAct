import { FilePlus2, ListChecks, Plus, Sparkles } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { AgentMode, SkillSummary } from '../../shared/types'

export function ComposerAddMenu({
  disabled,
  agentDisabled,
  agentMode,
  onAgentMode,
  skills,
  selectedSkill,
  onSkill,
  onFiles,
}: {
  disabled: boolean
  agentDisabled: boolean
  agentMode: AgentMode
  onAgentMode: (value: AgentMode) => void
  skills: SkillSummary[]
  selectedSkill: string | null
  onSkill: (name: string) => void
  onFiles: (files: File[]) => void
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', escape)
    }
  }, [open])
  return (
    <div className="composer-add" ref={root}>
      <button type="button" className="composer-icon-button" aria-label="添加" aria-expanded={open} disabled={disabled} onClick={() => setOpen((value) => !value)}>
        <Plus size={20} />
      </button>
      <input
        ref={input}
        hidden
        type="file"
        multiple
        onChange={(event) => {
          onFiles(Array.from(event.target.files || []))
          event.target.value = ''
          setOpen(false)
        }}
      />
      {open && (
        <div className="composer-add-popover">
          <button type="button" onClick={() => input.current?.click()}><FilePlus2 size={17} /><span><strong>添加文件</strong><small>选择一个或多个文件</small></span></button>
          <button
            type="button"
            disabled={agentDisabled}
            className={agentMode === 'plan' ? 'active' : ''}
            onClick={() => { onAgentMode(agentMode === 'plan' ? 'default' : 'plan'); setOpen(false) }}
          >
            <ListChecks size={17} /><span><strong>计划模式</strong><small>{agentMode === 'plan' ? '已启用，只调查与规划' : '开启只读计划模式'}</small></span>
          </button>
          <div className="composer-add-heading">Skills</div>
          {skills.length ? skills.map((skill) => (
            <button
              type="button"
              disabled={agentDisabled}
              className={selectedSkill === skill.name ? 'active' : ''}
              key={skill.name}
              onClick={() => { onSkill(skill.name); setOpen(false) }}
            >
              <Sparkles size={17} /><span><strong>{skill.name}</strong><small>{skill.description || skill.when_to_use || '使用此 Skill 处理下一条消息'}</small></span>
            </button>
          )) : <p className="composer-add-empty">没有可手动调用的 Skill</p>}
        </div>
      )}
    </div>
  )
}
