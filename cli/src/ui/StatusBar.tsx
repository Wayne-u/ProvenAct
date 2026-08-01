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

function Slot({width, children}: {width: number; children: ReactNode}) {
  return <Box width={width} flexShrink={0}><Text wrap="truncate-end">{children}</Text></Box>
}

export function StatusBar({status, theme}: {
  status: ComposerStatus
  theme: Theme
}) {
  const {columns} = useWindowSize()
  const plan = status.agentMode === 'plan'
  const regular = columns >= 80
  const showContext = status.contextPercent !== undefined && columns >= 64
  const showProject = Boolean(status.projectPath) && columns >= 102
  const showGit = Boolean(status.gitBranch) && columns >= 120
  return <Box paddingX={1}>
    <Slot width={8}><Text bold {...inkColor(plan ? theme.warning : theme.info)}>{plan ? 'Plan ·' : 'Build ·'}</Text></Slot>
    <Slot width={regular ? 22 : 18}><Text>{status.model}</Text></Slot>
    {regular && <Slot width={12}><Text dimColor>· {status.thinking}</Text></Slot>}
    {showProject && <Slot width={22}><Text {...inkColor(theme.success)}>· {status.projectPath}</Text></Slot>}
    {showGit && <Slot width={18}><Text {...inkColor(theme.info)}>· {status.gitBranch}</Text></Slot>}
    <Slot width={15}><Text {...inkColor(theme.mode)}>· {permissionLabel(status.permission)}</Text></Slot>
    {showContext && <Slot width={19}><Text {...inkColor(theme.accentStrong)}>· Context {status.contextPercent}% used</Text></Slot>}
  </Box>
}
