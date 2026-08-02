import {Box, Text, useWindowSize} from 'ink'

import type {ContextBudget} from '../domain/chat.js'
import {inkColor, type Theme} from './theme.js'

function tokens(value: number): string {
  return value >= 1_000 ? `${(value / 1_000).toFixed(value >= 10_000 ? 0 : 1)}K` : String(value)
}

function BudgetRow({label, value, limit, theme, barWidth}: {
  label: string
  value: number
  limit: number
  theme: Theme
  barWidth: number
}) {
  const percent = Math.round(value / limit * 100)
  const filled = Math.min(barWidth, Math.round(percent / 100 * barWidth))
  return (
    <Box>
      <Box width={15}><Text dimColor>{label}</Text></Box>
      <Text {...inkColor(theme.accentStrong)}>{'█'.repeat(filled)}</Text>
      <Text dimColor>{'░'.repeat(barWidth - filled)}</Text>
      <Box marginLeft={1} width={12}><Text bold>{tokens(value)}</Text><Text dimColor> · {percent}%</Text></Box>
    </Box>
  )
}

export function ContextPanel({budget, theme}: {budget?: ContextBudget; theme: Theme}) {
  const {columns} = useWindowSize()
  if (!budget) return <Text dimColor>当前没有可显示的上下文预算。</Text>
  const barWidth = Math.max(8, Math.min(28, columns - 32))
  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.secondary} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.accentStrong)}>上下文预算</Text>
      <BudgetRow label="当前模型输入" value={budget.model_visible_tokens} limit={budget.input_limit} theme={theme} barWidth={barWidth} />
      <BudgetRow label="会话内容" value={budget.semantic_tokens + budget.dialogue_tokens} limit={budget.input_limit} theme={theme} barWidth={barWidth} />
      <BudgetRow label="工具与 Skill" value={budget.tool_schema_tokens + budget.skill_catalog_tokens + budget.active_skill_tokens} limit={budget.input_limit} theme={theme} barWidth={barWidth} />
      <Text dimColor>输入上限 {tokens(budget.input_limit)} · 剩余 {tokens(budget.remaining_tokens)}</Text>
      <Text dimColor>L3 触发 {Math.round(budget.compaction_trigger_ratio)}% · 回落目标 {Math.round(budget.compaction_target_ratio)}%</Text>
      <Text dimColor>Esc 或 /context 收起</Text>
    </Box>
  )
}
