import {useMemo, useState} from 'react'
import {Box, Text, useApp, useInput, useWindowSize} from 'ink'

import type {NavigationSnapshot} from '../domain/navigation.js'
import {parseReference, type Message, type RunReference} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import {BrandHeader} from './BrandHeader.js'
import {Composer} from './Composer.js'
import {Picker, type PickerItem} from './Picker.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript} from './Transcript.js'
import {createTheme, inkColor, type ThemeMode} from './theme.js'

const help = `# 快捷操作

- **Ctrl+P**：切换项目、对话或模型
- **Ctrl+E**：使用系统编辑器编写多行提示
- **Ctrl+C**：取消运行、清空草稿或退出
- **Esc**：关闭选择器
- **/file <路径>**：为下一条消息添加附件
- **/ref <作用域>**：引用工作区路径或知识库
- **/clear-scope**：清空待发送附件与引用
- **/help**：显示此帮助
- **/exit**：退出 CLI`

export interface AppContext {
  navigation: NavigationSnapshot
  messages: Message[]
}

export interface PromptResult {
  context: AppContext
  userMessage: Message
  assistantMessage: Message
}

export function App({initial, themeMode, onProject, onConversation, onProfile, onPrompt, onCancel}: {
  initial: AppContext
  themeMode: ThemeMode
  onProject: (id: string) => Promise<AppContext>
  onConversation: (id: string) => Promise<AppContext>
  onProfile: (id: string) => Promise<AppContext>
  onPrompt?: (
    value: string,
    files: string[],
    references: RunReference[],
    onUpdate: (state: StreamState) => void,
  ) => Promise<PromptResult>
  onCancel?: (runId: string) => Promise<void>
}) {
  const {exit} = useApp()
  const {columns} = useWindowSize()
  const theme = useMemo(() => createTheme(themeMode), [themeMode])
  const [navigation, setNavigation] = useState(initial.navigation)
  const [messages, setMessages] = useState(initial.messages)
  const [mode, setMode] = useState<'chat' | 'picker' | 'help'>('chat')
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [active, setActive] = useState<StreamState>()
  const [files, setFiles] = useState<string[]>([])
  const [references, setReferences] = useState<RunReference[]>([])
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

  useInput((input, key) => {
    if (key.ctrl && input === 'p') setMode('picker')
    if (key.ctrl && input === 'c') {
      if (active?.runId && onCancel) {
        setNotice('正在取消运行…')
        void onCancel(active.runId).catch((error: unknown) => setNotice((error as Error).message))
      } else if (draft) setDraft('')
      else exit()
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
      setNavigation(next.navigation)
      setMessages(next.messages)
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
    if (value === '/help') {
      setDraft('')
      setMode('help')
      return
    }
    if (['/project', '/conversation', '/model'].includes(value)) {
      setDraft('')
      setMode('picker')
      return
    }
    if (value.startsWith('/file ')) {
      setFiles((current) => [...current, value.slice(6).trim()])
      setDraft('')
      return
    }
    if (value === '/file') {
      setNotice('用法：/file <路径>')
      return
    }
    if (value.startsWith('/ref ')) {
      try {
        setReferences((current) => [...current, parseReference(value.slice(5).trim())])
        setDraft('')
      } catch (error) {
        setNotice((error as Error).message)
      }
      return
    }
    if (value === '/ref') {
      setNotice('用法：/ref <路径|kb:id|folder:kb:folder>')
      return
    }
    if (value === '/clear-scope') {
      setFiles([])
      setReferences([])
      setDraft('')
      setNotice('')
      return
    }
    if (!onPrompt) return
    const optimisticId = `pending-${Date.now()}`
    const optimistic = {
      id: optimisticId, role: 'user' as const, content: value, citations: [], model_label: '',
      status: 'queued', error: null, references: [], attachments: [], run_id: null, run_status: null,
      created_at: new Date().toISOString(),
    }
    setMessages((current) => [...current, optimistic])
    setBusy(true)
    setDraft('')
    setNotice('')
    void onPrompt(value, files, references, setActive).then((result) => {
      setNavigation(result.context.navigation)
      setMessages((current) => [
        ...current.map((item) => item.id === optimisticId ? result.userMessage : item),
        result.assistantMessage,
      ])
      setFiles([])
      setReferences([])
      setNotice('')
    }).catch((error: unknown) => setNotice((error as Error).message)).finally(() => {
      setActive(undefined)
      setBusy(false)
    })
  }

  return (
    <Box flexDirection="column" paddingX={1}>
      <BrandHeader navigation={navigation} theme={theme} narrow={columns < 100} />
      {mode === 'chat' && <Transcript messages={messages} theme={theme} {...(active ? {active} : {})} {...(navigation.conversation ? {conversationId: navigation.conversation.id} : {})} />}
      {mode === 'picker' ? (
        <Picker title="切换上下文" items={pickerItems} theme={theme} active={!busy} onSelect={select} onCancel={() => setMode('chat')} />
      ) : mode === 'help' ? (
        <Box flexDirection="column" marginTop={1}>
          <TerminalMarkdown text={help} theme={theme} />
          <Text dimColor>按 Esc 返回</Text>
        </Box>
      ) : (
        <Box flexDirection="column" marginTop={1}>
          {!navigation.project && <Text {...inkColor(theme.warning)}>尚无项目，请先使用 my-rag project create 创建项目。</Text>}
          {navigation.project && !navigation.conversation && <Text dimColor>当前项目没有对话。</Text>}
          {notice && <Text {...inkColor(theme.danger)}>! {notice}</Text>}
          {(files.length > 0 || references.length > 0) && (
            <Text {...inkColor(theme.secondary)}>待发送 · {files.length} 个附件 · {references.length} 个引用（/clear-scope 清除）</Text>
          )}
          {busy && !active && <Text {...inkColor(theme.accent)}>● 正在创建运行…</Text>}
        </Box>
      )}
      {mode === 'chat' && <Composer theme={theme} active={Boolean(onPrompt) && !busy} value={draft} allowEmpty={files.length > 0} onChange={setDraft} onSubmit={submit} />}
    </Box>
  )
}
