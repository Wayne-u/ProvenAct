import {useEffect, useMemo, useRef, useState} from 'react'
import {Box, Text, useApp, useInput, useWindowSize} from 'ink'

import {parseReference, type ApprovalDecision, type RevertCheckpoint, type ToolApproval} from '../domain/chat.js'
import type {AgentMode} from '../core/config.js'
import type {StreamState} from '../domain/runSession.js'
import type {CollectionData, CollectionKind, ManagerData, ManagerKind} from '../domain/management.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {Composer} from './Composer.js'
import {commandsForSkills} from './CommandMenu.js'
import {ContextPanel} from './ContextPanel.js'
import {Picker, type PickerItem} from './Picker.js'
import {preferenceItems, type PreferenceContext, type PreferenceKind} from './preferences.js'
import {RollbackPrompt, runChoices, RunPicker} from './RunActionPrompt.js'
import type {ComposerStatus} from './StatusBar.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript} from './Transcript.js'
import {createTheme, inkColor} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'
import {buildPickerItems, helpText, pickerTitle, selectedPickerId, visiblePickerItems} from './appView.js'
import {ManagementPanel} from './ManagementPanel.js'
import {CollectionPicker} from './CollectionPicker.js'
import {messageItems, optimisticUserMessage, retainedEvent} from './appTimeline.js'
import type {AppContext, AppProps, ApprovalRequest, RollbackMode, StreamUpdate} from './AppContracts.js'
import {useComposerScope} from './useComposerScope.js'

type RunAction = {stage: 'target'; selectedRunId?: string} | {stage: 'rollback'; checkpoint: RevertCheckpoint}

