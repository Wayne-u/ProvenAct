import {spawn} from 'node:child_process'
import {readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {basename, join} from 'node:path'
import {useEffect, useMemo, useState} from 'react'
import {Box, Text, useApp, useInput, usePaste} from 'ink'
import TextInput from 'ink-text-input'

import type {ResourceItem} from '../domain/resources.js'
import type {RunReference} from '../domain/chat.js'
import {CommandMenu, filterCommands} from './CommandMenu.js'
import {activeResourceQuery, filterResources, ResourceMenu} from './ResourceMenu.js'
import {StatusBar, type ComposerStatus} from './StatusBar.js'
import {inkColor, type Theme} from './theme.js'

export interface ComposerContextItem {
  id: string
  kind: 'skill' | 'file' | 'reference'
  label: string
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
  contextItems, onChange, onSubmit, onResource, onPasteFiles, onRemoveContext, inputMode = 'chat',
}: {
  theme: Theme
  active: boolean
  value: string
  allowEmpty?: boolean
  inputMode?: 'chat' | 'shell'
  commands: Parameters<typeof filterCommands>[1]
  resources: ResourceItem[]
  status: ComposerStatus
  contextItems: ComposerContextItem[]
  onChange: (value: string) => void
  onSubmit: (value: string) => void
  onResource: (resource: ResourceItem) => void
  onPasteFiles: (text: string) => Promise<boolean>
  onRemoveContext: (item: ComposerContextItem) => void
}) {
  const {suspendTerminal} = useApp()
  const [editing, setEditing] = useState(false)
  const [selectedCommand, setSelectedCommand] = useState(0)
  const [selectedResource, setSelectedResource] = useState(0)
  const [selectedContext, setSelectedContext] = useState(0)
  const [dismissedValue, setDismissedValue] = useState<string>()
  const commands = useMemo(() => inputMode === 'chat' ? filterCommands(value, allCommands) : [], [allCommands, inputMode, value])
  const resourceQuery = useMemo(() => inputMode === 'chat' ? activeResourceQuery(value) : undefined, [inputMode, value])
  const matchingResources = useMemo(() => (
    resourceQuery ? filterResources(resources, resourceQuery.query) : []
  ), [resourceQuery, resources])
  const menuVisible = active && commands.length > 0 && dismissedValue !== value
  const resourceMenuVisible = active && !menuVisible && matchingResources.length > 0 && dismissedValue !== value
  const displayInputMode = inputMode === 'shell' || value.trimStart().startsWith('!') ? 'shell' : 'chat'
  const modeColor = displayInputMode === 'shell' || status.agentMode === 'plan' ? theme.warning : theme.info
  useEffect(() => { setSelectedCommand(0); setSelectedResource(0) }, [value])
  useEffect(() => setSelectedContext(Math.max(0, contextItems.length - 1)), [contextItems.length])
  usePaste((text) => {
    void onPasteFiles(text).then((handled) => { if (!handled) onChange(value + text) })
  }, {isActive: active && !editing && inputMode === 'chat'})
  useInput((input, key) => {
    if (!active || editing) return
    if (resourceMenuVisible && key.upArrow) {
      setSelectedResource((current) => (current - 1 + matchingResources.length) % matchingResources.length)
      return
    }
    if (resourceMenuVisible && key.downArrow) {
      setSelectedResource((current) => (current + 1) % matchingResources.length)
      return
    }
    if (resourceMenuVisible && (key.return || (key.tab && !key.shift))) {
      const resource = matchingResources[selectedResource]
      if (resource && resourceQuery) {
        onResource(resource)
        onChange(value.slice(0, resourceQuery.start))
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
      if (command) onChange(`${command.name} `)
      return
    }
    if ((menuVisible || resourceMenuVisible) && key.escape) {
      setDismissedValue(value)
      return
    }
    if (!value && contextItems.length && key.leftArrow) {
      setSelectedContext((current) => (current - 1 + contextItems.length) % contextItems.length)
      return
    }
    if (!value && contextItems.length && key.rightArrow) {
      setSelectedContext((current) => (current + 1) % contextItems.length)
      return
    }
    if (key.backspace && !value && contextItems[selectedContext]) {
      onRemoveContext(contextItems[selectedContext])
      return
    }
    if (!(key.ctrl && input === 'e')) return
    const file = join(tmpdir(), `provenact-prompt-${process.pid}.md`)
    setEditing(true)
    void suspendTerminal(async () => {
      await writeFile(file, value, 'utf8')
      try {
        await runEditor(process.env.VISUAL ?? process.env.EDITOR ?? 'notepad.exe', file)
        onChange(await readFile(file, 'utf8'))
      } finally {
        await rm(file, {force: true})
      }
    }).finally(() => setEditing(false))
  }, {isActive: active && inputMode === 'chat'})
  const submit = () => {
    if (resourceMenuVisible) return
    if (menuVisible) {
      const command = commands[selectedCommand]
      if (!command) return
      if (command.argumentRequired) onChange(`${command.name} `)
      else onSubmit(command.name)
      return
    }
    if (value.trim() || allowEmpty) onSubmit(value)
  }
  return (
    <Box flexDirection="column" marginTop={1}>
      {menuVisible && <CommandMenu commands={commands} selected={selectedCommand} theme={theme} />}
      {resourceMenuVisible && <ResourceMenu resources={matchingResources} selected={selectedResource} theme={theme} />}
      <Box
        flexDirection="column" backgroundColor={theme.inputBackground} paddingX={1} paddingY={1} borderStyle="single"
        borderLeft borderRight={false} borderTop={false} borderBottom={false} borderLeftColor={modeColor}
      >
        {inputMode === 'chat' && contextItems.length > 0 && <Box flexWrap="wrap" marginBottom={1}>
          {contextItems.map((item, index) => <Text bold={index === selectedContext} key={item.id} {...inkColor(item.kind === 'skill' ? theme.mode : item.kind === 'file' ? theme.info : theme.secondary)}>
            [{item.kind === 'skill' ? '✦' : '@'} {item.label} ×]{' '}
          </Text>)}
          <Text dimColor>←→ 选择 · Backspace 删除</Text>
        </Box>}
        <Box>{active
          ? <><Text bold {...inkColor(inputMode === 'shell' ? theme.warning : theme.info)}>{inputMode === 'shell' ? '! ' : ''}</Text><TextInput value={value} onChange={onChange} onSubmit={submit} placeholder={inputMode === 'shell' ? '输入 PowerShell 命令，Esc 返回对话' : '输入消息，@ 添加上下文，/ 使用命令'} /></>
          : <Text dimColor>Ctrl+P 选择项目、对话和模型</Text>}</Box>
      </Box>
      <StatusBar status={{...status, inputMode: displayInputMode}} theme={theme} />
    </Box>
  )
}
