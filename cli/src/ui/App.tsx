import {useEffect, useMemo, useRef, useState} from 'react'
import {Box, Text, useApp, useInput, useWindowSize} from 'ink'

import {parseReference, type ApprovalDecision, type ContextBudget, type Message, type RunEvent, type RunReference, type ToolApproval} from '../domain/chat.js'
import {droppedFilePaths, type ResourceItem} from '../domain/resources.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {SkillSummary} from '../core/schemas.js'
import type {StreamState} from '../domain/runSession.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {Composer} from './Composer.js'
import {commandsForSkills} from './CommandMenu.js'
import {ContextPanel} from './ContextPanel.js'
import {Picker, type PickerItem} from './Picker.js'
import {RollbackPrompt, RunPicker, type RunChoice} from './RunActionPrompt.js'
import type {ComposerStatus} from './StatusBar.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript, type TranscriptItem} from './Transcript.js'
import {createTheme, inkColor, type ThemeMode} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'

export interface AppContext {
  navigation: NavigationSnapshot
  messages: Message[]
  events?: Record<string, RunEvent[]>
  activeRunId?: string
  notice?: string
  resources?: ResourceItem[]
  skills?: SkillSummary[]
  gitBranch?: string
  contextPercent?: number
  contextBudget?: ContextBudget
  thinkingEffort?: ThinkingEffort
  permissionMode?: PermissionMode
  agentMode?: AgentMode
}

export interface PromptResult {
  context: AppContext
  userMessage: Message
  assistantMessage: Message
}

export interface ResumeResult {
  context: AppContext
  assistantMessage: Message
}

type ApprovalRequest = (approval: ToolApproval) => Promise<ApprovalDecision>
type StreamUpdate = (state: StreamState) => void
type RollbackMode = 'code' | 'context' | 'both'
type PreferenceKind = 'permission' | 'thinking' | 'agent'
type RunAction = {stage: 'target'} | {stage: 'rollback'; runId: string}

const preferenceItems: Record<PreferenceKind | 'clear', PickerItem[]> = {
  permission: [
    {id: 'ask', kind: 'permission', label: '请求批准', description: '外部文件和联网操作始终询问'},
    {id: 'auto', kind: 'permission', label: '替我审批', description: '仅风险操作请求批准'},
    {id: 'full_access', kind: 'permission', label: '完全访问权限', description: '不限制联网和文件访问'},
  ],
  thinking: [
    {id: 'off', kind: 'thinking', label: '关闭', description: '不使用额外思考'},
    {id: 'low', kind: 'thinking', label: '低', description: '更快、更省 Token'},
    {id: 'medium', kind: 'thinking', label: '中', description: '速度与推理平衡'},
    {id: 'high', kind: 'thinking', label: '高', description: '加强复杂任务推理'},
    {id: 'xhigh', kind: 'thinking', label: '极高', description: '用于高难度任务'},
    {id: 'max', kind: 'thinking', label: '最大', description: '使用最高思考强度'},
  ],
  agent: [
    {id: 'default', kind: 'agent', label: 'Build mode', description: '可执行工具与修改'},
    {id: 'plan', kind: 'agent', label: 'Plan mode', description: '只调查与规划'},
  ],
  clear: [
    {id: 'cancel', kind: 'clear', label: '取消', description: '保留当前会话'},
    {id: 'confirm', kind: 'clear', label: '确认清空', description: '删除全部消息和运行轨迹'},
  ],
}

function keepEvent(event: RunEvent): boolean {
  return event.event_type === 'tool_finished'
    || event.event_type === 'assistant_note'
    || event.event_type === 'skill_activated'
    || event.event_type === 'approval_resolved'
    || event.event_type.startsWith('context_compaction')
}

function eventItems(runId: string, events: RunEvent[]): TranscriptItem[] {
  return events.filter(keepEvent).map((event) => ({kind: 'event', id: `${runId}-event-${event.id}`, event}))
}

