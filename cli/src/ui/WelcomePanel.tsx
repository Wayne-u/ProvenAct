import {Box, Text} from 'ink'

import type {NavigationSnapshot} from '../domain/navigation.js'
import {inkColor, type Theme} from './theme.js'

const starters = [
  '梳理当前项目，并告诉我从哪里开始',
  '从知识库中查找与当前任务相关的资料',
  '分析一个文件，并给出清晰的下一步建议',
]

function ContextRow({label, value, theme}: {label: string; value: string; theme: Theme}) {
  return (
    <Text wrap="truncate-end">
      <Text {...inkColor(theme.secondary)}>{label.padEnd(6)}</Text>
      <Text>{value}</Text>
    </Text>
  )
}

export function WelcomePanel({navigation, theme, narrow}: {
  navigation: NavigationSnapshot
  theme: Theme
  narrow: boolean
}) {
  const project = navigation.project
  const conversation = navigation.conversation
  const profile = navigation.profile
  const mode = conversation?.agent_mode === 'plan' ? 'Plan' : 'Agent'
  const rawPermission = conversation?.permission_mode
  const permission = rawPermission
    ? rawPermission[0]?.toUpperCase() + rawPermission.slice(1)
    : undefined

  return (
    <Box
      flexDirection="column"
      borderStyle="round"
      borderColor={theme.secondary}
      paddingX={narrow ? 1 : 2}
      paddingY={1}
      width={narrow ? undefined : 78}
    >
      <Box flexDirection={narrow ? 'column' : 'row'} justifyContent="space-between">
        <Text>
          <Text bold {...inkColor(theme.accentStrong)}>◆ MY RAG</Text>
          <Text dimColor>  local knowledge agent</Text>
        </Text>
        {!narrow && <Text dimColor>本地优先 · 流式响应</Text>}
      </Box>

      <Box flexDirection="column" marginTop={1}>
        <Text bold>从这里开始</Text>
        <Text dimColor>描述你想完成的事，MY RAG 会结合项目与本地知识推进任务。</Text>
      </Box>

      <Box flexDirection="column" marginTop={1}>
        {starters.slice(0, narrow ? 2 : 3).map((item) => (
          <Text key={item}><Text {...inkColor(theme.accent)}>›</Text> <Text dimColor>{item}</Text></Text>
        ))}
      </Box>

      <Box flexDirection={narrow ? 'column' : 'row'} gap={narrow ? 0 : 4} marginTop={1}>
        <Box flexDirection="column" minWidth={narrow ? undefined : 32}>
          <ContextRow label="项目" value={project?.name ?? '未选择'} theme={theme} />
          <ContextRow label="目录" value={project?.root_path ?? '—'} theme={theme} />
        </Box>
        <Box flexDirection="column">
          <ContextRow label="模型" value={profile?.name ?? '未选择'} theme={theme} />
          <ContextRow label="模式" value={conversation ? `${mode} · ${permission}` : '未选择'} theme={theme} />
        </Box>
      </Box>
    </Box>
  )
}
