import {spawn} from 'node:child_process'
import {readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {basename, join} from 'node:path'
import {useEffect, useMemo, useRef, useState} from 'react'
import {Box, Text, useApp, usePaste} from 'ink'

import type {ResourceItem} from '../domain/resources.js'
import type {RunReference} from '../domain/chat.js'
import {CommandMenu, filterCommands} from './CommandMenu.js'
import {activeResourceQuery, filterResources, ResourceMenu} from './ResourceMenu.js'
import {StatusBar, type ComposerStatus} from './StatusBar.js'
import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

export interface ComposerContextItem {
  id: string
  kind: 'skill' | 'file' | 'reference'
  label: string
}

function ComposerTextInput({value, placeholder, active, onChange, onSubmit}: {
  value: string
  placeholder: string
  active: boolean
  onChange: (value: string) => void
  onSubmit: () => void
}) {
  const characters = Array.from(value)
  const [cursor, setCursor] = useState(characters.length)
  const cursorRef = useRef(cursor)
  const charactersRef = useRef(characters)
  charactersRef.current = characters
  const moveCursor = (next: number) => { cursorRef.current = next; setCursor(next) }
  useEffect(() => {
    const next = Math.min(cursorRef.current, characters.length)
    cursorRef.current = next; setCursor(next)
  }, [characters.length])
  useKeyInput((input, key) => {
    const currentCharacters = charactersRef.current
    const currentCursor = cursorRef.current
    if (key.ctrl || key.meta || key.upArrow || key.downArrow || key.tab) return
    if (key.return && !key.ctrl) { onSubmit(); return }
    if (key.leftArrow) { moveCursor(Math.max(0, currentCursor - 1)); return }
    if (key.rightArrow) { moveCursor(Math.min(currentCharacters.length, currentCursor + 1)); return }
    if (key.home) { moveCursor(0); return }
    if (key.end) { moveCursor(currentCharacters.length); return }
    if (key.backspace || key.delete) {
      if (currentCursor === 0) return
      const next = [...currentCharacters]
      next.splice(currentCursor - 1, 1)
      charactersRef.current = next; moveCursor(currentCursor - 1); onChange(next.join(''))
      return
    }
    if (!input) return
    const inserted = Array.from(input)
    const next = [...currentCharacters]
    next.splice(currentCursor, 0, ...inserted)
    charactersRef.current = next; moveCursor(currentCursor + inserted.length); onChange(next.join(''))
  }, {isActive: active})
  if (!value) {
    const [first = ' ', ...rest] = Array.from(placeholder)
    return <Text><Text inverse={active}>{first}</Text><Text dimColor>{rest.join('')}</Text></Text>
  }
  return <Text>
    {characters.map((character, index) => <Text key={`${index}-${character}`} inverse={active && index === cursor}>{character}</Text>)}
    {active && cursor === characters.length && <Text inverse> </Text>}
  </Text>
}

function compactLabel(value: string): string {
  return value.length > 32 ? `${value.slice(0, 31)}…` : value
}

export function composerContextItems(
  skill: string | undefined,
  files: string[],
  references: RunReference[],
  resources: ResourceItem[],
): ComposerContextItem[] {
  const items: ComposerContextItem[] = skill
    ? [{id: `skill:${skill}`, kind: 'skill', label: compactLabel(skill)}]
    : []
  items.push(...files.map((path) => {
    const resource = resources.find((item) => item.kind === 'file' && item.path === path)
    return {id: `file:${path}`, kind: 'file' as const, label: compactLabel(resource?.label ?? basename(path))}
  }))
  items.push(...references.map((reference) => {
    const value = JSON.stringify(reference)
    const resource = resources.find((item) => item.kind === 'reference' && JSON.stringify(item.reference) === value)
    const fallback = reference.kind === 'workspace_path' ? reference.path : reference.knowledge_base_id
    return {id: `reference:${value}`, kind: 'reference' as const, label: compactLabel(resource?.label ?? fallback)}
  }))
  return items
}

function runEditor(command: string, file: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, [file], {stdio: 'inherit', shell: false, windowsHide: false})
    child.once('error', reject)
    child.once('close', (code) => code === 0 ? resolve() : reject(new Error(`编辑器退出码：${code ?? -1}`)))
  })
}

