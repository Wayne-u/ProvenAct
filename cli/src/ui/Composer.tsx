import {spawn} from 'node:child_process'
import {readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {useEffect, useMemo, useState} from 'react'
import {Box, Text, useApp, useInput, usePaste} from 'ink'
import TextInput from 'ink-text-input'

import {CommandMenu, filterCommands} from './CommandMenu.js'
import {inkColor, type Theme} from './theme.js'

function runEditor(command: string, file: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, [file], {stdio: 'inherit', shell: false, windowsHide: false})
    child.once('error', reject)
    child.once('close', (code) => code === 0 ? resolve() : reject(new Error(`编辑器退出码：${code ?? -1}`)))
  })
}

export function Composer({theme, active, narrow, value, allowEmpty = false, onChange, onSubmit}: {
  theme: Theme
  active: boolean
  narrow: boolean
  value: string
  allowEmpty?: boolean
  onChange: (value: string) => void
  onSubmit: (value: string) => void
}) {
  const {suspendTerminal} = useApp()
  const [editing, setEditing] = useState(false)
  const [selectedCommand, setSelectedCommand] = useState(0)
  const [dismissedValue, setDismissedValue] = useState<string>()
  const commands = useMemo(() => filterCommands(value), [value])
  const menuVisible = active && commands.length > 0 && dismissedValue !== value
  useEffect(() => setSelectedCommand(0), [value])
  usePaste((text) => onChange(value + text), {isActive: active && !editing})
  useInput((input, key) => {
    if (!active || editing) return
    if (menuVisible && key.upArrow) {
      setSelectedCommand((current) => (current - 1 + commands.length) % commands.length)
      return
    }
    if (menuVisible && key.downArrow) {
      setSelectedCommand((current) => (current + 1) % commands.length)
      return
    }
    if (menuVisible && key.tab) {
      const command = commands[selectedCommand]
      if (command) onChange(`${command.name} `)
      return
    }
    if (menuVisible && key.escape) {
      setDismissedValue(value)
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
      <Box borderStyle="round" borderColor={active ? theme.accent : theme.secondary} paddingX={1}>
        <Text bold {...inkColor(theme.accent)}>❯ </Text>
        {active
          ? <TextInput value={value} onChange={onChange} onSubmit={submit} placeholder="描述你的任务，或输入 / 查看命令" />
          : <Text dimColor>Ctrl+P 选择项目、对话和模型</Text>}
      </Box>
      <Box flexDirection={narrow ? 'column' : 'row'} justifyContent="space-between" paddingX={1}>
        <Text dimColor><Text bold>Enter</Text> 发送 · <Text bold>Ctrl+E</Text> 多行编辑 · <Text bold>Ctrl+P</Text> 切换</Text>
        {!narrow && <Text dimColor>/help 查看全部命令</Text>}
      </Box>
    </Box>
  )
}
