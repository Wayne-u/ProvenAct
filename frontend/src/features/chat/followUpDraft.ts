import type { AgentMode, FollowUpWriteInput, PermissionMode } from '../../shared/types'
import { draftReferences, stripStructuredMentions, type MentionToken } from './mentions'
import type { DraftAttachment } from './useDraftAttachments'
import type { ThinkingEffort } from './ComposerModelPanel'

export function followUpRequest({
  text,
  mentions,
  attachments,
  profileId,
  thinking,
  permissionMode,
  agentMode,
  selectedSkill,
}: {
  text: string
  mentions: MentionToken[]
  attachments: DraftAttachment[]
  profileId: string
  thinking: ThinkingEffort
  permissionMode: PermissionMode
  agentMode: AgentMode
  selectedSkill: string | null
}): { input: FollowUpWriteInput; uploads: File[] } {
  const draft = { text, tokens: mentions }
  const local = attachments.filter((item) => item.source === 'local')
  const stored = attachments.filter((item) => item.source === 'stored')
  return {
    input: {
      content: stripStructuredMentions(draft),
      composer_text: text,
      mentions,
      chat_profile_id: profileId,
      thinking_effort: thinking,
      permission_mode: permissionMode,
      agent_mode: agentMode,
      ...(selectedSkill ? { requested_skill: selectedSkill, skill_arguments: text } : {}),
      references: draftReferences(draft),
      attachment_ordinals: local.map((item) => item.ordinal),
      retained_attachments: stored.map((item) => ({ id: item.id, ordinal: item.ordinal })),
    },
    uploads: local.map((item) => item.file),
  }
}