export function App({
  initial, themeMode, toolDetails, onProject, onConversation, onProfile, onNewConversation,
  onHome, onPreference, onRename, onClear, onCompact, onFork, onRollback, onOpenRevert,
  onOpenManager, onManageAction, onOpenCollection, onCollectionAction,
  onPrompt, onShell, onResume, onCancel,
}: AppProps) {
  const {exit} = useApp()
  const {columns} = useWindowSize()
  const theme = useMemo(() => createTheme(themeMode), [themeMode])
  const [navigation, setNavigation] = useState(initial.navigation)
  const [items, setItems] = useState(() => messageItems(
    initial.messages, initial.events, initial.navigation.conversation?.agent_mode ?? initial.agentMode,
  ))
  const [resumeRunId, setResumeRunId] = useState(initial.activeRunId)
  const [mode, setMode] = useState<'chat' | 'picker' | 'help' | 'manage' | 'collection'>('chat')
  const [contextVisible, setContextVisible] = useState(false)
  const [managerData, setManagerData] = useState<ManagerData>()
  const [collectionData, setCollectionData] = useState<CollectionData>()
  const [pickerKind, setPickerKind] = useState<PickerItem['kind']>()
  const [draft, setDraft] = useState('')
  const [inputMode, setInputMode] = useState<'chat' | 'shell'>('chat')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [active, setActive] = useState<StreamState>()
  const [approval, setApproval] = useState<ToolApproval>()
  const [runAction, setRunAction] = useState<RunAction>()
  const [checkpoints, setCheckpoints] = useState<RevertCheckpoint[]>([])
  const [details, setDetails] = useState(toolDetails)
  const [resources, setResources] = useState(initial.resources ?? [])
  const [skills, setSkills] = useState(initial.skills ?? [])
  const [gitBranch, setGitBranch] = useState(initial.gitBranch)
  const [contextPercent, setContextPercent] = useState(initial.contextPercent)
  const [contextBudget, setContextBudget] = useState(initial.contextBudget)
  const [thinkingEffort, setThinkingEffort] = useState(initial.thinkingEffort ?? 'medium')
  const [permissionMode, setPermissionMode] = useState(initial.permissionMode ?? 'ask')
  const [agentMode, setAgentMode] = useState(initial.agentMode ?? 'default')
  const {
    files, references, selectedSkill, contextItems,
    setFiles, setReferences, setSelectedSkill,
    addResource, addPastedFiles, removeContextItem, clear: clearContext,
  } = useComposerScope(resources, setNotice)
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
  const help = useMemo(() => helpText(commandOptions), [commandOptions])
  const composerStatus: ComposerStatus = {
    model: navigation.profile?.model ?? '未选择模型',
    thinking: thinkingEffort,
    ...(navigation.project?.root_path ? {projectPath: navigation.project.root_path} : {}),
    ...(gitBranch ? {gitBranch} : {}),
    permission: permissionMode,
    ...(contextPercent !== undefined ? {contextPercent} : {}),
    agentMode,
    inputMode,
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
  const applyRunContext = (context: AppContext) => {
    setNavigation(context.navigation)
    setResources(context.resources ?? [])
    setSkills(context.skills ?? [])
    setGitBranch(context.gitBranch)
    setContextPercent(context.contextPercent)
    setContextBudget(context.contextBudget)
    setThinkingEffort(context.thinkingEffort ?? 'medium')
    setPermissionMode(context.permissionMode ?? 'ask')
    setAgentMode(context.agentMode ?? 'default')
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
      const preservedDraft = draft
      setDetails((current) => !current)
      queueMicrotask(() => setDraft(preservedDraft))
      return
    }
    if (approval || runAction) return
    if (inputMode === 'chat' && key.escape && contextVisible) {
      setContextVisible(false)
      return
    }
    if (inputMode === 'shell' && key.escape && !busy) {
      setInputMode('chat'); setDraft(''); setNotice('')
      return
    }
    if (inputMode === 'shell' && !draft && (key.backspace || key.delete) && !busy) {
      setInputMode('chat'); setNotice('')
      return
    }
    if (inputMode === 'chat' && key.shift && key.tab && !busy && !preferenceSaving.current && onPreference) {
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
  useInput((_input, key) => key.escape && setMode('chat'), {isActive: mode === 'help'})

  const switchContext = (action: () => Promise<AppContext>, actionNotice: string) => {
    setPickerKind(undefined); setMode('chat'); setNotice(actionNotice); setBusy(true)
    void action().then((next) => {
      applyContext(next); setNotice(next.notice ?? '')
    }).catch((error: unknown) => {
      setNotice((error as Error).message)
    }).finally(() => setBusy(false))
  }

  const select = (item: PickerItem) => {
    if (busy) return
    if (item.kind === 'clear' && item.id === 'cancel') {
      setPickerKind(undefined); setMode('chat'); return
    }
    if (onPreference && ['agent', 'permission', 'thinking'].includes(item.kind)) {
      if (preferenceSaving.current) return
      const previous = {agentMode, permissionMode, thinkingEffort}
      if (item.kind === 'agent') setAgentMode(item.id as AgentMode)
      else if (item.kind === 'permission') setPermissionMode(item.id as typeof permissionMode)
      else setThinkingEffort(item.id as typeof thinkingEffort)
      setPickerKind(undefined); setMode('chat'); setNotice('')
      preferenceSaving.current = true
      void onPreference(item.kind as PreferenceKind, item.id).then((next) => {
        applyPreference(next)
      }).catch((error: unknown) => {
        setAgentMode(previous.agentMode); setPermissionMode(previous.permissionMode)
        setThinkingEffort(previous.thinkingEffort); setNotice((error as Error).message)
      }).finally(() => { preferenceSaving.current = false })
      return
    }
    const action = item.kind === 'project' ? () => onProject(item.id)
      : item.kind === 'conversation' ? () => onConversation(item.id)
        : item.kind === 'profile' ? () => onProfile(item.id)
          : item.kind === 'clear' ? onClear : undefined
    if (!action) return
    const actionNotice = item.kind === 'clear' ? '正在清空会话…'
      : `正在切换${item.kind === 'project' ? '项目' : item.kind === 'conversation' ? '会话' : '模型'}…`
    switchContext(action, actionNotice)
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

  const chooseRollback = (checkpoint: RevertCheckpoint) => setRunAction({stage: 'rollback', checkpoint})
  const rollbackConversation = (runId: string, rollbackMode: RollbackMode) => {
    if (!onRollback || busy) return
    setRunAction(undefined); setBusy(true); setDraft(''); setNotice('正在回退检查点…')
    void onRollback(runId, rollbackMode).then((next) => {
      applyContext(next)
      setNotice(next.notice ?? '回退完成')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  const openRevert = (runId?: string) => {
    if (!navigation.conversation) { setNotice('当前没有可回退的会话'); setDraft(''); return }
    if (!onOpenRevert || busy) return
    setBusy(true); setDraft(''); setNotice('正在读取检查点…')
    void onOpenRevert().then((runs) => {
      setCheckpoints(runs)
      const selected = runId ? runs.find((item) => item.run_id === runId) : undefined
      if (selected) chooseRollback(selected)
      else if (runId) setNotice('当前会话中找不到该检查点')
      else if (runs.length) { setRunAction({stage: 'target'}); setNotice('') }
      else setNotice('当前会话没有可回退的历史检查点')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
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
      applyRunContext(result.context)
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

  const startShell = (command: string) => {
    if (!onShell) return
    const optimisticId = `pending-shell-${Date.now()}`
    const optimistic = {
      ...optimisticUserMessage(optimisticId, `!${command}`, [], [], resources),
      run_kind: 'manual_shell' as const,
    }
    setItems((current) => [...current, {
      kind: 'message', id: `message-${optimisticId}`, message: optimistic, mode: 'shell',
    }])
    setBusy(true); setDraft(''); setNotice('')
    let runStarted = false
    const handleUpdate: StreamUpdate = (state) => {
      runStarted = true
      updateStream(state)
    }
    void onShell(command, handleUpdate).then((result) => {
      applyRunContext(result.context)
      setItems((current) => [
        ...current.map((item) => item.kind === 'message' && item.message.id === optimisticId
          ? {kind: 'message' as const, id: `message-${result.userMessage.id}`, message: result.userMessage, mode: 'shell' as const}
          : item),
        {kind: 'message', id: `message-${result.assistantMessage.id}`, message: result.assistantMessage},
      ])
      setNotice('')
    }).catch((error: unknown) => {
      if (!runStarted) {
        setItems((current) => current.filter((item) => item.id !== `message-${optimisticId}`))
        setDraft(command)
      }
      setNotice((error as Error).message)
    }).finally(() => {
      setActive(undefined); setBusy(false)
    })
  }

  const changeDraft = (value: string) => {
    if (inputMode === 'chat' && value === '!') {
      setInputMode('shell'); setDraft(''); setNotice('')
      return
    }
    setDraft(value)
  }

  const submit = (raw: string) => {
    const value = raw.trim()
    if (inputMode === 'shell') {
      if (value) startShell(value)
      return
    }
    if (value.startsWith('!')) {
      const command = value.slice(1).trim()
      if (command) startShell(command)
      else setInputMode('shell')
      setDraft('')
      return
    }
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
    if (command === '/context') { setDraft(''); setContextVisible((current) => !current); return }
    const managerKind = ({'/skills': 'skills', '/knowledge': 'knowledge'} as const)[
      command as '/skills' | '/knowledge'
    ]
    if (managerKind) { openManager(managerKind); return }
    const collectionKind = ({
      '/project': 'project',
      '/session': 'conversation', '/conversation': 'conversation',
    } as const)[command as '/project' | '/session' | '/conversation']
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
      openRevert(argument || undefined)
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
      clearContext(); setDraft(''); setNotice('')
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
      {mode === 'chat' && navigation.conversation && <Text dimColor>Ctrl+O {details ? '折叠' : '展开'}工具详情</Text>}
      {mode === 'chat' && contextVisible && <ContextPanel {...(contextBudget ? {budget: contextBudget} : {})} theme={theme} />}
      {approval && <ApprovalPrompt key={approval.id} approval={approval} theme={theme} onDecision={decideApproval} />}
      {runAction?.stage === 'target' && <RunPicker
        runs={checkpoints} theme={theme} {...(runAction.selectedRunId ? {initialRunId: runAction.selectedRunId} : {})}
        onSelect={chooseRollback} onCancel={() => setRunAction(undefined)}
      />}
      {runAction?.stage === 'rollback' && <RollbackPrompt
        checkpoint={runAction.checkpoint} theme={theme}
        onSelect={(rollbackMode) => rollbackConversation(runAction.checkpoint.run_id, rollbackMode)}
        onBack={() => setRunAction({stage: 'target', selectedRunId: runAction.checkpoint.run_id})}
      />}
      {mode === 'picker' ? (
        <Picker title={pickerTitle(pickerKind)} items={shownPickerItems} {...(currentPickerId ? {currentId: currentPickerId} : {})} theme={theme} active={!busy} onSelect={select} onCancel={() => { setPickerKind(undefined); setMode('chat') }} />
      ) : mode === 'help' ? (
        <Box flexDirection="column" marginTop={1}><TerminalMarkdown text={help} theme={theme} /><Text dimColor>按 Esc 返回</Text></Box>
      ) : mode === 'manage' && managerData && onManageAction ? (
        <ManagementPanel initial={managerData} theme={theme} onAction={onManageAction} onContext={applyContext} onClose={() => setMode('chat')} />
      ) : mode === 'collection' && collectionData && onCollectionAction ? (
        <CollectionPicker
          initial={collectionData} theme={theme} onAction={onCollectionAction} onContext={applyContext}
          onSelect={(id) => switchContext(
            collectionData.kind === 'project' ? () => onProject(id) : () => onConversation(id),
            `正在切换${collectionData.kind === 'project' ? '项目' : '会话'}…`,
          )} onClose={() => setMode('chat')}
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
        theme={theme} active={Boolean(inputMode === 'shell' ? onShell : onPrompt) && !busy} value={draft}
        inputMode={inputMode}
        allowEmpty={files.length > 0} commands={commandOptions} resources={resources} status={composerStatus}
        contextItems={contextItems} onChange={changeDraft} onSubmit={submit}
        onResource={addResource} onPasteFiles={addPastedFiles} onRemoveContext={removeContextItem}
      />}
    </Box>
  )
}
