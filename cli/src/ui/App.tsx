import {useEffect, useMemo, useRef, useState} from 'react'
import {Box, Text, useApp, useInput, useWindowSize} from 'ink'

import {parseReference, type ApprovalDecision, type ContextBudget, type Message, type RunEvent, type RunReference, type ToolApproval} from '../domain/chat.js'
import {droppedFilePaths, type ResourceItem} from '../domain/resources.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {SkillSummary} from '../core/schemas.js'
import type {StreamState} from '../domain/runSession.js'
import type {
  CollectionAction, CollectionData, CollectionKind, ManagerAction, ManagerData, ManagerKind,
} from '../domain/management.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {Composer, composerContextItems, type ComposerContextItem} from './Composer.js'
import {commandsForSkills} from './CommandMenu.js'
import {ContextPanel} from './ContextPanel.js'
import {Picker, type PickerItem} from './Picker.js'
import {preferenceItems, type PreferenceContext, type PreferenceKind} from './preferences.js'
import {RollbackPrompt, runChoices, RunPicker} from './RunActionPrompt.js'
import type {ComposerStatus} from './StatusBar.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript} from './Transcript.js'
import {createTheme, inkColor, type ThemeMode} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'
import {buildPickerItems, helpText, pickerTitle, selectedPickerId, visiblePickerItems} from './appView.js'
import {ManagementPanel} from './ManagementPanel.js'
import {CollectionPicker} from './CollectionPicker.js'
import {messageItems, optimisticUserMessage, retainedEvent} from './appTimeline.js'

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
type RunAction = {stage: 'target'} | {stage: 'rollback'; runId: string}

