import {useState} from 'react'
import {Box, Text} from 'ink'

import type {ApprovalDecision, ToolApproval} from '../domain/chat.js'
import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

const toolLabels: Record<string, string> = {
  shell: '运行 Shell 命令',
  edit_file: '编辑文件',
  read_file: '读取文本文件',
  web_fetch: '读取网页',
  web_search: '搜索网页',
}

export function ApprovalPrompt({approval, theme, active = true, onDecision}: {
  approval: ToolApproval
  theme: Theme
  active?: boolean
  onDecision: (decision: ApprovalDecision) => void
}) {
  const options: {decision: ApprovalDecision; label: string; shortcut: string}[] = [
    {decision: 'once', label: '仅本次允许', shortcut: '1 / Y'},
    ...(approval.can_grant_conversation
      ? [{decision: 'conversation' as const, label: '本对话允许', shortcut: '2 / A'}]
      : []),
    {decision: 'reject', label: '拒绝', shortcut: '3 / N'},
  ]
  const [selected, setSelected] = useState(0)
  useKeyInput((input, key) => {
    if (key.upArrow || key.leftArrow) setSelected((current) => (current - 1 + options.length) % options.length)
    else if (key.downArrow || key.rightArrow) setSelected((current) => (current + 1) % options.length)
    else if (key.return) onDecision(options[selected]!.decision)
    else if (input === '1' || input.toLowerCase() === 'y') onDecision('once')
    else if (approval.can_grant_conversation && (input === '2' || input.toLowerCase() === 'a')) onDecision('conversation')
    else if (input === '3' || input.toLowerCase() === 'n' || key.escape) onDecision('reject')
  }, {isActive: active})

  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.warning} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.warning)}>需要批准 · {toolLabels[approval.tool_name] ?? approval.tool_name}</Text>
      <Text>{approval.reason}</Text>
      {approval.command && <Text wrap="truncate-end"><Text dimColor>命令  </Text>{approval.command}</Text>}
      <Text wrap="truncate-end"><Text dimColor>目录  </Text>{approval.cwd}</Text>
      {approval.targets.length > 0 && <Text wrap="truncate-end"><Text dimColor>目标  </Text>{approval.targets.join('、')}</Text>}
      {approval.risk_types.length > 0 && <Text wrap="truncate-end" {...inkColor(theme.danger)}>风险  {approval.risk_types.join('、')}</Text>}
      <Box flexDirection="column" marginTop={1}>
        {options.map((option, index) => (
          <Text key={option.decision} bold={index === selected} {...inkColor(index === selected ? theme.accent : theme.secondary)}>
            {index === selected ? '❯' : ' '} {option.label}<Text dimColor>  {option.shortcut}</Text>
          </Text>
        ))}
      </Box>
      <Text dimColor>↑↓ 选择 · Enter 确认 · Esc 拒绝</Text>
    </Box>
  )
}
