import { ChevronDown, Folder, Search, Send } from 'lucide-react'
import { type FormEvent, useEffect, useState } from 'react'
import type { DocumentFolder, ModelProfile } from '../../shared/types'
import { CommandMenu } from './CommandMenu'
import { matchingCommands } from './commands'
import { folderPath, mentionSearchTerm, replaceActiveMention } from './mentions'
import { ResearchSettingsPopover, type ResearchPreferences } from './ResearchSettingsPopover'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'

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
  folders,
  deepResearch,
  onDeepResearch,
  researchPreferences,
  onResearchPreferences,
  settingsOpen,
  onSettingsOpen,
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
  folders: DocumentFolder[]
  deepResearch: boolean
  onDeepResearch: (value: boolean) => void
  researchPreferences: ResearchPreferences
  onResearchPreferences: (value: ResearchPreferences) => void
  settingsOpen: boolean
  onSettingsOpen: (value: boolean) => void
}) {
  const [commandIndex, setCommandIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const commands = matchingCommands(input)
  const mentionTerm = mentionSearchTerm(input, folders)
  const mentions = mentionTerm === null ? [] : folders
    .filter((folder) => folderPath(folder, folders).toLowerCase().includes(mentionTerm.toLowerCase()))
    .slice(0, 8)
  const profile = profiles.find((item) => item.id === profileId)

  useEffect(() => setCommandIndex(0), [input])
  useEffect(() => setMentionIndex(0), [mentions.length])

  const selectMention = (folder: DocumentFolder) => onInput(replaceActiveMention(input, folderPath(folder, folders)))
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
        <div className="suggestion-menu mention-menu" role="listbox">{mentions.map((folder, index) => (
          <button type="button" role="option" aria-selected={index === mentionIndex} className={index === mentionIndex ? 'active' : ''} key={folder.id} onMouseDown={(event) => { event.preventDefault(); selectMention(folder) }}>
            <span className="mention-path"><Folder size={13} />@{folderPath(folder, folders)}</span><span className="mention-count">{folder.total_document_count}</span>
          </button>
        ))}</div>
      )}
      <textarea
        value={input}
        onChange={(event) => onInput(event.target.value)}
        onKeyDown={onKeyDown}
        placeholder={disabled ? '当前会话正在运行，请等待完成或取消' : '输入问题；用 @ 限定文件夹，用 /agent 启动深度研究'}
        disabled={disabled}
        rows={3}
      />
      <div className="composer-footer">
        <div className="model-controls">
          <select aria-label="模型" value={profileId} onChange={(event) => onProfile(event.target.value)} disabled={disabled}>
            {profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}
          </select>
          <select aria-label="Thinking" className="thinking-select" value={thinking} onChange={(event) => onThinking(event.target.value as ThinkingEffort)} disabled={disabled}>
            <option value="off">Thinking 关闭</option><option value="low">Thinking 低</option><option value="medium">Thinking 中</option><option value="high">Thinking 高</option><option value="xhigh">Thinking 极高</option>
          </select>
          <div className="research-control">
            <button type="button" className={deepResearch ? 'research-toggle active' : 'research-toggle'} aria-pressed={deepResearch} onClick={() => onDeepResearch(!deepResearch)} disabled={disabled}>
              <Search size={14} />深度研究
            </button>
            <button type="button" className="research-settings-toggle" aria-label="深度研究设置" aria-expanded={settingsOpen} onClick={() => onSettingsOpen(!settingsOpen)} disabled={disabled}><ChevronDown size={14} /></button>
            <ResearchSettingsPopover open={settingsOpen} profile={profile} value={researchPreferences} onChange={onResearchPreferences} />
          </div>
        </div>
        <button className="send-button" type="submit" disabled={disabled || !input.trim()}><Send size={16} />发送</button>
      </div>
    </form>
  )
}
