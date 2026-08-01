import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {PickerItem} from './Picker.js'

export type PreferenceKind = 'permission' | 'thinking' | 'agent'

export interface PreferenceContext {
  navigation: NavigationSnapshot
  thinkingEffort: ThinkingEffort
  permissionMode: PermissionMode
  agentMode: AgentMode
}

export function withAgentMode(navigation: NavigationSnapshot, agentMode: AgentMode): NavigationSnapshot {
  if (!navigation.conversation) return navigation
  const conversation = {...navigation.conversation, agent_mode: agentMode}
  return {
    ...navigation,
    conversation,
    conversations: navigation.conversations.map((item) => item.id === conversation.id ? conversation : item),
  }
}

export const preferenceItems: Record<PreferenceKind | 'clear', PickerItem[]> = {
  permission: [
    {id: 'ask', kind: 'permission', label: '请求批准', description: '外部文件和联网操作始终询问'},
    {id: 'auto', kind: 'permission', label: '替我审批', description: '仅风险操作请求批准'},
    {id: 'full_access', kind: 'permission', label: '完全访问权限', description: '不限制联网和文件访问'},
  ],
  thinking: [
    {id: 'off', kind: 'thinking', label: '关闭', description: '不使用额外思考'},
    {id: 'low', kind: 'thinking', label: '低', description: '更快、更省 Token'},
    {id: 'medium', kind: 'thinking', label: '中', description: '速度与推理平衡'},
    {id: 'high', kind: 'thinking', label: '高', description: '加强复杂任务推理'},
    {id: 'xhigh', kind: 'thinking', label: '极高', description: '用于高难度任务'},
    {id: 'max', kind: 'thinking', label: '最大', description: '使用最高思考强度'},
  ],
  agent: [
    {id: 'default', kind: 'agent', label: 'Build mode', description: '可执行工具与修改'},
    {id: 'plan', kind: 'agent', label: 'Plan mode', description: '只调查与规划'},
  ],
  clear: [
    {id: 'cancel', kind: 'clear', label: '取消', description: '保留当前会话'},
    {id: 'confirm', kind: 'clear', label: '确认清空', description: '删除全部消息和运行轨迹'},
  ],
}
