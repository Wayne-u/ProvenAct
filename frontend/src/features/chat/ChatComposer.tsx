import { Database, FilePenLine, Folder, Hand, ListChecks, Send, ShieldAlert, ShieldCheck, Square } from 'lucide-react'
import { type FormEvent, type ReactNode, useEffect, useState } from 'react'
import type { AgentMode, ModelProfile, PermissionMode } from '../../shared/types'
import { SelectMenu, type SelectMenuOption } from '../../shared/SelectMenu'
import { CommandMenu } from './CommandMenu'
import { matchingCommands, type SlashCommand } from './commands'
import { activeMention, type MentionOption } from './mentions'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'
const permissionOptions: SelectMenuOption<PermissionMode>[] = [
  { value: 'ask', label: '请求批准', description: '编辑外部文件和使用互联网时始终询问', icon: Hand },
  { value: 'auto', label: '替我审批', description: '仅对检测到的风险操作请求批准', icon: ShieldCheck },
  { value: 'full_access', label: '完全访问权限', description: '可不受限制地访问互联网和您电脑上的文件', icon: ShieldAlert },
]
const agentModeOptions: SelectMenuOption<AgentMode>[] = [
  { value: 'default', label: 'Default', description: '允许在权限范围内读取、修改并验证', icon: FilePenLine },
  { value: 'plan', label: 'Plan', description: '独立调查与规划，不修改工作区或外部状态', icon: ListChecks },
]

export function ChatComposer({
  input,
  onInput,
  onSubmit,
  onStop,
  disabled,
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
  mentionOptions,
  onMention,
  contextControl,
  floatingControl,
  slashCommandOptions,
}: {
  input: string
  onInput: (value: string) => void
  onSubmit: (event: FormEvent) => void
  onStop: () => void
  disabled: boolean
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
  mentionOptions: MentionOption[]
  onMention: (option: MentionOption) => void
  contextControl: ReactNode
  floatingControl?: ReactNode
  slashCommandOptions: SlashCommand[]
}) {
  const [commandIndex, setCommandIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const commands = matchingCommands(input, slashCommandOptions)
  const mentionTerm = activeMention(input)?.term
  const mentions = mentionTerm === undefined ? [] : mentionOptions
    .filter((option) => option.label.toLowerCase().includes(mentionTerm.toLowerCase()))
    .slice(0, 8)
  useEffect(() => setCommandIndex(0), [input])
  useEffect(() => setCommandIndex((value) => Math.min(value, Math.max(0, commands.length - 1))), [commands.length])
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
      {floatingControl}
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
        placeholder={running ? '当前会话正在运行' : disabled ? '当前暂时无法输入' : '输入问题；用 @ 引用项目或知识库'}
        disabled={disabled}
        rows={1}
      />
      <div className="composer-footer">
        <div className="model-controls">
          <SelectMenu label="模型" className="model-select" placement="above" value={profileId} options={profiles.map((item) => ({ value: item.id, label: `${item.name} · ${item.model}` }))} onChange={onProfile} disabled={disabled} />
          <SelectMenu label="运行模式" className="agent-mode-select" placement="above" value={agentMode} options={agentModeOptions} onChange={onAgentMode} disabled={disabled} active={agentMode === 'plan'} />
          <SelectMenu label="Thinking" className="thinking-select" placement="above" value={thinking} options={[{ value: 'off', label: 'Thinking 关' }, { value: 'low', label: 'Thinking 低' }, { value: 'medium', label: 'Thinking 中' }, { value: 'high', label: 'Thinking 高' }, { value: 'xhigh', label: 'Thinking 极高' }]} onChange={onThinking} disabled={disabled} active={thinking !== 'off'} />
          <SelectMenu label="权限模式" className="permission-select" placement="above" value={permissionMode} options={permissionOptions} onChange={onPermissionMode} disabled={disabled} active={permissionMode !== 'auto'} />
        </div>
        <div className="composer-actions">
          {planCompleted && <button type="button" className="plan-complete-action" disabled={disabled} onClick={() => onAgentMode('default')}>切换到 Default</button>}
          {contextControl}
          <button
            className={`send-button${running ? ' stop-button' : ''}`}
            type={running ? 'button' : 'submit'}
            aria-label={running ? '停止回答' : '发送'}
            disabled={running ? stopDisabled : disabled || !profileId || !input.trim()}
            onClick={running ? onStop : undefined}
          >
            {running ? <Square size={14} fill="currentColor" /> : <Send size={17} />}
          </button>
        </div>
      </div>
    </form>
  )
}
