import { describe, expect, it } from 'vitest'
import { followUpRequest } from '../features/chat/followUpDraft'
import type { DraftAttachment } from '../features/chat/useDraftAttachments'
import type { MentionToken } from '../features/chat/mentions'

describe('followUpRequest', () => {
  it('preserves composer mentions and reuses stored attachments without uploading them', () => {
    const text = '检查 @src 并继续'
    const mentions: MentionToken[] = [{
      start: 3,
      end: 7,
      label: 'src',
      reference: { kind: 'workspace_path', path: 'src' },
    }]
    const localFile = new File(['new'], 'new.txt', { type: 'text/plain' })
    const attachments: DraftAttachment[] = [
      {
        source: 'stored', id: 'stored-1', ordinal: 2, displayName: 'old.txt',
        sizeBytes: 3, mimeType: 'text/plain', isImage: false, previewUrl: null,
      },
      {
        source: 'local', id: 'local-1', ordinal: 3, file: localFile,
        isImage: false, previewUrl: null,
      },
    ]

    const request = followUpRequest({
      text,
      mentions,
      attachments,
      profileId: 'profile-2',
      thinking: 'high',
      permissionMode: 'full_access',
      agentMode: 'plan',
      selectedSkill: 'review',
    })

    expect(request.input).toMatchObject({
      content: '检查 并继续',
      composer_text: text,
      mentions,
      chat_profile_id: 'profile-2',
      thinking_effort: 'high',
      permission_mode: 'full_access',
      agent_mode: 'plan',
      requested_skill: 'review',
      skill_arguments: text,
      attachment_ordinals: [3],
      retained_attachments: [{ id: 'stored-1', ordinal: 2 }],
    })
    expect(request.input.references).toEqual([mentions[0].reference])
    expect(request.uploads).toEqual([localFile])
  })
})
