import {useEffect, useMemo, useRef, useState} from 'react'
import {Box, Text, useApp, useInput, useWindowSize} from 'ink'

import {parseReference, type ApprovalDecision, type Message, type RunReference, type ToolApproval} from '../domain/chat.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {StreamState} from '../domain/runSession.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {BrandHeader} from './BrandHeader.js'
import {Composer} from './Composer.js'
import {Picker, type PickerItem} from './Picker.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript, type TranscriptItem} from './Transcript.js'
import {createTheme, inkColor, type ThemeMode} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'

const help = `# 快捷操作

- **Ctrl+P**：切换项目、对话或模型
- **Ctrl+E**：使用系统编辑器编写多行提示
- **Ctrl+C**：取消运行、清空草稿或退出
- **/file <路径>**：为下一条消息添加附件
- **/ref <作用域>**：引用工作区目录或知识库
- **/clear-scope**：清空待发送附件与引用
- **/details**：切换后续工具的参数与结果显示
- **/attach <run-id>**：续接已有运行
- **/cancel**：取消当前运行
- **/help**：显示此帮助
- **/exit**：退出 CLI`

export interface AppContext {
  navigation: NavigationSnapshot
  messages: Message[]
  activeRunId?: string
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

function messageItems(messages: Message[]): TranscriptItem[] {
  return messages.map((message) => ({kind: 'message', id: `message-${message.id}`, message}))
}

function retainedEvent(state: StreamState): TranscriptItem | undefined {
  const event = state.event
  if (!event) return undefined
  const retain = event.event_type === 'tool_finished'
    || event.event_type === 'assistant_note'
    || event.event_type === 'skill_activated'
    || event.event_type === 'approval_resolved'
    || event.event_type.startsWith('context_compaction')
  return retain ? {kind: 'event', id: `${state.runId}-event-${event.id}`, event} : undefined
}

export function App({
  initial, themeMode, toolDetails, onProject, onConversation, onProfile, onPrompt, onResume, onCancel,
}: {
  initial: AppContext
  themeMode: ThemeMode
  toolDetails: boolean
  onProject: (id: string) => Promise<AppContext>
  onConversation: (id: string) => Promise<AppContext>
  onProfile: (id: string) => Promise<AppContext>
  onPrompt?: (
    value: string,
    files: string[],
    references: RunReference[],
    onUpdate: StreamUpdate,
    onApproval: ApprovalRequest,
  ) => Promise<PromptResult>
  onResume?: (runId: string, onUpdate: StreamUpdate, onApproval: ApprovalRequest) => Promise<ResumeResult>
  onCancel?: (runId: string) => Promise<void>
}) {
  const {exit} = useApp()
  const {columns} = useWindowSize()
  const theme = useMemo(() => createTheme(themeMode), [themeMode])
  const [navigation, setNavigation] = useState(initial.navigation)
  const [items, setItems] = useState(() => messageItems(initial.messages))
  const [transcriptVersion, setTranscriptVersion] = useState(0)
  const [resumeRunId, setResumeRunId] = useState(initial.activeRunId)
  const [mode, setMode] = useState<'chat' | 'picker' | 'help'>('chat')
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [active, setActive] = useState<StreamState>()
  const [approval, setApproval] = useState<ToolApproval>()
  const [files, setFiles] = useState<string[]>([])
  const [references, setReferences] = useState<RunReference[]>([])
  const [details, setDetails] = useState(toolDetails)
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
      id: item.id, kind: 'profile' as const, label: item.name, description: `模型 · ${item.model}`,
    })),
  ], [navigation])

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
    setItems(messageItems(context.messages))
    setTranscriptVersion((current) => current + 1)
    setResumeRunId(context.activeRunId)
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
    if (approval) return
    if (key.ctrl && input === 'p' && !busy) setMode('picker')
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

  const select = (item: PickerItem) => {
    if (busy) return
    setBusy(true)
    const action = item.kind === 'project'
      ? onProject(item.id)
      : item.kind === 'conversation'
        ? onConversation(item.id)
        : onProfile(item.id)
    void action.then((next) => {
      if (item.kind === 'profile') setNavigation(next.navigation)
      else applyContext(next)
      setMode('chat')
      setNotice('')
    }).catch((error: unknown) => {
      setNotice((error as Error).message)
      setMode('chat')
    }).finally(() => setBusy(false))
  }

  const submit = (raw: string) => {
    const value = raw.trim()
    if (value === '/exit') return exit()
    if (value === '/help') { setDraft(''); setMode('help'); return }
    if (['/project', '/conversation', '/model'].includes(value)) { setDraft(''); setMode('picker'); return }
    if (value === '/details') {
      setDetails(!details)
      setNotice(`后续工具详情已${details ? '折叠' : '展开'}`)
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
    if (value.startsWith('/file ')) { setFiles((current) => [...current, value.slice(6).trim()]); setDraft(''); return }
    if (value === '/file') { setNotice('用法：/file <路径>'); return }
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
    if (!onPrompt) return
    const optimisticId = `pending-${Date.now()}`
    const optimistic: Message = {
      id: optimisticId, role: 'user', content: value, citations: [], model_label: '', status: 'queued',
      error: null, references: [], attachments: [], run_id: null, run_status: null,
      created_at: new Date().toISOString(),
    }
    setItems((current) => [...current, {kind: 'message', id: `message-${optimisticId}`, message: optimistic}])
    setBusy(true); setDraft(''); setNotice('')
    let runStarted = false
    const handleUpdate: StreamUpdate = (state) => {
      runStarted = true
      updateStream(state)
    }
    void onPrompt(value, files, references, handleUpdate, requestApproval).then((result) => {
      setNavigation(result.context.navigation)
      setItems((current) => [
        ...current.map((item) => item.kind === 'message' && item.message.id === optimisticId
          ? {kind: 'message' as const, id: `message-${result.userMessage.id}`, message: result.userMessage}
          : item),
        {kind: 'message', id: `message-${result.assistantMessage.id}`, message: result.assistantMessage},
      ])
      setFiles([]); setReferences([]); setNotice('')
    }).catch((error: unknown) => {
      if (!runStarted) setItems((current) => current.filter((item) => item.id !== `message-${optimisticId}`))
      setNotice((error as Error).message)
    }).finally(() => {
      setActive(undefined); setBusy(false)
    })
  }

  return (
    <Box flexDirection="column" paddingX={1}>
      {mode === 'chat' && items.length === 0 && !active && !approval
        ? <Box justifyContent="center"><WelcomePanel navigation={navigation} theme={theme} narrow={narrow} /></Box>
        : <BrandHeader navigation={navigation} theme={theme} narrow={columns < 100} />}
      {mode === 'chat' && <Transcript items={items} theme={theme} details={details} renderKey={`${navigation.conversation?.id ?? 'new'}-${transcriptVersion}`} {...(active ? {active} : {})} />}
      {approval && <ApprovalPrompt approval={approval} theme={theme} onDecision={decideApproval} />}
      {mode === 'picker' ? (
        <Picker title="切换上下文" items={pickerItems} theme={theme} active={!busy} onSelect={select} onCancel={() => setMode('chat')} />
      ) : mode === 'help' ? (
        <Box flexDirection="column" marginTop={1}><TerminalMarkdown text={help} theme={theme} /><Text dimColor>按 Esc 返回</Text></Box>
      ) : !approval && hasStatus && (
        <Box flexDirection="column" marginTop={1}>
          {!navigation.project && <Text {...inkColor(theme.warning)}>尚无项目，请先使用 my-rag project create 创建项目。</Text>}
          {navigation.project && !navigation.conversation && <Text dimColor>当前项目没有对话。</Text>}
          {notice && <Text {...inkColor(theme.danger)}>! {notice}</Text>}
          {(files.length > 0 || references.length > 0) && <Text {...inkColor(theme.secondary)}>待发送 · {files.length} 个附件 · {references.length} 个引用（/clear-scope 清除）</Text>}
          {busy && !active && <Text {...inkColor(theme.accent)}>● 正在处理…</Text>}
        </Box>
      )}
      {mode === 'chat' && !approval && <Composer theme={theme} active={Boolean(onPrompt) && !busy} narrow={narrow} value={draft} allowEmpty={files.length > 0} onChange={setDraft} onSubmit={submit} />}
    </Box>
  )
}
