import {Box, Text} from 'ink'
import {basename} from 'node:path'

import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {SkillSummary} from '../core/schemas.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import {permissionLabel} from './StatusBar.js'
import {inkColor, type Theme} from './theme.js'

const starters = ['梳理当前项目并规划下一步', '结合 @知识库 查找资料', '分析 @文件 并直接实施']

function ContextRow({label, value, theme}: {label: string; value: string; theme: Theme}) {
  return (
    <Box>
      <Text wrap="truncate-end">
        <Text {...inkColor(theme.secondary)}>{label.padEnd(6)}</Text>
        <Text>{value}</Text>
      </Text>
    </Box>
  )
}

export function WelcomePanel({
  navigation, theme, narrow, skills = [], gitBranch,
  thinkingEffort = 'medium', permissionMode = 'ask', agentMode = 'default',
}: {
  navigation: NavigationSnapshot
  theme: Theme
  narrow: boolean
  skills?: SkillSummary[]
  gitBranch?: string
  thinkingEffort?: ThinkingEffort
  permissionMode?: PermissionMode
  agentMode?: AgentMode
}) {
  const project = navigation.project
  const conversation = navigation.conversation
  const profile = navigation.profile
  const workingDirectory = project?.root_path ?? navigation.workingDirectory
  const mode = agentMode === 'plan' ? 'Plan' : 'Build'
  const permission = permissionLabel(permissionMode)
  const thinking = conversation && !conversation.thinking_enabled ? 'off' : thinkingEffort
  const enabledSkills = skills.filter((skill) => skill.enabled && skill.valid).length
  const knowledge = project?.knowledge_bases ?? []
  const knowledgeLabel = knowledge.length ? `${knowledge.length} · ${knowledge.slice(0, 2).map((item) => item.name).join('、')}` : '0'
  const model = profile ? `${profile.model} · ${profile.name}${profile.supports_vision ? ' · 视觉' : ''}` : '未选择'
  const border = agentMode === 'plan' ? theme.warning : theme.info

  return (
    <Box
      flexDirection="column"
      borderStyle="round"
      borderColor={border}
      paddingX={narrow ? 1 : 2}
      paddingY={1}
      width={narrow ? undefined : 82}
    >
      <Box flexDirection={narrow ? 'column' : 'row'} justifyContent="space-between">
        <Text>
          <Text bold {...inkColor(theme.accentStrong)}>◆ ProvenAct</Text>
          <Text dimColor>  agentic workspace</Text>
        </Text>
        {!narrow && <Text dimColor>LOCAL-FIRST · STREAMING</Text>}
      </Box>

      <Box flexDirection="column" marginTop={1}>
        <Text bold>准备就绪</Text>
        <Text dimColor>描述目标，或用 @ 添加文件与知识库；ProvenAct 会在当前目录推进任务。</Text>
      </Box>

      <Box flexDirection="column" marginTop={1}>
        {starters.slice(0, narrow ? 2 : 3).map((item) => (
          <Text key={item} dimColor>· {item}</Text>
        ))}
      </Box>

      <Box flexDirection={narrow ? 'column' : 'row'} gap={narrow ? 0 : 4} marginTop={1}>
        <Box flexDirection="column" minWidth={narrow ? undefined : 32}>
          <ContextRow label="项目" value={project?.name ?? (workingDirectory ? `${basename(workingDirectory)}（待创建）` : '未选择')} theme={theme} />
          <ContextRow label="目录" value={workingDirectory ?? '—'} theme={theme} />
        </Box>
        <Box flexDirection="column">
          <ContextRow label="Git" value={gitBranch ?? '—'} theme={theme} />
        </Box>
        <Box flexDirection="column">
          <ContextRow label="模型" value={model} theme={theme} />
          <ContextRow label="运行" value={`${mode} · Thinking ${thinking}`} theme={theme} />
          <ContextRow label="权限" value={permission} theme={theme} />
        </Box>
      </Box>
      <Box marginTop={1}>
        <Text dimColor>知识库 {knowledgeLabel} · Skill {enabledSkills} 已启用 · /manage 管理工作区</Text>
      </Box>
    </Box>
  )
}