export function Composer({
  theme, active, value, allowEmpty = false, commands: allCommands, resources, status,
  contextItems, history, onChange, onSubmit, onResource, onPasteFiles, onRemoveContext,
  onMenuVisible, inputMode = 'chat', alternateScroll = false, focused = true, followUpMode,
}: {
  theme: Theme
  active: boolean
  focused?: boolean
  followUpMode?: 'enqueue' | 'blocked' | 'editing' | undefined
  value: string
  allowEmpty?: boolean
  inputMode?: 'chat' | 'shell'
  alternateScroll?: boolean
  commands: Parameters<typeof filterCommands>[1]
  resources: ResourceItem[]
  status: ComposerStatus
  contextItems: ComposerContextItem[]
  history: string[]
  onChange: (value: string) => void
  onSubmit: (value: string) => void
  onResource: (resource: ResourceItem) => void
  onPasteFiles: (text: string) => Promise<boolean>
  onRemoveContext: (item: ComposerContextItem) => void
  onMenuVisible?: (visible: boolean) => void
}) {
  const {suspendTerminal} = useApp()
  const [editing, setEditing] = useState(false)
  const [selectedCommand, setSelectedCommand] = useState(0)
  const [selectedResource, setSelectedResource] = useState(0)
  const [selectedContext, setSelectedContext] = useState(0)
  const [contextFocused, setContextFocused] = useState(false)
  const [dismissedValue, setDismissedValue] = useState<string>()
  const [historyIndex, setHistoryIndex] = useState<number>()
  const historyIndexRef = useRef<number | undefined>(undefined)
  const historyDraftRef = useRef('')
  const commands = useMemo(() => inputMode === 'chat' ? filterCommands(value, allCommands) : [], [allCommands, inputMode, value])
  const resourceQuery = useMemo(() => inputMode === 'chat' ? activeResourceQuery(value) : undefined, [inputMode, value])
  const matchingResources = useMemo(() => (
    resourceQuery ? filterResources(resources, resourceQuery.query) : []
  ), [resourceQuery, resources])
  const menuVisible = active && focused && commands.length > 0 && dismissedValue !== value
  const resourceMenuVisible = active && !menuVisible && matchingResources.length > 0 && dismissedValue !== value
  const displayInputMode = inputMode === 'shell' || value.trimStart().startsWith('!') ? 'shell' : 'chat'
  const modeColor = displayInputMode === 'shell' ? theme.shell : status.agentMode === 'plan' ? theme.warning : theme.info
  useEffect(() => {
    setSelectedCommand(0); setSelectedResource(0)
    if (dismissedValue !== undefined && dismissedValue !== value) setDismissedValue(undefined)
  }, [dismissedValue, value])
  useEffect(() => {
    setSelectedContext(Math.max(0, contextItems.length - 1))
    if (!contextItems.length) setContextFocused(false)
  }, [contextItems.length])
  useEffect(() => { if (!focused) setContextFocused(false) }, [focused])
  useEffect(() => {
    onMenuVisible?.(menuVisible || resourceMenuVisible)
    return () => onMenuVisible?.(false)
  }, [menuVisible, onMenuVisible, resourceMenuVisible])
  useEffect(() => {
    historyIndexRef.current = undefined; historyDraftRef.current = ''
    setHistoryIndex(undefined)
  }, [history.length, inputMode])
  useEffect(() => {
    if (historyIndex !== undefined && value !== history[historyIndex]) {
      historyIndexRef.current = undefined; setHistoryIndex(undefined)
    }
  }, [history, historyIndex, value])
  const changeValue = (next: string) => {
    historyIndexRef.current = undefined; historyDraftRef.current = ''
    setHistoryIndex(undefined); onChange(next)
  }
  usePaste((text) => {
    void onPasteFiles(text).then((handled) => { if (!handled) changeValue(value + text) })
  }, {isActive: active && focused && !editing && !contextFocused && inputMode === 'chat'})
  useKeyInput((input, key) => {
    if (!active || editing) return
    if (resourceMenuVisible && key.upArrow) {
      setSelectedResource((current) => (current - 1 + matchingResources.length) % matchingResources.length)
      return
    }
    if (resourceMenuVisible && key.downArrow) {
      setSelectedResource((current) => (current + 1) % matchingResources.length)
      return
    }
    if (resourceMenuVisible && ((key.return && !key.ctrl) || (key.tab && !key.shift))) {
      const resource = matchingResources[selectedResource]
      if (resource && resourceQuery) {
        onResource(resource)
        changeValue(value.slice(0, resourceQuery.start))
      }
      return
    }
    if (menuVisible && key.upArrow) {
      setSelectedCommand((current) => (current - 1 + commands.length) % commands.length)
      return
    }
    if (menuVisible && key.downArrow) {
      setSelectedCommand((current) => (current + 1) % commands.length)
      return
    }
    if (menuVisible && key.tab && !key.shift) {
      const command = commands[selectedCommand]
      if (command) changeValue(`${command.name} `)
      return
    }
    if ((menuVisible || resourceMenuVisible) && key.escape) {
      setDismissedValue(value)
      return
    }
    if (contextFocused) {
      if (key.leftArrow) {
        setSelectedContext((current) => (current - 1 + contextItems.length) % contextItems.length)
        return
      }
      if (key.rightArrow) {
        setSelectedContext((current) => (current + 1) % contextItems.length)
        return
      }
      if ((key.backspace || key.delete) && contextItems[selectedContext]) {
        onRemoveContext(contextItems[selectedContext])
        return
      }
      if (key.tab || key.escape || key.return) { setContextFocused(false); return }
      return
    }
    if (inputMode === 'chat' && contextItems.length && key.tab && !key.shift) {
      setContextFocused(true)
      return
    }
    if (alternateScroll && key.eventType === undefined && (key.upArrow || key.downArrow)) return
    if (inputMode === 'chat' && !value && contextItems.length && key.leftArrow) {
      setSelectedContext((current) => (current - 1 + contextItems.length) % contextItems.length)
      return
    }
    if (inputMode === 'chat' && !value && contextItems.length && key.rightArrow) {
      setSelectedContext((current) => (current + 1) % contextItems.length)
      return
    }
    if (inputMode === 'chat' && key.backspace && !value && contextItems[selectedContext]) {
      onRemoveContext(contextItems[selectedContext])
      return
    }
    if (key.upArrow && history.length) {
      const current = historyIndexRef.current
      const next = current === undefined ? history.length - 1 : Math.max(0, current - 1)
      if (current === undefined) historyDraftRef.current = value
      historyIndexRef.current = next; setHistoryIndex(next); onChange(history[next] ?? '')
      return
    }
    if (key.downArrow && historyIndexRef.current !== undefined) {
      const next = historyIndexRef.current + 1
      if (next < history.length) { historyIndexRef.current = next; setHistoryIndex(next); onChange(history[next] ?? ''); return }
      historyIndexRef.current = undefined; setHistoryIndex(undefined); onChange(historyDraftRef.current)
      return
    }
    if (inputMode !== 'chat' || !(key.ctrl && input === 'e')) return
    const file = join(tmpdir(), `provenact-prompt-${process.pid}.md`)
    setEditing(true)
    void suspendTerminal(async () => {
      await writeFile(file, value, 'utf8')
      try {
        await runEditor(process.env.VISUAL ?? process.env.EDITOR ?? 'notepad.exe', file)
        changeValue(await readFile(file, 'utf8'))
      } finally {
        await rm(file, {force: true})
      }
    }).finally(() => setEditing(false))
  }, {isActive: active && focused})
  const submit = () => {
    if (resourceMenuVisible) return
    if (menuVisible) {
      const command = commands[selectedCommand]
      if (!command) return
      if (command.argumentRequired) changeValue(`${command.name} `)
      else onSubmit(command.name)
      return
    }
    if (value.trim() || allowEmpty) {
      historyIndexRef.current = undefined; historyDraftRef.current = ''
      setHistoryIndex(undefined); onSubmit(value)
    }
  }
  return (
    <Box flexDirection="column">
      {menuVisible && <CommandMenu commands={commands} selected={selectedCommand} theme={theme} />}
      {resourceMenuVisible && <ResourceMenu resources={matchingResources} selected={selectedResource} theme={theme} />}
      <Box
        flexDirection="column" borderStyle="single" borderLeft={false} borderRight={false}
        borderTop borderBottom borderColor={modeColor}
      >
        {inputMode === 'chat' && contextItems.length > 0 && <Box flexWrap="wrap">
          {contextItems.map((item, index) => <Text
            bold={index === selectedContext} inverse={contextFocused && index === selectedContext}
            key={item.id} {...inkColor(item.kind === 'skill' ? theme.mode : item.kind === 'file' ? theme.info : theme.secondary)}
          >
            [{item.kind === 'skill' ? '✦' : '@'} {item.label} ×]{' '}
          </Text>)}
          <Text dimColor>{contextFocused
            ? '上下文选择 · ←→ 切换 · Backspace/Delete 删除 · Tab/Esc 返回输入'
            : value
              ? 'Tab 选择上下文'
              : 'Tab 选择上下文 · ←→ 快速选择 · Backspace 删除'}</Text>
        </Box>}
        <Box>
          <Text bold {...inkColor(modeColor)}>› </Text>
          {active
            ? focused
              ? <ComposerTextInput key={`history-${historyIndex ?? 'draft'}`} active={!contextFocused} value={value} onChange={changeValue} onSubmit={submit} placeholder={inputMode === 'shell'
                ? '输入 PowerShell 命令，Backspace/Esc 返回对话'
                : followUpMode === 'enqueue'
                  ? '输入消息，回车加入待处理，/ 使用命令'
                  : followUpMode === 'blocked'
                    ? '可继续编辑，待处理槽位已占用，/ 使用命令'
                    : followUpMode === 'editing'
                      ? '编辑待处理消息，回车保存'
                      : '输入消息，@ 添加上下文，/ 使用命令'} />
              : <Text dimColor>{value || 'Tab 切换到排队输入'}</Text>
            : <Text dimColor>Ctrl+P 选择项目、对话和模型</Text>}
        </Box>
      </Box>
      <StatusBar status={{...status, inputMode: displayInputMode}} theme={theme} />
    </Box>
  )
}
