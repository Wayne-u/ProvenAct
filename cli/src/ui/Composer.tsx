import {spawn} from 'node:child_process'
import {readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {useState} from 'react'
import {Box, Text, useApp, useInput, usePaste} from 'ink'
import TextInput from 'ink-text-input'

import {inkColor, type Theme} from './theme.js'

function runEditor(command: string, file: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, [file], {stdio: 'inherit', shell: false, windowsHide: false})
    child.once('error', reject)
    child.once('close', (code) => code === 0 ? resolve() : reject(new Error(`编辑器退出码：${code ?? -1}`)))
  })
}

export function Composer({theme, active, value, allowEmpty = false, onChange, onSubmit}: {
  theme: Theme
  active: boolean
  value: string
  allowEmpty?: boolean
  onChange: (value: string) => void
  onSubmit: (value: string) => void
}) {
  const {suspendTerminal} = useApp()
  const [editing, setEditing] = useState(false)
  usePaste((text) => onChange(value + text), {isActive: active && !editing})
  useInput((input, key) => {
    if (!active || editing || !(key.ctrl && input === 'e')) return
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
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text dimColor>────────────────────────────────────────────────────────────</Text>
      <Box>
        <Text bold {...inkColor(theme.accent)}>❯ </Text>
        {active
          ? <TextInput value={value} onChange={onChange} onSubmit={() => (value.trim() || allowEmpty) && onSubmit(value)} placeholder="输入消息，/ 使用命令，@ 添加范围" />
          : <Text dimColor>Ctrl+P 选择项目、对话和模型</Text>}
      </Box>
      <Text dimColor>Ctrl+P 切换上下文 · Ctrl+E 多行编辑 · /help 帮助</Text>
    </Box>
  )
}
