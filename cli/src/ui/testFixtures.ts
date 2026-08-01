import type {SkillSummary} from '../core/schemas.js'
import type {Message, RunEvent} from '../domain/chat.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {ResourceItem} from '../domain/resources.js'
import type {PreferenceContext} from './preferences.js'

const timestamp = '2026-07-31T00:00:00Z'

export const navigation: NavigationSnapshot = {
  projects: [{
    id: 'project-1', name: '示例项目', root_path: 'D:\\work', archived_at: null,
    created_at: timestamp, updated_at: timestamp, knowledge_bases: [],
  }],
  conversations: [{
    id: 'conversation-1', project_id: 'project-1', title: '修复测试',
    chat_profile_id: 'profile-1', thinking_enabled: true, thinking_effort: 'medium',
    permission_mode: 'ask', agent_mode: 'default', active_run_status: null,
    archived_at: null, created_at: timestamp, updated_at: timestamp,
  }],
  profiles: [{
    id: 'profile-1', name: 'OpenCode Go', kind: 'chat', provider: 'opencode_go',
    base_url: 'https://example.test', model: 'mimo-v2.5', dimensions: null,
    context_window: 200_000, max_output_tokens: 32_000, is_enabled: true,
    is_default: true, supports_vision: false, has_api_key: true, is_local: false,
    created_at: timestamp,
  }],
  project: undefined,
  conversation: undefined,
  profile: undefined,
}
navigation.project = navigation.projects[0]
navigation.conversation = navigation.conversations[0]
navigation.profile = navigation.profiles[0]

export function preferenceContext(next: NavigationSnapshot = navigation): PreferenceContext {
  return {
    navigation: next,
    thinkingEffort: next.conversation?.thinking_effort ?? 'medium',
    permissionMode: next.conversation?.permission_mode ?? 'ask',
    agentMode: next.conversation?.agent_mode ?? 'default',
  }
}

export const completedAssistant: Message = {
  id: 'assistant-1', role: 'assistant', content: '第一轮任务已经完成', citations: [],
  model_label: 'OpenCode Go', status: 'completed', error: null, references: [], attachments: [],
  run_id: 'run-completed-1', run_status: 'succeeded', run_kind: 'agent', created_at: timestamp,
}

export const userMessage: Message = {
  id: 'user-1', role: 'user', content: '检查登录流程', citations: [], model_label: '',
  status: 'completed', error: null, references: [], attachments: [], run_id: 'run-completed-1',
  run_status: 'succeeded', run_kind: 'agent', created_at: timestamp,
}

export const toolEvent: RunEvent = {
  id: 9, event_type: 'tool_finished', status: 'succeeded', title: '读取文本文件', detail: '',
  fields: [], citations: [], created_at: timestamp,
  tool: {
    id: 'tool-1', call_id: 'call-1', tool_name: 'read_file', display_name: '读取文本文件',
    status: 'succeeded', summary: '读取 src/app.ts', elapsed_ms: 1_212,
    parameters: [{label: '路径', value: 'src/app.ts'}], results: [], citations: [],
    artifact_available: false, artifact_media_type: null, artifact_byte_count: null,
    error: null, error_code: '',
  },
}

export const resources: ResourceItem[] = [
  {id: 'file:src/app.ts', kind: 'file', label: 'src/app.ts', detail: '项目文件', path: 'D:\\work\\src\\app.ts'},
  {id: 'kb:docs', kind: 'reference', label: '产品文档', detail: '知识库', reference: {kind: 'knowledge_base', knowledge_base_id: 'docs'}},
]

export const skill: SkillSummary = {
  name: 'review-code', description: '审查当前代码', version: '1', argument_hint: '[范围]', when_to_use: '',
  allowed_tools: [], paths: [], user_invocable: true, model_invocable: true, source: 'project',
  relative_path: '.claude/skills/review-code/SKILL.md', sha256: 'a'.repeat(64), enabled: true,
  valid: true, removable: true, errors: [], shadowed_source: null,
}
