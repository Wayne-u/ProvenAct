import {useEffect, useMemo, useRef, useState} from 'react'
import {Box, Text, useApp, useWindowSize} from 'ink'
import {type ApprovalDecision, type RevertCheckpoint, type ToolApproval} from '../domain/chat.js'
import type {AgentMode} from '../core/config.js'
import type {StreamState} from '../domain/runSession.js'
import type {CollectionData, CollectionKind, ManagerData, ManagerKind} from '../domain/management.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {BackgroundTasksPanel} from './BackgroundTasksPanel.js'
import {Composer} from './Composer.js'
import {FollowUpStrip} from './FollowUpQueue.js'
import {commandsForSkills} from './CommandMenu.js'
import {ContextPanel} from './ContextPanel.js'
import {Picker, type PickerItem} from './Picker.js'
import {type PreferenceContext, type PreferenceKind} from './preferences.js'
import {RollbackPrompt, runChoices, RunPicker} from './RunActionPrompt.js'
import type {ComposerStatus} from './StatusBar.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {TranscriptViewport} from './TranscriptViewport.js'
import {createTheme, inkColor} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'
import {buildPickerItems, helpText, pickerTitle, selectedPickerId, visiblePickerItems} from './appView.js'
import {ManagementPanel} from './ManagementPanel.js'
import {CollectionPicker} from './CollectionPicker.js'
import {LiveProcessBar} from './LiveProcessBar.js'
import {composerHistory, messageItems, optimisticUserMessage, retainedEvent} from './appTimeline.js'
import type {AppContext, AppProps, ApprovalRequest, ApprovalResolution, RollbackMode, StreamUpdate} from './AppContracts.js'
import {useComposerScope} from './useComposerScope.js'
import {useAppFollowUps} from './useAppFollowUps.js'
import {useAgentModePreference} from './useAgentModePreference.js'
import {useKeyInput} from './useKeyInput.js'
import {handleAppCommand} from './appCommands.js'
type RunAction = {stage: 'target'; selectedRunId?: string} | {stage: 'rollback'; checkpoint: RevertCheckpoint}
const nextDetailLevel = (current: 0 | 1 | 2): 0 | 1 | 2 => current === 0 ? 1 : current === 1 ? 2 : 0
const detailHint = (level: 0 | 1 | 2): string => level === 0 ? '摘要' : level === 1 ? '详情' : '收起'
export function App({
  initial, themeMode, toolDetails, alternateScroll = false, mouseScroll = false, onScrollMode,
  onProject, onConversation, onProfile, onNewConversation, onHome, onPreference, onRename, onClear,
  onCompact, onFork, onRollback, onOpenRevert, onOpenManager, onManageAction, onOpenCollection, onCollectionAction,
  onTasks, onTaskOutput, onToolOutput, onStopTask, followUpActions, onPrompt, onShell, onResume, onCancel,
}: AppProps) {
  const {exit} = useApp()
  const {columns, rows} = useWindowSize()
  const theme = useMemo(() => createTheme(themeMode), [themeMode])
  const [navigation, setNavigation] = useState(initial.navigation)
  const [items, setItems] = useState(() => messageItems(initial.messages, initial.events,
    initial.navigation.conversation?.agent_mode ?? initial.agentMode))
  const [resumeRunId, setResumeRunId] = useState(initial.activeRunId)
  const [mode, setMode] = useState<'chat' | 'picker' | 'help' | 'manage' | 'collection' | 'tasks'>('chat')
  const [contextVisible, setContextVisible] = useState(false)
  const [managerData, setManagerData] = useState<ManagerData>()
  const [collectionData, setCollectionData] = useState<CollectionData>()
  const [pickerKind, setPickerKind] = useState<PickerItem['kind']>()
  const [draft, setDraft] = useState('')
  const [inputMode, setInputMode] = useState<'chat' | 'shell'>('chat')
  const [composerMenu, setComposerMenu] = useState(false)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [active, setActive] = useState<StreamState>()
  const [approval, setApproval] = useState<ToolApproval>()
  const [approvalFocused, setApprovalFocused] = useState(true)
  const [runAction, setRunAction] = useState<RunAction>()
  const [checkpoints, setCheckpoints] = useState<RevertCheckpoint[]>([])
  const [detailLevel, setDetailLevel] = useState<0 | 1 | 2>(toolDetails ? 1 : 0)
  const [resources, setResources] = useState(initial.resources ?? [])
  const [skills, setSkills] = useState(initial.skills ?? [])
  const [gitBranch, setGitBranch] = useState(initial.gitBranch)
  const [contextPercent, setContextPercent] = useState(initial.contextPercent)
  const [contextBudget, setContextBudget] = useState(initial.contextBudget)
  const [thinkingEffort, setThinkingEffort] = useState(initial.thinkingEffort ?? 'medium')
  const [permissionMode, setPermissionMode] = useState(initial.permissionMode ?? 'ask')
  const [agentMode, setAgentMode] = useState(initial.agentMode ?? 'default')
  const {
    files, references, selectedSkill, contextItems, setFiles, setReferences, setSelectedSkill,
    addResource, addPastedFiles, removeContextItem, clear: clearContext,
  } = useComposerScope(resources, setNotice)
  const queue = useAppFollowUps({
    initial: initial.followUps ?? [], conversationId: navigation.conversation?.id,
    runActive: Boolean(active?.runId || resumeRunId), actions: followUpActions,
    profileId: navigation.profile?.id, thinkingEffort, permissionMode, agentMode, files, references, selectedSkill,
    setDraft, setFiles, setReferences, setSelectedSkill, clearScope: clearContext,
  })
  const narrow = columns < 80
  const hasStatus = !navigation.project || !navigation.conversation || Boolean(notice) || (busy && !active)
  const approvalResolver = useRef<(decision: ApprovalResolution) => void>(undefined)
  const resuming = useRef(false)
  const preferenceSaving = useRef(false)
  const canceling = useRef(false)
  const agentPreference = useAgentModePreference({
    initial: agentMode,
    ...(onPreference ? {save: (value: string) => onPreference('agent', value)} : {}),
    onMode: setAgentMode,
    onResponse: (context) => {
      setNavigation(context.navigation); setThinkingEffort(context.thinkingEffort); setPermissionMode(context.permissionMode)
    },
    onError: (error) => setNotice(error.message),
  })
  const pickerItems = useMemo(() => buildPickerItems(navigation), [navigation])
  const shownPickerItems = visiblePickerItems(pickerKind, pickerItems)
  const currentPickerId = selectedPickerId(pickerKind, navigation, permissionMode, thinkingEffort, agentMode)
  const historyRuns = useMemo(() => runChoices(items), [items])
  const hasTools = useMemo(() => items.some((item) => item.kind === 'event' && item.event.tool) || Boolean(active?.event?.tool), [active?.event, items])
  const promptHistory = useMemo(() => composerHistory(items, inputMode), [inputMode, items])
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
    setApproval(next); setApprovalFocused(true)
  })
  const decideApproval = (decision: ApprovalDecision) => {
    const resolve = approvalResolver.current
    approvalResolver.current = undefined
    setApproval(undefined)
    resolve?.(decision)
  }
  const updateStream: StreamUpdate = (state) => {
    const finished = state.event?.event_type === 'done'
    setActive((current) => finished ? undefined : state.generationId || !current?.generationId
      ? state : {...state, generationId: current.generationId})
    if (state.contextUsedTokens !== undefined) {
      setContextBudget((current) => current && ({
        ...current, model_visible_tokens: state.contextUsedTokens!,
        remaining_tokens: current.input_limit - state.contextUsedTokens!,
        ...(state.contextEpoch !== undefined ? {context_epoch: state.contextEpoch} : {}),
      }))
      setContextPercent((current) => contextBudget
        ? Math.round(state.contextUsedTokens! / contextBudget.input_limit * 100)
        : current)
    }
    const retained = retainedEvent(state)
    if (retained) setItems((current) => current.some((item) => item.id === retained.id) ? current : [...current, retained])
    if (state.event?.event_type === 'guidance_applied') void queue.reload()
  }
  const supersedeApproval = () => {
    if (!approval) return
    const resolve = approvalResolver.current
    approvalResolver.current = undefined; setApproval(undefined); setApprovalFocused(true); resolve?.('superseded')
  }
  const guideCurrent = async () => {
    if (inputMode !== 'chat' || !active?.generationId || active.status === 'canceling') {
      setNotice('当前没有可引导的活动运行'); return
    }
    if (!draft.trim() && !queue.items.length) { setNotice('输入引导内容后按 Alt+G'); return }
    if (await queue.guide(draft, active.runId, active.generationId)) { setNotice(''); supersedeApproval() }
  }
  const cancelRun = async (runId: string) => {
    if (!onCancel || canceling.current) return
    const previous = active
    const pendingApproval = approval
    canceling.current = true; setNotice('')
    if (pendingApproval) setApprovalFocused(false)
    setActive((current) => current?.runId === runId ? {...current, status: 'canceling', activity: '正在取消运行…'} : current)
    try { await onCancel(runId); if (pendingApproval) supersedeApproval() }
    catch (error) {
      setActive((current) => current?.runId === runId ? previous : current)
      if (pendingApproval) setApprovalFocused(true)
      setNotice((error as Error).message)
    } finally { canceling.current = false }
  }
  const applyContext = (context: AppContext) => {
    setNavigation(context.navigation)
    setItems(messageItems(
      context.messages, context.events, context.navigation.conversation?.agent_mode ?? context.agentMode,
    ))
    setResumeRunId(context.activeRunId); setResources(context.resources ?? []); setSkills(context.skills ?? [])
    setGitBranch(context.gitBranch); setContextPercent(context.contextPercent); setContextBudget(context.contextBudget)
    setThinkingEffort(context.thinkingEffort ?? 'medium'); setPermissionMode(context.permissionMode ?? 'ask')
    const nextAgentMode = context.agentMode ?? 'default'
    agentPreference.sync(nextAgentMode); setSelectedSkill(undefined); queue.replace(context.followUps ?? [])
  }
  const applyPreference = (context: PreferenceContext) => {
    setNavigation(context.navigation)
    setThinkingEffort(context.thinkingEffort)
    setPermissionMode(context.permissionMode)
    agentPreference.accept(context.agentMode)
  }
  const applyRunContext = (context: AppContext) => {
    setNavigation(context.navigation); setResources(context.resources ?? []); setSkills(context.skills ?? [])
    setGitBranch(context.gitBranch); setContextPercent(context.contextPercent); setContextBudget(context.contextBudget)
    setThinkingEffort(context.thinkingEffort ?? 'medium'); setPermissionMode(context.permissionMode ?? 'ask')
    const nextAgentMode = context.agentMode ?? 'default'
    agentPreference.accept(nextAgentMode)
  }
  useEffect(() => {
    if (!queue.promotedContext) return
    applyContext(queue.promotedContext); queue.consumePromotedContext()
  }, [queue.promotedContext])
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
  const menuScroll = composerMenu || ['picker', 'manage', 'collection', 'tasks'].includes(mode)
  const scrollMode = menuScroll ? 'alternate' : mouseScroll && mode === 'chat' ? 'mouse' : alternateScroll ? 'alternate' : 'off'
  useEffect(() => { onScrollMode?.(scrollMode) }, [onScrollMode, scrollMode])
  useKeyInput((input, key) => {
    if (key.meta && input.toLowerCase() === 'g') { if (!composerMenu) void guideCurrent(); return }
    if (key.ctrl && input.toLowerCase() === 'o') {
      const next = nextDetailLevel(detailLevel)
      setDetailLevel(next === 2 && !hasTools ? 0 : next)
      return
    }
    if (key.ctrl && input.toLowerCase() === 'c') {
      const runId = active?.runId ?? resumeRunId
      if (runId && onCancel) void cancelRun(runId)
      else if (draft) setDraft('')
      else if (!busy) exit()
      return
    }
    const pending = queue.items[0]
    if (pending?.mode === 'queue' && pending.status === 'pending' && !draft && !contextItems.length && !queue.retainedContext.length) {
      if (key.meta && input.toLowerCase() === 'e') { void queue.beginEdit(pending.id); return }
      if (key.meta && input.toLowerCase() === 'd') { void queue.remove(pending.id); return }
    }
    if (approval && key.tab) { setApprovalFocused((current) => !current); return }
    if (runAction || (approval && approvalFocused)) return
    if (key.ctrl && input.toLowerCase() === 'x' && queue.editing) {
      void queue.cancelEdit(); return
    }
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
    if (inputMode === 'chat' && key.shift && key.tab && !busy && onPreference) {
      setNotice('')
      agentPreference.queue(agentPreference.current.current === 'plan' ? 'default' : 'plan')
      return
    }
    if (key.ctrl && input === 'b') {
      if (!navigation.conversation || !onTasks || !onTaskOutput || !onStopTask) setNotice('当前没有可查看后台任务的会话')
      else setMode('tasks')
      return
    }
    if (key.ctrl && input === 'p' && !busy) { setPickerKind(undefined); setMode('picker') }
    if (key.ctrl && input === 'd' && !draft && !busy) exit()
  }, {isActive: mode === 'chat'})
  useKeyInput((_input, key) => key.escape && setMode('chat'), {isActive: mode === 'help'})
  const switchContext = (action: () => Promise<AppContext>, actionNotice: string) => {
    setPickerKind(undefined); setMode('chat'); setNotice(actionNotice); setBusy(true)
    void action().then((next) => {
      applyContext(next); setNotice(next.notice ?? '')
    }).catch((error: unknown) => {
      setNotice((error as Error).message)
    }).finally(() => setBusy(false))
  }
  const select = (item: PickerItem) => {
    if (busy && !['profile', 'permission', 'thinking'].includes(item.kind)) return
    if (item.kind === 'clear' && item.id === 'cancel') {
      setPickerKind(undefined); setMode('chat'); return
    }
    if (onPreference && item.kind === 'agent') {
      setPickerKind(undefined); setMode('chat')
      setNotice(''); agentPreference.queue(item.id as AgentMode)
      return
    }
    if (onPreference && ['permission', 'thinking'].includes(item.kind)) {
      if (preferenceSaving.current) return
      const previous = {permissionMode, thinkingEffort}
      if (item.kind === 'permission') setPermissionMode(item.id as typeof permissionMode)
      else setThinkingEffort(item.id as typeof thinkingEffort)
      setPickerKind(undefined); setMode('chat'); setNotice('')
      preferenceSaving.current = true
      void onPreference(item.kind as PreferenceKind, item.id).then((next) => {
        applyPreference(next)
      }).catch((error: unknown) => {
        setPermissionMode(previous.permissionMode); setThinkingEffort(previous.thinkingEffort)
        setNotice((error as Error).message)
      }).finally(() => { preferenceSaving.current = false })
      return
    }
    if (item.kind === 'profile' && busy) {
      if (preferenceSaving.current) return
      setPickerKind(undefined); setMode('chat'); preferenceSaving.current = true
      void onProfile(item.id).then(applyRunContext)
        .catch((error: unknown) => setNotice((error as Error).message))
        .finally(() => { preferenceSaving.current = false })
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
  const runActive = Boolean(active?.runId || resumeRunId)
  const startPrompt = (value: string, requestedSkill = selectedSkill) => {
    if ((runActive || queue.editing) && followUpActions) { void queue.submit(value); return }
    if (queue.items.length) {
      setNotice(queue.items[0]?.mode === 'steer' ? '当前引导尚未生效，输入已保留' : '待处理消息即将开始，输入已保留')
      return
    }
    if (!onPrompt || busy) {
      if (busy) setNotice('当前回答仍在生成，输入已保留')
      return
    }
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
    }).catch(async (error: unknown) => {
      const recovered = !runStarted ? await queue.recoverRunConflict(error, value, requestedSkill) : undefined
      if (recovered && !(recovered instanceof Error)) {
        setItems((current) => current.filter((item) => item.id !== `message-${optimisticId}`))
        applyContext(recovered); setNotice(recovered.notice ?? ''); return
      }
      if (recovered instanceof Error) error = recovered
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
    if (!onShell || busy) {
      if (busy) setNotice('当前回答仍在生成，输入已保留')
      return
    }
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
      else { setInputMode('shell'); setDraft('') }
      return
    }
    const [rawCommand = ''] = value.split(/\s+/u, 1)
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
    if (handleAppCommand(value, {
      hasConversation: Boolean(navigation.conversation), busy, detailLevel,
      ...((active?.runId ?? resumeRunId) ? {activeRunId: active?.runId ?? resumeRunId} : {}), historyRunIds: historyRuns.map((item) => item.id),
      exit, draft: setDraft, notice: setNotice, help: () => setMode('help'),
      context: () => setContextVisible((current) => !current),
      manager: openManager, collection: openCollection,
      clear: () => { setPickerKind('clear'); setMode('picker') },
      rename: (title) => runConversationAction('重命名会话', onRename ? () => onRename(title) : undefined),
      compact: () => runConversationAction('压缩上下文', onCompact), preference: select,
      picker: (kind) => { setPickerKind(kind); setMode('picker') }, create: createConversation, home: returnHome,
      fork: forkConversation, revert: openRevert,
      details: (next) => {
        const resolved = next === 2 && !hasTools ? 0 : next
        setDetailLevel(resolved)
        setNotice(resolved === 0 ? '工具详情已折叠' : resolved === 1 ? '工具摘要已展开' : '')
      },
      ...(onCancel ? {cancel: cancelRun} : {}), attach: setResumeRunId,
      reference: (reference) => setReferences((current) => [...current, reference]), clearScope: clearContext,
    })) return
    startPrompt(value)
  }
  const composerContext = [...contextItems, ...queue.retainedContext]
  const conversationLayer = mode === 'chat' || mode === 'tasks'
  return (
    <Box flexDirection="column" paddingX={1} height={rows} overflow="hidden">
      {conversationLayer && <Box flexDirection="column" flexGrow={1} display={mode === 'tasks' ? 'none' : 'flex'}>
        {!navigation.conversation && items.length === 0 && !active && !approval && !runAction
          && <Box justifyContent="center"><WelcomePanel
            navigation={navigation} theme={theme} narrow={narrow} columns={columns} skills={skills}
            {...(gitBranch ? {gitBranch} : {})}
            thinkingEffort={thinkingEffort} permissionMode={permissionMode} agentMode={agentMode}
          /></Box>}
        <TranscriptViewport enabled={mode === 'chat'} items={items} theme={theme} details={detailLevel > 0}
          fullDetails={detailLevel === 2} {...(onToolOutput ? {onToolOutput} : {})}
          alternateScroll={!mouseScroll && alternateScroll && !composerMenu}
          mouseScroll={mouseScroll && !composerMenu} {...(active ? {active} : {})} />
        {contextVisible && <ContextPanel {...(contextBudget ? {budget: contextBudget} : {})} theme={theme} />}
      </Box>}
      {approval && approvalFocused && mode === 'chat'
        && <ApprovalPrompt key={approval.id} approval={approval} theme={theme} active onDecision={decideApproval} />}
      {runAction?.stage === 'target' && <RunPicker runs={checkpoints} theme={theme}
          {...(runAction.selectedRunId ? {initialRunId: runAction.selectedRunId} : {})}
          onSelect={chooseRollback} onCancel={() => setRunAction(undefined)} />}
      {runAction?.stage === 'rollback' && <RollbackPrompt
        checkpoint={runAction.checkpoint} theme={theme}
        onSelect={(rollbackMode) => rollbackConversation(runAction.checkpoint.run_id, rollbackMode)}
        onBack={() => setRunAction({stage: 'target', selectedRunId: runAction.checkpoint.run_id})} />}
      {mode === 'picker' ? (
          <Picker title={pickerTitle(pickerKind)} items={shownPickerItems} {...(currentPickerId ? {currentId: currentPickerId} : {})} theme={theme} active={!busy || ['profile', 'permission', 'thinking'].includes(pickerKind ?? '')} onSelect={select} onCancel={() => { setPickerKind(undefined); setMode('chat') }} />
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
          )} onClose={() => setMode('chat')} />
      ) : mode === 'tasks' && onTasks && onTaskOutput && onStopTask ? (
        <BackgroundTasksPanel theme={theme} onLoad={onTasks} onOutput={onTaskOutput} onStop={onStopTask} onClose={() => setMode('chat')} />
      ) : !approval && !runAction && hasStatus && (
        <Box flexDirection="column" marginTop={1}>
          {!active && !navigation.project && <Text {...inkColor(theme.warning)}>当前目录尚未创建项目，发送第一条消息时会自动创建。</Text>}
          {!active && navigation.project && !navigation.conversation && <Text dimColor>当前项目没有对话。</Text>}
          {notice && <Text {...inkColor(theme.danger)}>! {notice}</Text>}
          {busy && !active && <Text {...inkColor(theme.accent)}>● 正在处理…</Text>}
        </Box>
      )}
      {mode === 'chat' && !runAction && <Box flexDirection="column">
        {active && <LiveProcessBar state={active} theme={theme} />}
        <FollowUpStrip items={queue.items} error={queue.error} theme={theme} />
        {queue.editing && <Text {...inkColor(theme.warning)}>编辑排队消息 · Ctrl+X 取消编辑</Text>}
        {approval && <Text dimColor>{approvalFocused
          ? 'Tab 切换批准选项 / 排队输入 · 当前：批准选项'
          : '批准请求已收起 · Tab 返回批准选项 · 当前：排队输入'}</Text>}
        {navigation.conversation && <Text wrap="truncate-end" dimColor>
          {active?.generationId && active.status !== 'canceling' ? 'Alt+G 引导 · Ctrl+C 取消 · ' : ''}Ctrl+O {detailHint(detailLevel)} · Ctrl+B 后台 · Ctrl+E 多行 · Ctrl+P 切换
        </Text>}
        <Composer key={queue.editing?.id ?? 'composer'} theme={theme} active={Boolean(inputMode === 'shell' ? onShell : onPrompt)}
          focused={!approval || !approvalFocused}
          followUpMode={queue.editing ? 'editing' : queue.items.length ? 'blocked' : runActive ? 'enqueue' : undefined}
          value={draft} inputMode={inputMode} alternateScroll={!mouseScroll && alternateScroll}
          allowEmpty={files.length > 0 || queue.retainedContext.length > 0} commands={commandOptions} resources={resources} status={composerStatus}
          contextItems={composerContext} history={promptHistory} onChange={changeDraft} onSubmit={submit}
          onResource={(resource) => addResource(resource, queue.fileLimit)}
          onPasteFiles={(text) => addPastedFiles(text, queue.fileLimit)}
          onRemoveContext={(item) => queue.removeContext(item, removeContextItem)} onMenuVisible={setComposerMenu} />
      </Box>}
    </Box>
  )
}
