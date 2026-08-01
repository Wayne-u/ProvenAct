import {useState} from 'react'
import {Box, Text, useInput} from 'ink'

import type {TranscriptItem} from './Transcript.js'
import {inkColor, type Theme} from './theme.js'

export interface RunChoice {
  id: string
  label: string
}

export function runChoices(items: TranscriptItem[]): RunChoice[] {
  return items.flatMap((item) => {
    if (item.kind !== 'message' || item.message.role !== 'assistant' || !item.message.run_id
      || !item.message.run_status || !['succeeded', 'failed', 'canceled'].includes(item.message.run_status)) return []
    const summary = item.message.content.replace(/\s+/gu, ' ').trim() || '无回答内容'
    return [{id: item.message.run_id, label: summary.slice(0, 52)}]
  }).reverse()
}

export function RunPicker({runs, theme, onSelect, onCancel}: {
  runs: RunChoice[]
  theme: Theme
  onSelect: (runId: string) => void
  onCancel: () => void
}) {
  const [selected, setSelected] = useState(0)
  useInput((_input, key) => {
    if (key.escape) return onCancel()
    if (key.upArrow) return setSelected((value) => (value - 1 + runs.length) % runs.length)
    if (key.downArrow) return setSelected((value) => (value + 1) % runs.length)
    if (key.return && runs[selected]) onSelect(runs[selected].id)
  })
  return (
    <Box flexDirection="column" marginTop={1} paddingLeft={1}>
      <Text bold {...inkColor(theme.warning)}>选择要保留的历史检查点</Text>
      <Text dimColor>选择一个运行检查点，下一步再决定回退会话、代码或两者。</Text>
      <Box flexDirection="column" marginTop={1}>
        {runs.slice(Math.max(0, selected - 5), Math.max(0, selected - 5) + 9).map((run) => {
          const active = run.id === runs[selected]?.id
          return <Text wrap="truncate-end" key={run.id} {...inkColor(active ? theme.accentStrong : undefined)}>{active ? '❯' : ' '} {run.label}<Text dimColor>  {run.id.slice(0, 8)}</Text></Text>
        })}
      </Box>
      <Text dimColor>↑↓ 选择 · Enter 下一步 · Esc 取消</Text>
    </Box>
  )
}

const rollbackModes = [
  {id: 'context' as const, label: '仅会话', detail: '隐藏检查点之后的消息，保留当前文件'},
  {id: 'code' as const, label: '仅代码', detail: '恢复检查点之后的代码改动，保留会话'},
  {id: 'both' as const, label: '代码与会话', detail: '同时恢复工作区并回退会话'},
]

export function RollbackPrompt({runId, theme, onSelect, onCancel}: {
  runId: string
  theme: Theme
  onSelect: (mode: 'code' | 'context' | 'both') => void
  onCancel: () => void
}) {
  const [selected, setSelected] = useState(0)
  useInput((_input, key) => {
    if (key.escape) return onCancel()
    if (key.upArrow) return setSelected((value) => (value - 1 + rollbackModes.length) % rollbackModes.length)
    if (key.downArrow) return setSelected((value) => (value + 1) % rollbackModes.length)
    const mode = rollbackModes[selected]
    if (key.return && mode) onSelect(mode.id)
  })
  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.warning} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.warning)}>回退检查点 · {runId.slice(0, 8)}</Text>
      {rollbackModes.map((mode, index) => (
        <Text wrap="truncate-end" key={mode.id} {...inkColor(index === selected ? theme.accentStrong : undefined)}>
          {index === selected ? '❯' : ' '} <Text bold={index === selected}>{mode.label}</Text><Text dimColor>  {mode.detail}</Text>
        </Text>
      ))}
      <Text dimColor>↑↓ 选择 · Enter 确认回退 · Esc 取消</Text>
    </Box>
  )
}
