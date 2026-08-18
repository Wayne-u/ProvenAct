import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {SlashCommand} from './CommandMenu.js'
import type {PickerItem} from './Picker.js'
import {preferenceItems} from './preferences.js'

export function buildPickerItems(navigation: NavigationSnapshot): PickerItem[] {
  return [
    ...navigation.projects.map((item) => ({
      id: item.id, kind: 'project' as const, label: item.name, description: `项目 · ${item.root_path}`,
    })),
    ...navigation.conversations.map((item) => ({
      id: item.id, kind: 'conversation' as const, label: item.title,
      description: `对话${item.active_run_status ? ` · ${item.active_run_status}` : ''}`,
    })),
    ...navigation.profiles.filter((item) => item.kind === 'chat' && item.is_enabled).map((item) => ({
      id: item.id, kind: 'profile' as const, label: item.model,
      description: `${item.name} · ${item.provider}${item.supports_vision ? ' · 视觉' : ''}`,
    })),
  ]
}

export function visiblePickerItems(kind: PickerItem['kind'] | undefined, items: PickerItem[]): PickerItem[] {
  if (!kind) return items
  if (kind in preferenceItems) return preferenceItems[kind as keyof typeof preferenceItems]
  return items.filter((item) => item.kind === kind)
}

const pickerTitles: Record<PickerItem['kind'], string> = {
  project: '切换项目', conversation: '切换对话', profile: '模型与视觉能力',
  permission: '权限模式', thinking: 'Thinking 强度', agent: '运行模式', clear: '清空当前会话',
}

export function pickerTitle(kind: PickerItem['kind'] | undefined): string {
  return kind ? pickerTitles[kind] : '切换上下文'
}

export function selectedPickerId(
  kind: PickerItem['kind'] | undefined,
  navigation: NavigationSnapshot,
  permission: PermissionMode,
  thinking: ThinkingEffort,
  agent: AgentMode,
): string | undefined {
  if (kind === 'project') return navigation.project?.id
  if (kind === 'conversation') return navigation.conversation?.id
  if (kind === 'profile') return navigation.profile?.id
  if (kind === 'permission') return permission
  if (kind === 'thinking') return thinking
  if (kind === 'agent') return agent
  return kind === 'clear' ? 'cancel' : undefined
}

export function helpText(commands: SlashCommand[]): string {
  const shortcuts = [
    'Ctrl+P：切换项目、对话或模型',
    'Shift+Tab：切换 Build / Plan 模式',
    'Alt+G：运行期间将当前输入或待处理消息直接转为引导',
    'Ctrl+O：在原位展开工具摘要、完整详情或全部收起',
    'Ctrl+B：查看当前会话的后台任务、输出和停止操作',
    'PgUp / PgDn：滚动会话视口',
    'Ctrl+E：使用系统编辑器编写多行提示',
    'Ctrl+C：取消运行、清空草稿或退出',
  ].map((item) => `- **${item}**`).join('\n')
  const commandList = commands.map((item) => (
    `- **${item.name}${item.argument ? ` ${item.argument}` : ''}**：${item.description}`
  )).join('\n')
  return `# 快捷操作\n\n${shortcuts}\n\n${commandList}`
}
