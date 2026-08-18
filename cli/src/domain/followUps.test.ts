import {describe, expect, it, vi} from 'vitest'

import type {ApiClient} from '../core/api.js'
import {FollowUpClient} from './followUps.js'

describe('follow-up client', () => {
  it('sends the visible CLI configuration and structured scope when queueing', async () => {
    const request = vi.fn(async () => ({}))
    const client = new FollowUpClient({request} as unknown as ApiClient)

    await client.enqueue('conversation-1', {
      content: '继续检查', composerText: '继续检查', profileId: 'profile-1',
      thinkingEffort: 'high', permissionMode: 'full_access', agentMode: 'plan', requestedSkill: 'review-code',
      files: [], retainedAttachments: [],
      references: [{kind: 'workspace_path', path: 'src'}],
    })

    const body = request.mock.calls[0]?.[2]?.body as FormData
    expect(request.mock.calls[0]?.[0]).toBe('/conversations/conversation-1/follow-ups')
    expect(JSON.parse(body.get('payload') as string)).toMatchObject({
      content: '继续检查', composer_text: '继续检查', chat_profile_id: 'profile-1',
      thinking_effort: 'high', permission_mode: 'full_access', agent_mode: 'plan',
      requested_skill: 'review-code', skill_arguments: '继续检查',
      references: [{kind: 'workspace_path', path: 'src'}], attachment_ordinals: [], retained_attachments: [],
    })
  })

  it('preserves stored attachments while editing and uses every lifecycle endpoint', async () => {
    const request = vi.fn(async () => ({}))
    const client = new FollowUpClient({request} as unknown as ApiClient)
    const input = {
      content: '修改后', composerText: '修改后', profileId: 'profile-1', thinkingEffort: 'medium' as const,
      permissionMode: 'ask' as const, agentMode: 'default' as const, references: [], files: [],
      retainedAttachments: [{
        id: 'attachment-1', ordinal: 2, display_name: 'old.txt', mime_type: 'text/plain',
        size_bytes: 3, is_image: false,
      }],
    }

    await client.list('conversation-1')
    await client.beginEdit('conversation-1', 'followup-1')
    await client.update('conversation-1', 'followup-1', input)
    await client.cancelEdit('conversation-1', 'followup-1')
    await client.remove('conversation-1', 'followup-1')
    await client.steer('run-1', 'followup-1', 'generation-1')

    const updateBody = request.mock.calls[2]?.[2]?.body as FormData
    expect(JSON.parse(updateBody.get('payload') as string).retained_attachments).toEqual([{id: 'attachment-1', ordinal: 2}])
    expect(request.mock.calls.map((call) => [call[0], call[2]?.method])).toEqual([
      ['/conversations/conversation-1/follow-ups', undefined],
      ['/conversations/conversation-1/follow-ups/followup-1/edit', 'POST'],
      ['/conversations/conversation-1/follow-ups/followup-1', 'PUT'],
      ['/conversations/conversation-1/follow-ups/followup-1/cancel-edit', 'POST'],
      ['/conversations/conversation-1/follow-ups/followup-1', 'DELETE'],
      ['/runs/run-1/steer', 'POST'],
    ])
    expect(request.mock.calls[5]?.[2]?.body).toBe(JSON.stringify({followup_id: 'followup-1', generation_id: 'generation-1'}))
  })
})
