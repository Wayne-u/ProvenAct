import type {ReactNode} from 'react'
import {Box, Text, useWindowSize} from 'ink'

import {inkColor, type Theme} from './theme.js'

export interface ComposerStatus {
  model: string
  thinking: string
  projectPath?: string
  gitBranch?: string
  permission: 'ask' | 'auto' | 'full_access'
  contextPercent?: number
  agentMode: 'default' | 'plan'
  inputMode?: 'chat' | 'shell'
}

const permissionLabels = {ask: 'Ask', auto: 'Auto', full_access: 'Full Access'} as const

export function permissionLabel(value: keyof typeof permissionLabels): string {
  return permissionLabels[value]
}

function Segment({maxWidth, children}: {
  maxWidth: number
  children: ReactNode
}) {
  return <Box maxWidth={maxWidth} flexShrink={0}>
    <Text wrap="truncate-end"> · {children}</Text>
  </Box>
}

function cellWidth(value: string): number {
  return [...value].reduce((width, character) => (
    width + (/\p{Script=Han}|\p{Script=Hiragana}|\p{Script=Katakana}|\p{Script=Hangul}/u.test(character) ? 2 : 1)
  ), 0)
}

type StatusWidths = [number, number, number, number]

function allocateWidths(values: readonly [string, string, string, string], budget: number): StatusWidths {
  const specs = values.map((value, index) => ({
    index, value, desired: cellWidth(value) + 3, minimum: Math.min(cellWidth(value) + 3, index === 1 ? 7 : 8),
  })).filter((spec) => spec.value)
  while (specs.length > 1 && specs.reduce((sum, item) => sum + item.minimum, 0) > budget) specs.pop()
  const widths: StatusWidths = [0, 0, 0, 0]
  for (const spec of specs) widths[spec.index] = Math.min(spec.minimum, budget)
  let remaining = Math.max(0, budget - widths.reduce((sum, width) => sum + width, 0))
  while (remaining > 0) {
    const expandable = specs.filter((spec) => (widths[spec.index] ?? 0) < spec.desired)
    if (!expandable.length) break
    for (const spec of expandable) {
      widths[spec.index] = (widths[spec.index] ?? 0) + 1
      remaining -= 1
      if (!remaining) break
    }
  }
  return widths
}

export function StatusBar({status, theme}: {
  status: ComposerStatus
  theme: Theme
}) {
  const {columns} = useWindowSize()
  const plan = status.agentMode === 'plan'
  const shell = status.inputMode === 'shell'
  const mode = shell ? 'Shell' : plan ? 'Plan' : 'Build'
  const permission = shell ? 'Unrestricted' : permissionLabel(status.permission)
  const context = shell || status.contextPercent === undefined ? undefined : `Context ${status.contextPercent}% used`
  const flexible = [shell ? 'PowerShell' : status.model, shell ? '' : status.thinking, status.projectPath ?? '', status.gitBranch ?? ''] as const
  const reserved = cellWidth(mode) + cellWidth(permission) + 3 + (context ? cellWidth(context) + 3 : 0)
  const widths = allocateWidths(flexible, Math.max(0, columns - 4 - reserved))
  return <Box paddingX={1}>
    <Box flexShrink={0}><Text bold {...inkColor(shell ? theme.shell : plan ? theme.warning : theme.info)}>{mode}</Text></Box>
    {widths[0] > 0 && <Segment maxWidth={widths[0]}>{flexible[0]}</Segment>}
    {widths[1] > 0 && <Segment maxWidth={widths[1]}><Text dimColor>{flexible[1]}</Text></Segment>}
    {status.projectPath && widths[2] > 0 && <Segment maxWidth={widths[2]}><Text {...inkColor(theme.success)}>{status.projectPath}</Text></Segment>}
    {status.gitBranch && widths[3] > 0 && <Segment maxWidth={widths[3]}><Text {...inkColor(theme.info)}>{status.gitBranch}</Text></Segment>}
    <Segment maxWidth={cellWidth(permission) + 3}><Text {...inkColor(shell ? theme.shell : theme.mode)}>{permission}</Text></Segment>
    {context && <Segment maxWidth={cellWidth(context) + 3}><Text {...inkColor(theme.accentStrong)}>{context}</Text></Segment>}
  </Box>
}
