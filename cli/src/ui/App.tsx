import {useMemo, useState} from 'react'
import {Box, Text, useApp, useInput, useWindowSize} from 'ink'

import type {NavigationSnapshot} from '../domain/navigation.js'
import {BrandHeader} from './BrandHeader.js'
import {Composer} from './Composer.js'
import {Picker, type PickerItem} from './Picker.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {createTheme, inkColor, type ThemeMode} from './theme.js'

const help = `# 快捷操作

- **Ctrl+P**：切换项目、对话或模型
- **Ctrl+E**：使用系统编辑器编写多行提示
- **Ctrl+C**：清空草稿；空闲时退出
- **Esc**：关闭选择器
- **/help**：显示此帮助
- **/exit**：退出 CLI`

export function App({initial, themeMode, onProject, onConversation, onProfile, onPrompt}: {
  initial: NavigationSnapshot
  themeMode: ThemeMode
  onProject: (id: string) => Promise<NavigationSnapshot>
  onConversation: (id: string) => Promise<NavigationSnapshot>
  onProfile: (id: string) => Promise<NavigationSnapshot>
  onPrompt?: (value: string) => Promise<void>
}) {
  const {exit} = useApp()
  const {columns} = useWindowSize()
  const theme = useMemo(() => createTheme(themeMode), [themeMode])
  const [navigation, setNavigation] = useState(initial)
  const [mode, setMode] = useState<'chat' | 'picker' | 'help'>('chat')
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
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
      if (draft) setDraft('')
      else exit()
    }
    if (key.ctrl && input === 'd' && !draft) exit()
  }, {isActive: mode === 'chat' && !busy})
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
      setNavigation(next)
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
    if (!onPrompt) return
    setBusy(true)
    setDraft('')
    setNotice('')
    void onPrompt(value).catch((error: unknown) => setNotice((error as Error).message)).finally(() => setBusy(false))
  }

  return (
    <Box flexDirection="column" paddingX={1}>
      <BrandHeader navigation={navigation} theme={theme} narrow={columns < 100} />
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
          {busy && <Text {...inkColor(theme.accent)}>● 正在处理…</Text>}
        </Box>
      )}
      {mode === 'chat' && <Composer theme={theme} active={Boolean(onPrompt) && !busy} value={draft} onChange={setDraft} onSubmit={submit} />}
    </Box>
  )
}