function messageItems(messages: Message[], events: Record<string, RunEvent[]> = {}, mode: AgentMode = 'default'): TranscriptItem[] {
  const usedRuns = new Set<string>()
  const items = messages.flatMap<TranscriptItem>((message) => {
    const item: TranscriptItem = {
      kind: 'message', id: `message-${message.id}`, message,
      ...(message.role === 'user' ? {mode} : {}),
    }
    if (message.role !== 'assistant' || !message.run_id) return [item]
    usedRuns.add(message.run_id)
    return [...eventItems(message.run_id, events[message.run_id] ?? []), item]
  })
  for (const [runId, runEvents] of Object.entries(events)) {
    if (!usedRuns.has(runId)) items.push(...eventItems(runId, runEvents))
  }
  return items
}

function retainedEvent(state: StreamState): TranscriptItem | undefined {
  const event = state.event
  if (!event) return undefined
  return keepEvent(event) ? {kind: 'event', id: `${state.runId}-event-${event.id}`, event} : undefined
}

function runChoices(items: TranscriptItem[]): RunChoice[] {
  return items.flatMap((item) => {
    if (item.kind !== 'message' || item.message.role !== 'assistant' || !item.message.run_id
      || !item.message.run_status || !['succeeded', 'failed', 'canceled'].includes(item.message.run_status)) return []
    const summary = item.message.content.replace(/\s+/gu, ' ').trim() || '无回答内容'
    return [{id: item.message.run_id, label: summary.slice(0, 52)}]
  }).reverse()
}

