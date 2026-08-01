import {Box, Text} from 'ink'

import type {ContextBudget} from '../domain/chat.js'
import {inkColor, type Theme} from './theme.js'

function tokens(value: number): string {
  return value >= 1_000 ? `${(value / 1_000).toFixed(value >= 10_000 ? 0 : 1)}K` : String(value)
}

function BudgetRow({label, value, limit, theme}: {
  label: string
  value: number
  limit: number
  theme: Theme
}) {
  const percent = Math.round(value / limit * 100)
  const filled = Math.min(20, Math.round(percent / 5))
  return (
    <Text wrap="truncate-end">
      <Text dimColor>{label.padEnd(14)}</Text>
      <Text {...inkColor(theme.accentStrong)}>{'█'.repeat(filled)}</Text><Text dimColor>{'░'.repeat(20 - filled)}</Text>
      {' '}<Text bold>{tokens(value)}</Text><Text dimColor> · {percent}%</Text>
    </Text>
  )
}

export function ContextPanel({budget, theme}: {budget?: ContextBudget; theme: Theme}) {
  if (!budget) return <Text dimColor>当前没有可显示的上下文预算。</Text>
  return (
    <Box flexDirection="column" borderStyle="round" borderColor={theme.secondary} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.accentStrong)}>上下文预算</Text>
      <BudgetRow label="当前模型输入" value={budget.model_visible_tokens} limit={budget.input_limit} theme={theme} />
      <BudgetRow label="会话内容" value={budget.semantic_tokens + budget.dialogue_tokens} limit={budget.input_limit} theme={theme} />
      <BudgetRow label="工具与 Skill" value={budget.tool_schema_tokens + budget.skill_catalog_tokens + budget.active_skill_tokens} limit={budget.input_limit} theme={theme} />
      <Text dimColor>输入上限 {tokens(budget.input_limit)} · 剩余 {tokens(budget.remaining_tokens)} · L3 触发 {Math.round(budget.compaction_trigger_ratio * 100)}%</Text>
      <Text dimColor>按 Esc 返回</Text>
    </Box>
  )
}
