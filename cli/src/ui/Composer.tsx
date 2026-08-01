import {spawn} from 'node:child_process'
import {readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {useEffect, useMemo, useState} from 'react'
import {Box, Text, useApp, useInput, usePaste} from 'ink'
import TextInput from 'ink-text-input'

import type {ResourceItem} from '../domain/resources.js'
import {CommandMenu, filterCommands} from './CommandMenu.js'
import {activeResourceQuery, filterResources, ResourceMenu} from './ResourceMenu.js'
import {StatusBar, type ComposerStatus} from './StatusBar.js'
import {inkColor, type Theme} from './theme.js'

function runEditor(command: string, file: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, [file], {stdio: 'inherit', shell: false, windowsHide: false})
    child.once('error', reject)
    child.once('close', (code) => code === 0 ? resolve() : reject(new Error(`编辑器退出码：${code ?? -1}`)))
  })
}

export function Composer({
  theme, active, value, allowEmpty = false, commands: allCommands, resources, status,
  selectedSkill, onChange, onSubmit, onResource, onPasteFiles, onClearSkill,
}: {
  theme: Theme
  active: boolean
  value: string
  allowEmpty?: boolean
  commands: Parameters<typeof filterCommands>[1]
  resources: ResourceItem[]
  status: ComposerStatus
  selectedSkill?: string
  onChange: (value: string) => void
  onSubmit: (value: string) => void
  onResource: (resource: ResourceItem) => void
  onPasteFiles: (text: string) => Promise<boolean>
  onClearSkill: () => void
}) {
  const {suspendTerminal} = useApp()
  const [editing, setEditing] = useState(false)
  const [selectedCommand, setSelectedCommand] = useState(0)
  const [selectedResource, setSelectedResource] = useState(0)
  const [dismissedValue, setDismissedValue] = useState<string>()
  const commands = useMemo(() => filterCommands(value, allCommands), [allCommands, value])
  const resourceQuery = useMemo(() => activeResourceQuery(value), [value])
  const matchingResources = useMemo(() => (
    resourceQuery ? filterResources(resources, resourceQuery.query) : []
  ), [resourceQuery, resources])
  const menuVisible = active && commands.length > 0 && dismissedValue !== value
  const resourceMenuVisible = active && !menuVisible && matchingResources.length > 0 && dismissedValue !== value
  const modeColor = status.agentMode === 'plan' ? theme.warning : theme.info
  useEffect(() => { setSelectedCommand(0); setSelectedResource(0) }, [value])
  usePaste((text) => {
    void onPasteFiles(text).then((handled) => { if (!handled) onChange(value + text) })
  }, {isActive: active && !editing})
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
    if (key.backspace && !value && selectedSkill) {
      onClearSkill()
      return
    }
    if (!(key.ctrl && input === 'e')) return
    const file = join(tmpdir(), `my-rag-prompt-${process.pid}.md`)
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
  }, {isActive: active})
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
      {selectedSkill && <Text {...inkColor(theme.mode)}>✦ Skill · <Text bold>{selectedSkill}</Text><Text dimColor>（空输入时按 Backspace 清除）</Text></Text>}
      <Box
        backgroundColor={theme.inputBackground} paddingX={1} paddingY={1} borderStyle="single"
        borderLeft borderRight={false} borderTop={false} borderBottom={false} borderLeftColor={modeColor}
      >
        <Text bold {...inkColor(modeColor)}>❯ </Text>
        {active
          ? <TextInput value={value} onChange={onChange} onSubmit={submit} placeholder="输入消息，@ 添加上下文，/ 使用命令" />
          : <Text dimColor>Ctrl+P 选择项目、对话和模型</Text>}
      </Box>
      <StatusBar status={status} theme={theme} />
    </Box>
  )
}
