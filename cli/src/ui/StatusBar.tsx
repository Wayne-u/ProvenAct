import {Box, Text} from 'ink'

import {inkColor, type Theme} from './theme.js'

export interface ComposerStatus {
  model: string
  thinking: string
  projectPath?: string
  gitBranch?: string
  permission: 'ask' | 'auto' | 'full_access'
  contextPercent?: number
  agentMode: 'default' | 'plan'
}

const permissionLabels = {ask: 'Ask', auto: 'Auto', full_access: 'Full Access'} as const

export function permissionLabel(value: keyof typeof permissionLabels): string {
  return permissionLabels[value]
}

export function StatusBar({status, theme, narrow}: {
  status: ComposerStatus
  theme: Theme
  narrow: boolean
}) {
  const summary = (
    <Text wrap="truncate-end">
      <Text {...inkColor(theme.warning)}>{status.model} {status.thinking}</Text>
      {status.projectPath && <Text> · <Text {...inkColor(theme.success)}>{status.projectPath}</Text></Text>}
      {status.gitBranch && <Text> · <Text {...inkColor(theme.info)}>{status.gitBranch}</Text></Text>}
      <Text> · <Text {...inkColor(theme.mode)}>{permissionLabel(status.permission)}</Text></Text>
      {status.contextPercent !== undefined && <Text> · <Text {...inkColor(theme.accentStrong)}>Context {status.contextPercent}% used</Text></Text>}
    </Text>
  )
  return (
    <Box flexDirection={narrow ? 'column' : 'row'} justifyContent="space-between" paddingX={1}>
      {summary}
      <Text {...inkColor(theme.mode)}>{status.agentMode === 'plan' ? 'Plan mode' : 'Agent mode'}</Text>
    </Box>
  )
}