export function App({
  initial, themeMode, toolDetails, onProject, onConversation, onProfile, onNewConversation,
  onHome, onPreference, onRename, onClear, onCompact, onFork, onRollback,
  onOpenManager, onManageAction, onOpenCollection, onCollectionAction,
  onPrompt, onResume, onCancel,
}: {
  initial: AppContext
  themeMode: ThemeMode
  toolDetails: boolean
  onProject: (id: string) => Promise<AppContext>
  onConversation: (id: string) => Promise<AppContext>
  onProfile: (id: string) => Promise<AppContext>
  onNewConversation?: (title?: string) => Promise<AppContext>
  onHome?: () => Promise<AppContext>
  onPreference?: (kind: PreferenceKind, value: string) => Promise<PreferenceContext>
  onRename?: (title: string) => Promise<AppContext>
  onClear?: () => Promise<AppContext>
  onCompact?: () => Promise<AppContext>
  onFork?: (runId: string) => Promise<AppContext>
  onRollback?: (runId: string, mode: RollbackMode) => Promise<AppContext>
  onOpenManager?: (kind: ManagerKind) => Promise<{data: ManagerData; context: AppContext}>
  onManageAction?: (action: ManagerAction, kind: ManagerKind) => Promise<{data: ManagerData; context: AppContext}>
  onOpenCollection?: (kind: CollectionKind) => Promise<{data: CollectionData; context: AppContext}>
  onCollectionAction?: (action: CollectionAction) => Promise<{data: CollectionData; context: AppContext}>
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
  const [mode, setMode] = useState<'chat' | 'picker' | 'help' | 'context' | 'manage' | 'collection'>('chat')
  const [managerData, setManagerData] = useState<ManagerData>()
  const [collectionData, setCollectionData] = useState<CollectionData>()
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
    || (busy && !active)
  const approvalResolver = useRef<(decision: ApprovalDecision) => void>(undefined)
  const resuming = useRef(false)
  const preferenceSaving = useRef(false)
  const pickerItems = useMemo(() => buildPickerItems(navigation), [navigation])
  const shownPickerItems = visiblePickerItems(pickerKind, pickerItems)
  const currentPickerId = selectedPickerId(pickerKind, navigation, permissionMode, thinkingEffort, agentMode)
  const historyRuns = useMemo(() => runChoices(items), [items])
  const commandOptions = useMemo(() => commandsForSkills(skills), [skills])
  const contextItems = useMemo(() => composerContextItems(selectedSkill, files, references, resources), [selectedSkill, files, references, resources])
  const help = useMemo(() => helpText(commandOptions), [commandOptions])
  const composerStatus: ComposerStatus = {
    model: navigation.profile?.model ?? '未选择模型',
    thinking: navigation.conversation && !navigation.conversation.thinking_enabled ? 'off' : navigation.conversation?.thinking_effort ?? thinkingEffort,
    ...(navigation.project?.root_path ? {projectPath: navigation.project.root_path} : {}),
    ...(gitBranch ? {gitBranch} : {}),
    permission: navigation.conversation?.permission_mode ?? permissionMode,
    ...(contextPercent !== undefined ? {contextPercent} : {}),
    agentMode,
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
  const applyPreference = (context: PreferenceContext) => {
    setNavigation(context.navigation)
    setThinkingEffort(context.thinkingEffort)
    setPermissionMode(context.permissionMode)
    setAgentMode(context.agentMode)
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
    if (key.shift && key.tab && !busy && !preferenceSaving.current && onPreference) {
      const nextMode = agentMode === 'plan' ? 'default' : 'plan'
      const previousMode = agentMode
      setAgentMode(nextMode); setNotice(''); preferenceSaving.current = true
      void onPreference('agent', nextMode).then((next) => {
        setAgentMode(next.agentMode)
      }).catch((error: unknown) => {
        setAgentMode(previousMode); setNotice((error as Error).message)
      }).finally(() => { preferenceSaving.current = false })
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
    if (onPreference && item.kind === 'agent') {
      if (preferenceSaving.current) return
      const previousMode = agentMode
      setAgentMode(item.id as AgentMode); setPickerKind(undefined); setMode('chat'); setNotice('')
      preferenceSaving.current = true
      void onPreference('agent', item.id).then((next) => {
        setAgentMode(next.agentMode)
      }).catch((error: unknown) => {
        setAgentMode(previousMode); setNotice((error as Error).message)
      }).finally(() => { preferenceSaving.current = false })
      return
    }
    if (onPreference && ['permission', 'thinking'].includes(item.kind)) {
      setBusy(true)
      void onPreference(item.kind as PreferenceKind, item.id).then((next) => {
        applyPreference(next); setPickerKind(undefined); setMode('chat'); setNotice('')
      }).catch((error: unknown) => {
        setNotice((error as Error).message); setPickerKind(undefined); setMode('chat')
      }).finally(() => setBusy(false))
      return
    }
    const action = item.kind === 'project' ? () => onProject(item.id)
      : item.kind === 'conversation' ? () => onConversation(item.id)
        : item.kind === 'profile' ? () => onProfile(item.id)
          : item.kind === 'clear' ? onClear : undefined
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

  const openManager = (kind: ManagerKind) => {
    if (!onOpenManager || busy) return
    setBusy(true); setDraft(''); setNotice('')
    void onOpenManager(kind).then((result) => {
      applyContext(result.context); setManagerData(result.data); setMode('manage')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  const openCollection = (kind: CollectionKind) => {
    if (!onOpenCollection || busy) return
    setBusy(true); setDraft(''); setNotice('')
    void onOpenCollection(kind).then((result) => {
      applyContext(result.context); setCollectionData(result.data); setMode('collection')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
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
      setNotice('')
      return
    }
    const key = JSON.stringify(resource.reference)
    if (references.some((item) => JSON.stringify(item) === key)) return setNotice('该引用已添加')
    setReferences((current) => [...current, resource.reference])
    setNotice('')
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
    setNotice('')
    return true
  }

  const removeContextItem = (item: ComposerContextItem) => {
    if (item.kind === 'skill') setSelectedSkill(undefined)
    else if (item.kind === 'file') setFiles((current) => current.filter((path) => `file:${path}` !== item.id))
    else setReferences((current) => current.filter((reference) => `reference:${JSON.stringify(reference)}` !== item.id))
    setNotice('')
  }

  const startPrompt = (value: string, requestedSkill = selectedSkill) => {
    if (!onPrompt) return
    const optimisticId = `pending-${Date.now()}`
    const submittedFiles = files
    const submittedReferences = references
    const optimistic = optimisticUserMessage(optimisticId, value, submittedFiles, submittedReferences, resources)
    const promptMode = agentMode
    setItems((current) => [...current, {
      kind: 'message', id: `message-${optimisticId}`, message: optimistic, mode: promptMode,
    }])
    setBusy(true); setDraft(''); setFiles([]); setReferences([]); setSelectedSkill(undefined); setNotice('')
    let runStarted = false
    const handleUpdate: StreamUpdate = (state) => {
      runStarted = true
      updateStream(state)
    }
    void onPrompt(value, submittedFiles, submittedReferences, handleUpdate, requestApproval, requestedSkill).then((result) => {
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
      setNotice('')
    }).catch((error: unknown) => {
      if (!runStarted) {
        setItems((current) => current.filter((item) => item.id !== `message-${optimisticId}`))
        setDraft(value); setFiles(submittedFiles); setReferences(submittedReferences); setSelectedSkill(requestedSkill)
      }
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
    const command = normalizedCommand === '/folk' ? '/fork' : normalizedCommand === '/kb' ? '/knowledge' : normalizedCommand
    const skillCommand = commandOptions.find((item) => item.name === command && item.skill)
    if (skillCommand?.skill) {
      const skillArguments = value.slice(rawCommand.length).trim()
      if (skillArguments) startPrompt(skillArguments, skillCommand.skill)
      else {
        setSelectedSkill(skillCommand.skill)
        setDraft('')
        setNotice('')
      }
      return
    }
    if (command === '/exit') return exit()
    if (command === '/help') { setDraft(''); setMode('help'); return }
    if (command === '/context') { setDraft(''); setMode('context'); return }
    const managerKind = ({'/skills': 'skills', '/knowledge': 'knowledge'} as const)[
      command as '/skills' | '/knowledge'
    ]
    if (managerKind) { openManager(managerKind); return }
    const collectionKind = ({
      '/project': 'project', '/manage': 'project',
      '/session': 'conversation', '/conversation': 'conversation', '/archive': 'conversation', '/delete': 'conversation',
    } as const)[command as '/project' | '/manage' | '/session' | '/conversation' | '/archive' | '/delete']
    if (collectionKind) { openCollection(collectionKind); return }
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
      '/model': 'profile', '/permission': 'permission', '/thinking': 'thinking', '/mode': 'agent',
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
      setFiles([]); setReferences([]); setSelectedSkill(undefined); setDraft(''); setNotice('')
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
        && <Box justifyContent="center"><WelcomePanel
          navigation={navigation} theme={theme} narrow={narrow} columns={columns} skills={skills}
          {...(gitBranch ? {gitBranch} : {})}
          thinkingEffort={thinkingEffort} permissionMode={permissionMode} agentMode={agentMode}
        /></Box>}
      {mode === 'chat' && <Transcript items={items} theme={theme} details={details} {...(active ? {active} : {})} />}
      {approval && <ApprovalPrompt key={approval.id} approval={approval} theme={theme} onDecision={decideApproval} />}
      {runAction?.stage === 'target' && <RunPicker runs={historyRuns} theme={theme} onSelect={chooseRollback} onCancel={() => setRunAction(undefined)} />}
      {runAction?.stage === 'rollback' && <RollbackPrompt runId={runAction.runId} theme={theme} onSelect={(rollbackMode) => rollbackConversation(runAction.runId, rollbackMode)} onCancel={() => setRunAction(undefined)} />}
      {mode === 'picker' ? (
        <Picker title={pickerTitle(pickerKind)} items={shownPickerItems} {...(currentPickerId ? {currentId: currentPickerId} : {})} theme={theme} active={!busy} onSelect={select} onCancel={() => { setPickerKind(undefined); setMode('chat') }} />
      ) : mode === 'help' ? (
        <Box flexDirection="column" marginTop={1}><TerminalMarkdown text={help} theme={theme} /><Text dimColor>按 Esc 返回</Text></Box>
      ) : mode === 'context' ? (
        <ContextPanel {...(contextBudget ? {budget: contextBudget} : {})} theme={theme} />
      ) : mode === 'manage' && managerData && onManageAction ? (
        <ManagementPanel initial={managerData} theme={theme} onAction={onManageAction} onContext={applyContext} onClose={() => setMode('chat')} />
      ) : mode === 'collection' && collectionData && onCollectionAction ? (
        <CollectionPicker
          initial={collectionData} theme={theme} onAction={onCollectionAction} onContext={applyContext}
          onSelect={collectionData.kind === 'project' ? onProject : onConversation} onClose={() => setMode('chat')}
        />
      ) : !approval && !runAction && hasStatus && (
        <Box flexDirection="column" marginTop={1}>
          {!active && !navigation.project && <Text {...inkColor(theme.warning)}>当前目录尚未创建项目，发送第一条消息时会自动创建。</Text>}
          {!active && navigation.project && !navigation.conversation && <Text dimColor>当前项目没有对话。</Text>}
          {notice && <Text {...inkColor(theme.danger)}>! {notice}</Text>}
          {busy && !active && <Text {...inkColor(theme.accent)}>● 正在处理…</Text>}
        </Box>
      )}
      {mode === 'chat' && !approval && !runAction && <Composer
        theme={theme} active={Boolean(onPrompt) && !busy} value={draft}
        allowEmpty={files.length > 0} commands={commandOptions} resources={resources} status={composerStatus}
        contextItems={contextItems} onChange={setDraft} onSubmit={submit}
        onResource={addResource} onPasteFiles={addPastedFiles} onRemoveContext={removeContextItem}
      />}
    </Box>
  )
}