export function App({
  initial, themeMode, toolDetails, onProject, onConversation, onProfile, onNewConversation,
  onHome, onPreference, onRename, onClear, onCompact, onFork, onRollback, onPrompt, onResume, onCancel,
}: {
  initial: AppContext
  themeMode: ThemeMode
  toolDetails: boolean
  onProject: (id: string) => Promise<AppContext>
  onConversation: (id: string) => Promise<AppContext>
  onProfile: (id: string) => Promise<AppContext>
  onNewConversation?: (title?: string) => Promise<AppContext>
  onHome?: () => Promise<AppContext>
  onPreference?: (kind: PreferenceKind, value: string) => Promise<AppContext>
  onRename?: (title: string) => Promise<AppContext>
  onClear?: () => Promise<AppContext>
  onCompact?: () => Promise<AppContext>
  onFork?: (runId: string) => Promise<AppContext>
  onRollback?: (runId: string, mode: RollbackMode) => Promise<AppContext>
  onPrompt?: (
    value: string,
    files: string[],
    references: RunReference[],
    onUpdate: StreamUpdate,
    onApproval: ApprovalRequest,
    requestedSkill?: string,
  ) => Promise<PromptResult>
  onResume?: (runId: string, onUpdate: StreamUpdate, onApproval: ApprovalRequest) => Promise<ResumeResult>
  onCancel?: (runId: string) => Promise<void>
}) {
  const {exit} = useApp()
  const {columns} = useWindowSize()
  const theme = useMemo(() => createTheme(themeMode), [themeMode])
  const [navigation, setNavigation] = useState(initial.navigation)
  const [items, setItems] = useState(() => messageItems(
    initial.messages, initial.events, initial.navigation.conversation?.agent_mode ?? initial.agentMode,
  ))
  const [resumeRunId, setResumeRunId] = useState(initial.activeRunId)
  const [mode, setMode] = useState<'chat' | 'picker' | 'help' | 'context'>('chat')
  const [pickerKind, setPickerKind] = useState<PickerItem['kind']>()
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [active, setActive] = useState<StreamState>()
  const [approval, setApproval] = useState<ToolApproval>()
  const [runAction, setRunAction] = useState<RunAction>()
  const [files, setFiles] = useState<string[]>([])
  const [references, setReferences] = useState<RunReference[]>([])
  const [details, setDetails] = useState(toolDetails)
  const [resources, setResources] = useState(initial.resources ?? [])
  const [skills, setSkills] = useState(initial.skills ?? [])
  const [selectedSkill, setSelectedSkill] = useState<string>()
  const [gitBranch, setGitBranch] = useState(initial.gitBranch)
  const [contextPercent, setContextPercent] = useState(initial.contextPercent)
  const [contextBudget, setContextBudget] = useState(initial.contextBudget)
  const [thinkingEffort, setThinkingEffort] = useState(initial.thinkingEffort ?? 'medium')
  const [permissionMode, setPermissionMode] = useState(initial.permissionMode ?? 'ask')
  const [agentMode, setAgentMode] = useState(initial.agentMode ?? 'default')
  const narrow = columns < 80
  const hasStatus = !navigation.project
    || !navigation.conversation
    || Boolean(notice)
    || files.length > 0
    || references.length > 0
    || (busy && !active)
  const approvalResolver = useRef<(decision: ApprovalDecision) => void>(undefined)
  const resuming = useRef(false)
  const pickerItems = useMemo<PickerItem[]>(() => [
    ...navigation.projects.map((item) => ({
      id: item.id, kind: 'project' as const, label: item.name, description: `项目 · ${item.root_path}`,
    })),
    ...navigation.conversations.map((item) => ({
      id: item.id, kind: 'conversation' as const, label: item.title,
      description: `对话${item.active_run_status ? ` · ${item.active_run_status}` : ''}`,
    })),
    ...navigation.profiles.filter((item) => item.kind === 'chat' && item.is_enabled).map((item) => ({
      id: item.id, kind: 'profile' as const, label: item.model,
      description: `${item.name} · ${item.provider}${item.supports_vision ? ' · 视觉' : ''}`,
    })),
  ], [navigation])
  const visiblePickerItems = pickerKind && pickerKind in preferenceItems
    ? preferenceItems[pickerKind as keyof typeof preferenceItems]
    : pickerKind ? pickerItems.filter((item) => item.kind === pickerKind) : pickerItems
  const pickerTitles: Record<PickerItem['kind'], string> = {
    project: '切换项目', conversation: '切换对话', profile: '模型与视觉能力',
    permission: '权限模式', thinking: 'Thinking 强度', agent: '运行模式', clear: '清空当前会话',
  }
  const pickerTitle = pickerKind ? pickerTitles[pickerKind] : '切换上下文'
  const currentPickerId = pickerKind === 'project' ? navigation.project?.id
    : pickerKind === 'conversation' ? navigation.conversation?.id
      : pickerKind === 'profile' ? navigation.profile?.id
        : pickerKind === 'permission' ? navigation.conversation?.permission_mode ?? permissionMode
          : pickerKind === 'thinking'
            ? navigation.conversation && !navigation.conversation.thinking_enabled ? 'off' : navigation.conversation?.thinking_effort ?? thinkingEffort
            : pickerKind === 'agent' ? navigation.conversation?.agent_mode ?? agentMode
              : pickerKind === 'clear' ? 'cancel' : undefined
  const historyRuns = useMemo(() => runChoices(items), [items])
  const commandOptions = useMemo(() => commandsForSkills(skills), [skills])
  const help = useMemo(() => `# 快捷操作

- **Ctrl+P**：切换项目、对话或模型
- **Shift+Tab**：切换 Build / Plan 模式
- **Ctrl+O**：展开或折叠全部工具详情
- **Ctrl+E**：使用系统编辑器编写多行提示
- **Ctrl+C**：取消运行、清空草稿或退出

${commandOptions.map((item) => `- **${item.name}${item.argument ? ` ${item.argument}` : ''}**：${item.description}`).join('\n')}`, [commandOptions])
  const composerStatus: ComposerStatus = {
    model: navigation.profile?.model ?? '未选择模型',
    thinking: navigation.conversation && !navigation.conversation.thinking_enabled ? 'off' : navigation.conversation?.thinking_effort ?? thinkingEffort,
    ...(navigation.project?.root_path ? {projectPath: navigation.project.root_path} : {}),
    ...(gitBranch ? {gitBranch} : {}),
    permission: navigation.conversation?.permission_mode ?? permissionMode,
    ...(contextPercent !== undefined ? {contextPercent} : {}),
    agentMode: navigation.conversation?.agent_mode ?? agentMode,
  }

  const requestApproval: ApprovalRequest = (next) => new Promise((resolve) => {
    approvalResolver.current = resolve
    setApproval(next)
  })
  const decideApproval = (decision: ApprovalDecision) => {
    const resolve = approvalResolver.current
    approvalResolver.current = undefined
    setApproval(undefined)
    resolve?.(decision)
  }
  const updateStream: StreamUpdate = (state) => {
    setActive(state)
    const retained = retainedEvent(state)
    if (retained) setItems((current) => current.some((item) => item.id === retained.id) ? current : [...current, retained])
  }
  const applyContext = (context: AppContext) => {
    setNavigation(context.navigation)
    setItems(messageItems(
      context.messages, context.events, context.navigation.conversation?.agent_mode ?? context.agentMode,
    ))
    setResumeRunId(context.activeRunId)
    setResources(context.resources ?? [])
    setSkills(context.skills ?? [])
    setGitBranch(context.gitBranch)
    setContextPercent(context.contextPercent)
    setContextBudget(context.contextBudget)
    setThinkingEffort(context.thinkingEffort ?? 'medium')
    setPermissionMode(context.permissionMode ?? 'ask')
    setAgentMode(context.agentMode ?? 'default')
    setSelectedSkill(undefined)
  }

  useEffect(() => {
    if (!resumeRunId || !onResume || busy || resuming.current) return
    resuming.current = true
    setBusy(true)
    setNotice(`正在续接运行 ${resumeRunId}…`)
    void onResume(resumeRunId, updateStream, requestApproval).then((result) => {
      setNavigation(result.context.navigation)
      setItems((current) => [...current, {
        kind: 'message', id: `message-${result.assistantMessage.id}-resumed`, message: result.assistantMessage,
      }])
      setNotice('')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => {
      resuming.current = false
      setResumeRunId(undefined)
      setActive(undefined)
      setBusy(false)
    })
  }, [busy, resumeRunId, onResume])

  useInput((input, key) => {
    if (key.ctrl && input.toLowerCase() === 'o') {
      setDetails((current) => !current)
      return
    }
    if (approval || runAction) return
    if (key.shift && key.tab && !busy && onPreference) {
      const nextMode = (navigation.conversation?.agent_mode ?? agentMode) === 'plan' ? 'default' : 'plan'
      setBusy(true)
      void onPreference('agent', nextMode).then((next) => {
        applyContext(next)
        setNotice(`已切换到 ${nextMode === 'plan' ? 'Plan' : 'Build'} mode`)
      }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
      return
    }
    if (key.ctrl && input === 'p' && !busy) { setPickerKind(undefined); setMode('picker') }
    if (key.ctrl && input === 'c') {
      if (active?.runId && onCancel) {
        setNotice('正在取消运行…')
        void onCancel(active.runId).catch((error: unknown) => setNotice((error as Error).message))
      } else if (draft) setDraft('')
      else if (!busy) exit()
    }
    if (key.ctrl && input === 'd' && !draft && !busy) exit()
  }, {isActive: mode === 'chat'})
  useInput((_input, key) => key.escape && setMode('chat'), {isActive: mode === 'help' || mode === 'context'})

  const select = (item: PickerItem) => {
    if (busy) return
    if (item.kind === 'clear' && item.id === 'cancel') {
      setPickerKind(undefined); setMode('chat'); return
    }
    const action = item.kind === 'project' ? () => onProject(item.id)
      : item.kind === 'conversation' ? () => onConversation(item.id)
        : item.kind === 'profile' ? () => onProfile(item.id)
          : item.kind === 'clear' ? onClear
            : onPreference && ['permission', 'thinking', 'agent'].includes(item.kind)
              ? () => onPreference(item.kind as PreferenceKind, item.id) : undefined
    if (!action) return
    setBusy(true)
    void action().then((next) => {
      applyContext(next)
      setPickerKind(undefined)
      setMode('chat')
      setNotice(next.notice ?? '')
    }).catch((error: unknown) => {
      setNotice((error as Error).message)
      setPickerKind(undefined)
      setMode('chat')
    }).finally(() => setBusy(false))
  }

  const createConversation = (title?: string) => {
    if (!onNewConversation || busy) return
    setBusy(true); setDraft(''); setNotice('正在新建对话…')
    void onNewConversation(title).then((next) => {
      applyContext(next)
      setNotice('')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  const runConversationAction = (label: string, action?: () => Promise<AppContext>) => {
    if (!action || busy) return
    setBusy(true); setDraft(''); setNotice(`正在${label}…`)
    void action().then((next) => {
      applyContext(next); setNotice(next.notice ?? `${label}完成`)
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  const returnHome = () => {
    if (!onHome || busy) return
    setBusy(true); setDraft(''); setNotice('')
    void onHome().then(applyContext)
      .catch((error: unknown) => setNotice((error as Error).message))
      .finally(() => setBusy(false))
  }

  const forkConversation = (runId: string) => {
    if (!onFork || busy) return
    setBusy(true); setDraft(''); setNotice('正在创建分叉对话…')
    void onFork(runId).then((next) => {
      applyContext(next)
      setNotice(next.notice ?? '已进入分叉对话')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  const chooseRollback = (runId: string) => setRunAction({stage: 'rollback', runId})
  const rollbackConversation = (runId: string, rollbackMode: RollbackMode) => {
    if (!onRollback || busy) return
    setRunAction(undefined); setBusy(true); setDraft(''); setNotice('正在回退检查点…')
    void onRollback(runId, rollbackMode).then((next) => {
      applyContext(next)
      setNotice(next.notice ?? '回退完成')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  const addResource = (resource: ResourceItem) => {
    if (resource.kind === 'file') {
      if (files.includes(resource.path)) return setNotice('该文件已添加')
      if (files.length >= 10) return setNotice('每条消息最多添加 10 个文件')
      setFiles((current) => [...current, resource.path])
      setNotice(`已添加文件 · ${resource.label}`)
      return
    }
    const key = JSON.stringify(resource.reference)
    if (references.some((item) => JSON.stringify(item) === key)) return setNotice('该引用已添加')
    setReferences((current) => [...current, resource.reference])
    setNotice(`已添加引用 · ${resource.label}`)
  }

  const addPastedFiles = async (text: string) => {
    const paths = await droppedFilePaths(text)
    if (!paths.length) return false
    const next = paths.filter((path) => !files.includes(path))
    if (files.length + next.length > 10) {
      setNotice('每条消息最多添加 10 个文件')
      return true
    }
    setFiles((current) => [...current, ...next])
    setNotice(`已加载 ${next.length} 个拖入文件`)
    return true
  }

  const startPrompt = (value: string, requestedSkill = selectedSkill) => {
    if (!onPrompt) return
    const optimisticId = `pending-${Date.now()}`
    const optimistic: Message = {
      id: optimisticId, role: 'user', content: value, citations: [], model_label: '', status: 'queued',
      error: null, references: [], attachments: [], run_id: null, run_status: null,
      created_at: new Date().toISOString(),
    }
    const promptMode = navigation.conversation?.agent_mode ?? agentMode
    setItems((current) => [...current, {
      kind: 'message', id: `message-${optimisticId}`, message: optimistic, mode: promptMode,
    }])
    setBusy(true); setDraft(''); setNotice('')
    let runStarted = false
    const handleUpdate: StreamUpdate = (state) => {
      runStarted = true
      updateStream(state)
    }
    void onPrompt(value, files, references, handleUpdate, requestApproval, requestedSkill).then((result) => {
      setNavigation(result.context.navigation)
      setResources(result.context.resources ?? resources)
      setSkills(result.context.skills ?? skills)
      setGitBranch(result.context.gitBranch)
      setContextPercent(result.context.contextPercent)
      setContextBudget(result.context.contextBudget)
      setThinkingEffort(result.context.thinkingEffort ?? thinkingEffort)
      setPermissionMode(result.context.permissionMode ?? permissionMode)
      setAgentMode(result.context.agentMode ?? agentMode)
      setItems((current) => [
        ...current.map((item) => item.kind === 'message' && item.message.id === optimisticId
          ? {
              kind: 'message' as const, id: `message-${result.userMessage.id}`, message: result.userMessage,
              ...(item.mode ? {mode: item.mode} : {}),
            }
          : item),
        {kind: 'message', id: `message-${result.assistantMessage.id}`, message: result.assistantMessage},
      ])
      setFiles([]); setReferences([]); setSelectedSkill(undefined); setNotice('')
    }).catch((error: unknown) => {
      if (!runStarted) setItems((current) => current.filter((item) => item.id !== `message-${optimisticId}`))
      setNotice((error as Error).message)
    }).finally(() => {
      setActive(undefined); setBusy(false)
    })
  }

  const submit = (raw: string) => {
    const value = raw.trim()
    const [rawCommand = ''] = value.split(/\s+/u, 1)
    const argument = value.slice(rawCommand.length).trim()
    const normalizedCommand = rawCommand.toLocaleLowerCase()
    const command = normalizedCommand === '/folk' ? '/fork' : normalizedCommand
    const skillCommand = commandOptions.find((item) => item.name === command && item.skill)
    if (skillCommand?.skill) {
      const skillArguments = value.slice(rawCommand.length).trim()
      if (skillArguments) startPrompt(skillArguments, skillCommand.skill)
      else {
        setSelectedSkill(skillCommand.skill)
        setDraft('')
        setNotice(`已选择 Skill · ${skillCommand.skill}`)
      }
      return
    }
    if (command === '/exit') return exit()
    if (command === '/help') { setDraft(''); setMode('help'); return }
    if (command === '/context') { setDraft(''); setMode('context'); return }
    if (command === '/clear') {
      if (!navigation.conversation) { setDraft(''); setNotice('当前没有可清空的会话'); return }
      setDraft(''); setPickerKind('clear'); setMode('picker'); return
    }
    if (command === '/rename') {
      if (!navigation.conversation) setNotice('当前没有可重命名的会话')
      else if (!argument) setNotice('用法：/rename <名称>')
      else runConversationAction('重命名会话', onRename ? () => onRename(argument) : undefined)
      setDraft(''); return
    }
    if (command === '/compact') {
      if (!navigation.conversation) setNotice('当前没有可压缩的会话')
      else runConversationAction('压缩上下文', onCompact)
      setDraft(''); return
    }
    const preferenceCommand = ({'/permission': 'permission', '/thinking': 'thinking', '/mode': 'agent'} as const)[command as '/permission' | '/thinking' | '/mode']
    if (preferenceCommand && argument) {
      const option = preferenceItems[preferenceCommand].find((item) => item.id === argument)
      if (!option) setNotice(`无效选项：${argument}`)
      else {
        setDraft(''); select(option)
      }
      return
    }
    const pickerCommands: Record<string, PickerItem['kind']> = {
      '/project': 'project', '/session': 'conversation', '/conversation': 'conversation', '/model': 'profile',
      '/permission': 'permission', '/thinking': 'thinking', '/mode': 'agent',
    }
    const nextPickerKind = pickerCommands[command]
    if (nextPickerKind) {
      setDraft(''); setPickerKind(nextPickerKind); setMode('picker')
      return
    }
    if (command === '/new') { createConversation(argument || undefined); return }
    if (command === '/home') { returnHome(); return }
    if (command === '/fork') {
      const run = argument
        ? historyRuns.find((item) => item.id === argument)
        : historyRuns[0]
      if (run) forkConversation(run.id)
      else setNotice(argument ? '当前会话中找不到该运行' : '当前会话没有可分叉的终态运行')
      setDraft('')
      return
    }
    if (command === '/revert') {
      const run = argument ? historyRuns.find((item) => item.id === argument) : undefined
      if (run) chooseRollback(run.id)
      else if (argument) setNotice('当前会话中找不到该运行')
      else if (historyRuns.length) setRunAction({stage: 'target'})
      else setNotice('当前会话没有可回退的历史检查点')
      setDraft('')
      return
    }
    if (value === '/details') {
      setDetails(!details)
      setNotice(`全部工具详情已${details ? '折叠' : '展开'}`)
      setDraft('')
      return
    }
    if (value === '/cancel') {
      if (active?.runId && onCancel) {
        setNotice('正在取消运行…')
        void onCancel(active.runId).catch((error: unknown) => setNotice((error as Error).message))
      }
      else setNotice('当前没有活动运行')
      setDraft('')
      return
    }
    if (value.startsWith('/attach ')) { setResumeRunId(value.slice(8).trim()); setDraft(''); return }
    if (value === '/attach') { setNotice('用法：/attach <run-id>'); return }
    if (value.startsWith('/ref ')) {
      try {
        setReferences((current) => [...current, parseReference(value.slice(5).trim())])
        setDraft('')
      } catch (error) { setNotice((error as Error).message) }
      return
    }
    if (value === '/ref') { setNotice('用法：/ref <目录|kb:id|folder:kb:folder>'); return }
    if (value === '/clear-scope') {
      setFiles([]); setReferences([]); setDraft(''); setNotice('')
      return
    }
    if (value.startsWith('/')) {
      setNotice(`未知命令：${value.split(/\s/u, 1)[0]}（输入 / 查看可用命令）`)
      setDraft('')
      return
    }
    startPrompt(value)
  }

  return (
    <Box flexDirection="column" paddingX={1}>
      {mode === 'chat' && !navigation.conversation && items.length === 0 && !active && !approval && !runAction
        && <Box justifyContent="center"><WelcomePanel navigation={navigation} theme={theme} narrow={narrow} /></Box>}
      {mode === 'chat' && <Transcript items={items} theme={theme} details={details} {...(active ? {active} : {})} />}
      {approval && <ApprovalPrompt key={approval.id} approval={approval} theme={theme} onDecision={decideApproval} />}
      {runAction?.stage === 'target' && <RunPicker runs={historyRuns} theme={theme} onSelect={chooseRollback} onCancel={() => setRunAction(undefined)} />}
      {runAction?.stage === 'rollback' && <RollbackPrompt runId={runAction.runId} theme={theme} onSelect={(rollbackMode) => rollbackConversation(runAction.runId, rollbackMode)} onCancel={() => setRunAction(undefined)} />}
      {mode === 'picker' ? (
        <Picker title={pickerTitle} items={visiblePickerItems} {...(currentPickerId ? {currentId: currentPickerId} : {})} theme={theme} active={!busy} onSelect={select} onCancel={() => { setPickerKind(undefined); setMode('chat') }} />
      ) : mode === 'help' ? (
        <Box flexDirection="column" marginTop={1}><TerminalMarkdown text={help} theme={theme} /><Text dimColor>按 Esc 返回</Text></Box>
      ) : mode === 'context' ? (
        <ContextPanel {...(contextBudget ? {budget: contextBudget} : {})} theme={theme} />
      ) : !approval && !runAction && hasStatus && (
        <Box flexDirection="column" marginTop={1}>
          {!navigation.project && <Text {...inkColor(theme.warning)}>尚无项目，请先使用 my-rag project create 创建项目。</Text>}
          {navigation.project && !navigation.conversation && <Text dimColor>当前项目没有对话。</Text>}
          {notice && <Text {...inkColor(theme.danger)}>! {notice}</Text>}
          {(files.length > 0 || references.length > 0) && <Text {...inkColor(theme.secondary)}>待发送 · {files.length} 个附件 · {references.length} 个引用（/clear-scope 清除）</Text>}
          {busy && !active && <Text {...inkColor(theme.accent)}>● 正在处理…</Text>}
        </Box>
      )}
      {mode === 'chat' && !approval && !runAction && <Composer
        theme={theme} active={Boolean(onPrompt) && !busy} value={draft}
        allowEmpty={files.length > 0} commands={commandOptions} resources={resources} status={composerStatus}
        {...(selectedSkill ? {selectedSkill} : {})} onChange={setDraft} onSubmit={submit}
        onResource={addResource} onPasteFiles={addPastedFiles} onClearSkill={() => setSelectedSkill(undefined)}
      />}
    </Box>
  )
}
