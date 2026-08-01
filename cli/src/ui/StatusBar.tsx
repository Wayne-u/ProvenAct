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

export function StatusBar({status, theme}: {
  status: ComposerStatus
  theme: Theme
}) {
  const {columns} = useWindowSize()
  const plan = status.agentMode === 'plan'
  const modelWidth = columns < 64 ? 8 : columns < 70 ? 14 : columns < 80 ? 18 : 22
  const showThinking = columns >= 64
  const showProject = Boolean(status.projectPath) && columns >= 96
  const showGit = Boolean(status.gitBranch) && columns >= 113
  return <Box paddingX={1}>
    <Box flexShrink={0}><Text bold {...inkColor(plan ? theme.warning : theme.info)}>{plan ? 'Plan' : 'Build'}</Text></Box>
    <Segment maxWidth={modelWidth}>{status.model}</Segment>
    {showThinking && <Segment maxWidth={columns < 80 ? 8 : 11}><Text dimColor>{status.thinking}</Text></Segment>}
    {showProject && <Segment maxWidth={22}><Text {...inkColor(theme.success)}>{status.projectPath}</Text></Segment>}
    {showGit && <Segment maxWidth={17}><Text {...inkColor(theme.info)}>{status.gitBranch}</Text></Segment>}
    <Segment maxWidth={14}><Text {...inkColor(theme.mode)}>{permissionLabel(status.permission)}</Text></Segment>
    {status.contextPercent !== undefined && <Segment maxWidth={20}>
      <Text {...inkColor(theme.accentStrong)}>Context {status.contextPercent}% used</Text>
    </Segment>}
  </Box>
}
