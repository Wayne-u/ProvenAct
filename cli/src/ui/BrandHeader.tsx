import {Box, Text} from 'ink'

import type {NavigationSnapshot} from '../domain/navigation.js'
import {permissionLabel} from './StatusBar.js'
import {inkColor, type Theme} from './theme.js'

export function BrandHeader({navigation, theme, narrow}: {
  navigation: NavigationSnapshot
  theme: Theme
  narrow: boolean
}) {
  const conversation = navigation.conversation?.title ?? '未选择对话'
  const project = navigation.project?.name ?? '未选择项目'
  const profile = navigation.profile?.name ?? '未选择模型'
  return (
    <Box flexDirection={narrow ? 'column' : 'row'} justifyContent="space-between">
      <Text><Text bold {...inkColor(theme.accent)}>MY RAG</Text><Text dimColor>  {project} / {conversation}</Text></Text>
      <Text dimColor>{profile} · {navigation.conversation?.agent_mode === 'plan' ? 'Plan' : 'Agent'} · {navigation.conversation ? permissionLabel(navigation.conversation.permission_mode) : 'Ask'}</Text>
    </Box>
  )
}
