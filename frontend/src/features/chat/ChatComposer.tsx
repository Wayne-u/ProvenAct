import { Database, Folder, Hand, ListChecks, Send, ShieldAlert, ShieldCheck, Sparkles, Square, X } from 'lucide-react'
import { type FormEvent, type ReactNode, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { AgentMode, ModelProfile, PermissionMode, SkillSummary } from '../../shared/types'
import { SelectMenu, type SelectMenuOption } from '../../shared/SelectMenu'
import { AttachmentTray } from './AttachmentTray'
import { CommandMenu } from './CommandMenu'
import { ComposerAddMenu } from './ComposerAddMenu'
import { ComposerModelPanel, type ThinkingEffort } from './ComposerModelPanel'
import { matchingCommands, type SlashCommand } from './commands'
import { activeMention, type MentionOption } from './mentions'
import type { DraftAttachment } from './useDraftAttachments'

const permissionOptions: SelectMenuOption<PermissionMode>[] = [
  { value: 'ask', label: '请求批准', description: '编辑外部文件和使用互联网时始终询问', icon: Hand },
  { value: 'auto', label: '替我审批', description: '仅对检测到的风险操作请求批准', icon: ShieldCheck },
  { value: 'full_access', label: '完全访问权限', description: '可不受限制地访问互联网和您电脑上的文件', icon: ShieldAlert },
]

export function ChatComposer({
  input,
  onInput,
  onSubmit,
  onStop,
  disabled,
  followUpBlocked,
  agentDisabled,
  running,
  stopDisabled,
  profiles,
  profileId,
  onProfile,
  thinking,
  onThinking,
  permissionMode,
  onPermissionMode,
  agentMode,
  onAgentMode,
  planCompleted,
  skills,
  selectedSkill,
  onSkill,
  attachments,
  onFiles,
  onRemoveAttachment,
  mentionOptions,
  onMention,
  contextControl,
  floatingControl,
  slashCommandOptions,
  queueControl,
  editingLabel,
  onCancelEdit,
}: {
  input: string
  onInput: (value: string) => void
  onSubmit: (event: FormEvent) => void
  onStop: () => void
  disabled: boolean
  followUpBlocked: boolean
  agentDisabled: boolean
  running: boolean
  stopDisabled: boolean
  profiles: ModelProfile[]
  profileId: string
  onProfile: (value: string) => void
  thinking: ThinkingEffort
  onThinking: (value: ThinkingEffort) => void
  permissionMode: PermissionMode
  onPermissionMode: (value: PermissionMode) => void
  agentMode: AgentMode
  onAgentMode: (value: AgentMode) => void
  planCompleted: boolean
  skills: SkillSummary[]
  selectedSkill: string | null
  onSkill: (value: string | null) => void
  attachments: DraftAttachment[]
  onFiles: (files: File[]) => void
  onRemoveAttachment: (id: string) => void
  mentionOptions: MentionOption[]
  onMention: (option: MentionOption) => void
  contextControl: ReactNode
  floatingControl?: ReactNode
  slashCommandOptions: SlashCommand[]
  queueControl?: ReactNode
  editingLabel?: string
  onCancelEdit?: () => void
}) {
  const [commandIndex, setCommandIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [dragging, setDragging] = useState(false)
  const form = useRef<HTMLFormElement>(null)
  const textarea = useRef<HTMLTextAreaElement>(null)
  const commands = matchingCommands(input, slashCommandOptions)
  const mentionTerm = activeMention(input)?.term
  const mentions = mentionTerm === undefined ? [] : mentionOptions
    .filter((option) => option.label.toLowerCase().includes(mentionTerm.toLowerCase()))
    .slice(0, 8)
  const userSkills = skills.filter((skill) => skill.enabled && skill.valid && skill.user_invocable)
  useEffect(() => setCommandIndex(0), [input])
  useEffect(() => setCommandIndex((value) => Math.min(value, Math.max(0, commands.length - 1))), [commands.length])
  useEffect(() => setMentionIndex(0), [mentions.length])
  useLayoutEffect(() => {
    const element = textarea.current
    if (!element) return
    element.style.height = '44px'
    element.style.height = `${Math.max(44, Math.min(element.scrollHeight, 176))}px`
  }, [input])
  useLayoutEffect(() => {
    const dock = form.current?.parentElement
    const main = dock?.parentElement
    if (!dock || !main) return
    const update = () => main.style.setProperty('--composer-dock-height', `${dock.offsetHeight}px`)
    const observer = new ResizeObserver(update)
    observer.observe(dock)
    update()
    return () => { observer.disconnect(); main.style.removeProperty('--composer-dock-height') }
  }, [])

  const selectCommand = (command: SlashCommand) => {
    if (command.skill) {
      onSkill(command.skill)
      onInput('')
      return
    }
    onInput(`${command.name} `)
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Backspace' && selectedSkill && event.currentTarget.selectionStart === 0 && event.currentTarget.selectionEnd === 0) {
      event.preventDefault()
      onSkill(null)
      return
    }
    if (commands.length && ['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) {
      event.preventDefault()
      if (event.key === 'Enter' && commands[commandIndex].skill) {
        selectCommand(commands[commandIndex])
      } else if (event.key === 'Enter' && input.trim().toLowerCase() === commands[commandIndex].name) {
        event.currentTarget.form?.requestSubmit()
      } else if (event.key === 'Enter') selectCommand(commands[commandIndex])
      else setCommandIndex((value) => (value + (event.key === 'ArrowDown' ? 1 : commands.length - 1)) % commands.length)
      return
    }
    if (mentions.length && ['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) {
      event.preventDefault()
      if (event.key === 'Enter') onMention(mentions[mentionIndex])
      else setMentionIndex((value) => (value + (event.key === 'ArrowDown' ? 1 : mentions.length - 1)) % mentions.length)
      return
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      event.currentTarget.form?.requestSubmit()
    }
  }

  return (
    <form
      ref={form}
      className={`chat-composer${dragging ? ' dragging' : ''}`}
      onSubmit={onSubmit}
      onDragEnter={(event) => { event.preventDefault(); if (!disabled) setDragging(true) }}
      onDragOver={(event) => event.preventDefault()}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node)) setDragging(false)
      }}
      onDrop={(event) => {
        event.preventDefault()
        setDragging(false)
        if (!disabled) onFiles(Array.from(event.dataTransfer.files))
      }}
    >
      {floatingControl}
      {queueControl}
      <CommandMenu commands={commands} activeIndex={commandIndex} onSelect={selectCommand} />
      {mentions.length > 0 && (
        <div className="suggestion-menu mention-menu" role="listbox">{mentions.map((option, index) => (
          <button type="button" role="option" aria-selected={index === mentionIndex} className={index === mentionIndex ? 'active' : ''} key={option.key} onMouseDown={(event) => { event.preventDefault(); onMention(option) }}>
            <span className="mention-path">{option.group === '项目文件夹' ? <Folder size={13} /> : <Database size={13} />}@{option.label}</span><span className="mention-count">{option.group}</span>
          </button>
        ))}</div>
      )}
      <div className="composer-surface">
        <div className="composer-editor">
          {editingLabel && (
            <div className="followup-editing-label">
              <span>{editingLabel}</span>
              <button type="button" onClick={onCancelEdit}>取消</button>
            </div>
          )}
          <AttachmentTray attachments={attachments} onRemove={onRemoveAttachment} />
          {selectedSkill && (
            <button type="button" className="composer-skill-chip" aria-label={`移除 Skill ${selectedSkill}`} onClick={() => onSkill(null)}>
              <Sparkles size={14} /><strong>{selectedSkill}</strong>
            </button>
          )}
          <textarea
            ref={textarea}
            value={input}
            onChange={(event) => onInput(event.target.value)}
            onKeyDown={onKeyDown}
            onPaste={(event) => {
              const files = Array.from(event.clipboardData.files)
              if (files.length) {
                event.preventDefault()
                onFiles(files)
              }
            }}
            placeholder={followUpBlocked ? '已有一条待处理消息，可继续编辑下一条' : running ? '输入消息，回车加入队列' : disabled ? '当前暂时无法输入' : '随心输入'}
            disabled={disabled}
            rows={2}
          />
        </div>
        <div className="composer-footer">
          <div className="composer-left">
            <ComposerAddMenu
              disabled={disabled}
              agentDisabled={agentDisabled}
              agentMode={agentMode}
              onAgentMode={onAgentMode}
              skills={userSkills}
              selectedSkill={selectedSkill}
              onSkill={(name) => onSkill(name)}
              onFiles={onFiles}
            />
            <SelectMenu label="权限模式" className="permission-select" placement="above" value={permissionMode} options={permissionOptions} onChange={onPermissionMode} disabled={disabled} active={permissionMode !== 'auto'} showChevron={false} showTriggerIcon />
            {agentMode === 'plan' && <button type="button" className="composer-mode-chip" disabled={agentDisabled} onClick={() => onAgentMode('default')}><ListChecks size={14} />{planCompleted ? '计划完成' : '计划模式'} <X size={11} /></button>}
          </div>
          <div className="composer-actions">
            {contextControl}
            <ComposerModelPanel profiles={profiles} profileId={profileId} thinking={thinking} disabled={disabled} onProfile={onProfile} onThinking={onThinking} />
            {running && (
              <button className="send-button stop-button" type="button" aria-label="停止回答" disabled={stopDisabled} onClick={onStop}>
                <Square size={14} fill="currentColor" />
              </button>
            )}
            <button className="send-button" type="submit" aria-label={running ? '加入队列' : '发送'} disabled={disabled || followUpBlocked || !profileId || (!input.trim() && !attachments.length)}>
              <Send size={17} />
            </button>
          </div>
        </div>
      </div>
    </form>
  )
}
