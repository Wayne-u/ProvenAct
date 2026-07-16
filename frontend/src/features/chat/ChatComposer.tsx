import { ChevronDown, Database, Folder, Search, Send } from 'lucide-react'
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from 'react'
import type { ModelProfile } from '../../shared/types'
import { CommandMenu } from './CommandMenu'
import { matchingCommands } from './commands'
import { activeMention, type MentionOption } from './mentions'
import { type ResearchPreferences } from './researchPreferences'
import { ResearchSettingsPopover } from './ResearchSettingsPopover'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'

function ComposerSelect({ label, value, options, onChange, disabled, active = false, className }: {
  label: string
  value: string
  options: { value: string; label: string }[]
  onChange: (value: string) => void
  disabled: boolean
  active?: boolean
  className: string
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const selected = options.find((option) => option.value === value)

  useEffect(() => {
    if (!open) return
    const closeOutside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    const closeOnEscape = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    document.addEventListener('pointerdown', closeOutside)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOutside)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [open])

  return (
    <div ref={root} className={`composer-select ${className}${active ? ' active' : ''}${open ? ' open' : ''}`}>
      <button type="button" className="composer-select-trigger" aria-label={label} aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen((value) => !value)} disabled={disabled || !options.length}>
        <span title={selected?.label}>{selected?.label || '未选择'}</span><ChevronDown size={13} />
      </button>
      {open && <div className="composer-select-menu" role="listbox" aria-label={`${label}选项`}>{options.map((option) => (
        <button type="button" role="option" aria-selected={option.value === value} className={option.value === value ? 'selected' : ''} key={option.value} onClick={() => { onChange(option.value); setOpen(false) }} title={option.label}>{option.label}</button>
      ))}</div>}
    </div>
  )
}

export function ChatComposer({
  input,
  onInput,
  onSubmit,
  disabled,
  profiles,
  profileId,
  onProfile,
  thinking,
  onThinking,
  mentionOptions,
  onMention,
  deepResearch,
  onDeepResearch,
  researchPreferences,
  onResearchPreferences,
  settingsOpen,
  onSettingsOpen,
  contextControl,
}: {
  input: string
  onInput: (value: string) => void
  onSubmit: (event: FormEvent) => void
  disabled: boolean
  profiles: ModelProfile[]
  profileId: string
  onProfile: (value: string) => void
  thinking: ThinkingEffort
  onThinking: (value: ThinkingEffort) => void
  mentionOptions: MentionOption[]
  onMention: (option: MentionOption) => void
  deepResearch: boolean
  onDeepResearch: (value: boolean) => void
  researchPreferences: ResearchPreferences
  onResearchPreferences: (value: ResearchPreferences) => void
  settingsOpen: boolean
  onSettingsOpen: (value: boolean) => void
  contextControl: ReactNode
}) {
  const [commandIndex, setCommandIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const commands = matchingCommands(input)
  const mentionTerm = activeMention(input)?.term
  const mentions = mentionTerm === undefined ? [] : mentionOptions
    .filter((option) => option.label.toLowerCase().includes(mentionTerm.toLowerCase()))
    .slice(0, 8)
  useEffect(() => setCommandIndex(0), [input])
  useEffect(() => setMentionIndex(0), [mentions.length])

  const selectMention = (option: MentionOption) => onMention(option)
  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (commands.length && ['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) {
      event.preventDefault()
      if (event.key === 'Enter' && input.trim().toLowerCase() === commands[commandIndex].name) {
        event.currentTarget.form?.requestSubmit()
      } else if (event.key === 'Enter') onInput(`${commands[commandIndex].name} `)
      else setCommandIndex((value) => (value + (event.key === 'ArrowDown' ? 1 : commands.length - 1)) % commands.length)
      return
    }
    if (mentions.length && ['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) {
      event.preventDefault()
      if (event.key === 'Enter') selectMention(mentions[mentionIndex])
      else setMentionIndex((value) => (value + (event.key === 'ArrowDown' ? 1 : mentions.length - 1)) % mentions.length)
      return
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      event.currentTarget.form?.requestSubmit()
    }
  }

  return (
    <form className="chat-composer" onSubmit={onSubmit}>
      <CommandMenu commands={commands} activeIndex={commandIndex} onSelect={(command) => onInput(`${command.name} `)} />
      {mentions.length > 0 && (
        <div className="suggestion-menu mention-menu" role="listbox">{mentions.map((option, index) => (
          <button type="button" role="option" aria-selected={index === mentionIndex} className={index === mentionIndex ? 'active' : ''} key={option.key} onMouseDown={(event) => { event.preventDefault(); selectMention(option) }}>
            <span className="mention-path">{option.group === '项目文件夹' ? <Folder size={13} /> : <Database size={13} />}@{option.label}</span><span className="mention-count">{option.group}</span>
          </button>
        ))}</div>
      )}
      <textarea
        value={input}
        onChange={(event) => onInput(event.target.value)}
        onKeyDown={onKeyDown}
        placeholder={disabled ? '当前会话正在运行，请等待完成或取消' : '输入问题；用 @ 引用项目或知识库，用 /agent 启动深度研究'}
        disabled={disabled}
        rows={1}
      />
      <div className="composer-footer">
        <div className="model-controls">
          <ComposerSelect label="模型" className="model-select" value={profileId} options={profiles.map((item) => ({ value: item.id, label: `${item.name} · ${item.model}` }))} onChange={onProfile} disabled={disabled} />
          <ComposerSelect label="Thinking" className="thinking-select" value={thinking} options={[{ value: 'off', label: 'Thinking 关' }, { value: 'low', label: 'Thinking 低' }, { value: 'medium', label: 'Thinking 中' }, { value: 'high', label: 'Thinking 高' }, { value: 'xhigh', label: 'Thinking 极高' }]} onChange={(value) => onThinking(value as ThinkingEffort)} disabled={disabled} active={thinking !== 'off'} />
          <div className={deepResearch ? 'research-control active' : 'research-control'}>
            <button type="button" className="research-toggle" aria-pressed={deepResearch} onClick={() => onDeepResearch(!deepResearch)} disabled={disabled}>
              <Search size={14} />深度研究
            </button>
            <button type="button" className="research-settings-toggle" aria-label="深度研究设置" aria-expanded={settingsOpen} onClick={() => onSettingsOpen(!settingsOpen)} disabled={disabled}><ChevronDown size={14} /></button>
            <ResearchSettingsPopover open={settingsOpen} value={researchPreferences} onChange={onResearchPreferences} />
          </div>
          {contextControl}
        </div>
        <button className="send-button" type="submit" aria-label="发送" disabled={disabled || !profileId || !input.trim()}><Send size={16} />发送</button>
      </div>
    </form>
  )
}
