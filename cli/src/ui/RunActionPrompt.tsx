import {useState} from 'react'
import {Box, Text} from 'ink'

import type {RevertCheckpoint} from '../domain/chat.js'
import type {TranscriptItem} from './Transcript.js'
import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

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

function checkpointTime(value: string): string {
  return new Intl.DateTimeFormat('zh-CN', {hour: '2-digit', minute: '2-digit'}).format(new Date(value))
}

function CheckpointMeta({checkpoint, theme, prefix = ''}: {
  checkpoint: RevertCheckpoint
  theme: Theme
  prefix?: string
}) {
  const state = checkpoint.status === 'succeeded' ? '完成' : checkpoint.status === 'failed' ? '失败' : '取消'
  const changes = checkpoint.workspace_change_count
    ? `${checkpoint.workspace_change_count} 个文件变更`
    : '无 Agent 文件变更'
  const source = checkpoint.run_kind === 'manual_shell' ? 'User Shell' : 'Agent'
  return <Text wrap="truncate-end">
    <Text dimColor>{prefix}{state} · {changes}</Text>
    {checkpoint.added_lines > 0 && <><Text dimColor> · </Text><Text bold {...inkColor(theme.danger)}>+{checkpoint.added_lines}</Text></>}
    {checkpoint.deleted_lines > 0 && <><Text dimColor> · </Text><Text bold {...inkColor(theme.success)}>-{checkpoint.deleted_lines}</Text></>}
    <Text dimColor> · {source} · Context Gen {checkpoint.generation}</Text>
  </Text>
}

export function RunPicker({runs, theme, initialRunId, onSelect, onCancel}: {
  runs: RevertCheckpoint[]
  theme: Theme
  initialRunId?: string
  onSelect: (checkpoint: RevertCheckpoint) => void
  onCancel: () => void
}) {
  const [selected, setSelected] = useState(() => Math.max(
    0,
    runs.findIndex((checkpoint) => checkpoint.run_id === initialRunId),
  ))
  useKeyInput((_input, key) => {
    if (key.escape) return onCancel()
    if (key.upArrow) return setSelected((value) => (value - 1 + runs.length) % runs.length)
    if (key.downArrow) return setSelected((value) => (value + 1) % runs.length)
    if (key.return && runs[selected]) onSelect(runs[selected])
  })
  const start = Math.max(0, Math.min(selected - 3, runs.length - 7))
  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.secondary} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.warning)}>Rewind · 选择会话检查点</Text>
      <Text dimColor>将保留所选任务及之前的历史；下一页选择恢复会话、代码或两者。</Text>
      <Box flexDirection="column" marginTop={1}>
        {runs.slice(start, start + 7).map((checkpoint, index) => {
          const active = start + index === selected
          return <Box flexDirection="column" key={checkpoint.run_id}>
            <Text wrap="truncate-end" {...inkColor(active ? theme.accentStrong : undefined)}>
              {active ? '❯' : ' '} {checkpoint.is_current ? '●' : '○'} <Text dimColor>{checkpointTime(checkpoint.created_at)}</Text>
              {' '}<Text bold={active}>{checkpoint.prompt.replace(/\s+/gu, ' ')}</Text>
              {checkpoint.is_current && <Text {...inkColor(theme.success)}>  (current)</Text>}
            </Text>
            <CheckpointMeta checkpoint={checkpoint} theme={theme} prefix={`  ${active ? '┃' : '│'} `} />
          </Box>
        })}
      </Box>
      <Text dimColor>↑↓ 选择 · Enter 下一步 · Esc 取消</Text>
    </Box>
  )
}

const rollbackModes = [
  {id: 'both' as const, label: '恢复代码与会话', detail: '工作区恢复到完整快照，并隐藏之后的会话'},
  {id: 'context' as const, label: '仅恢复会话', detail: '隐藏检查点之后的消息，保留当前文件'},
  {id: 'code' as const, label: '仅恢复代码', detail: '撤销之后由 Agent 记录的源码补丁，保留会话'},
]

export function RollbackPrompt({checkpoint, theme, onSelect, onBack}: {
  checkpoint: RevertCheckpoint
  theme: Theme
  onSelect: (mode: 'code' | 'context' | 'both') => void
  onBack: () => void
}) {
  const [selected, setSelected] = useState(0)
  useKeyInput((_input, key) => {
    if (key.escape) return onBack()
    if (key.upArrow) return setSelected((value) => (value - 1 + rollbackModes.length) % rollbackModes.length)
    if (key.downArrow) return setSelected((value) => (value + 1) % rollbackModes.length)
    const mode = rollbackModes[selected]
    if (key.return && mode) onSelect(mode.id)
  })
  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.warning} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.warning)}>Rewind · 确认恢复</Text>
      <Text>恢复到下列任务完成后的检查点：</Text>
      <Box borderStyle="single" borderLeft borderRight={false} borderTop={false} borderBottom={false} borderLeftColor={theme.secondary} paddingLeft={1} marginY={1}>
        <Text wrap="wrap">{checkpoint.prompt}</Text>
      </Box>
      <CheckpointMeta checkpoint={checkpoint} theme={theme} />
      {checkpoint.changed_paths.length > 0 && <Text wrap="truncate-end" dimColor>
        该任务变更 · {checkpoint.changed_paths.slice(0, 4).join('、')}
        {checkpoint.changed_paths.length > 4 ? ` 等 ${checkpoint.changed_paths.length} 项` : ''}
      </Text>}
      <Box flexDirection="column" marginTop={1}>
        {rollbackModes.map((mode, index) => (
          <Text wrap="truncate-end" key={mode.id} {...inkColor(index === selected ? theme.accentStrong : undefined)}>
            {index === selected ? '❯' : ' '} {index + 1}. <Text bold={index === selected}>{mode.label}</Text>
            <Text dimColor>  {mode.detail}</Text>
          </Text>
        ))}
      </Box>
      <Text {...inkColor(theme.warning)}>注意 · “仅恢复代码”不处理手动 Shell 或外部编辑产生的未审计改动。</Text>
      <Text dimColor>↑↓ 选择 · Enter 确认 · Esc 返回检查点列表</Text>
    </Box>
  )
}
