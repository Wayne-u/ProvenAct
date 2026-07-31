import {Box, Text, useInput} from 'ink'

import type {ApprovalDecision, ToolApproval} from '../domain/chat.js'
import {inkColor, type Theme} from './theme.js'

export function ApprovalPrompt({approval, theme, onDecision}: {
  approval: ToolApproval
  theme: Theme
  onDecision: (decision: ApprovalDecision) => void
}) {
  useInput((input, key) => {
    if (input === '1' || input.toLowerCase() === 'y') onDecision('once')
    if (approval.can_grant_conversation && (input === '2' || input.toLowerCase() === 'a')) {
      onDecision('conversation')
    }
    if (input === '3' || input.toLowerCase() === 'n' || key.escape) onDecision('reject')
  })

  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.warning} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.warning)}>需要批准 · {approval.tool_name}</Text>
      <Text>{approval.reason}</Text>
      {approval.command && <Text><Text dimColor>命令  </Text>{approval.command}</Text>}
      <Text><Text dimColor>目录  </Text>{approval.cwd}</Text>
      {approval.targets.length > 0 && <Text><Text dimColor>目标  </Text>{approval.targets.join('、')}</Text>}
      {approval.risk_types.length > 0 && <Text {...inkColor(theme.danger)}>风险  {approval.risk_types.join('、')}</Text>}
      <Text>
        <Text bold {...inkColor(theme.accent)}>[1/Y] 仅本次</Text>
        {approval.can_grant_conversation && <Text>  [2/A] 本对话</Text>}
        <Text>  [3/N/Esc] 拒绝</Text>
      </Text>
    </Box>
  )
}
