import {describe, expect, it, vi} from 'vitest'

import type {ApiClient} from '../core/api.js'
import {conversationSchema} from '../core/schemas.js'
import {NavigationClient} from './navigation.js'

describe('navigation mutations', () => {
  it('accepts disabled conversations persisted with thinking effort off', () => {
    expect(conversationSchema.parse({
      id: 'conversation-1', project_id: 'project-1', title: '新对话', chat_profile_id: 'profile-1',
      thinking_enabled: false, thinking_effort: 'off', permission_mode: 'full_access', agent_mode: 'default',
      active_run_status: null, archived_at: null,
      created_at: '2026-08-11T06:31:23Z', updated_at: '2026-08-11T06:36:34Z',
    }).thinking_effort).toBe('off')
  })

  it('creates a project for the current working directory', async () => {
    const request = vi.fn(async () => ({}))
    const client = new NavigationClient({request} as unknown as ApiClient)

    await client.createProject('D:\\work\\empty', 'empty')

    expect(request).toHaveBeenCalledWith('/projects', expect.anything(), {
      method: 'POST', body: JSON.stringify({root_path: 'D:\\work\\empty', name: 'empty'}),
    })
  })

  it('patches conversation-level model and runtime settings', async () => {
    const request = vi.fn(async () => ({}))
    const client = new NavigationClient({request} as unknown as ApiClient)

    await client.updateConversation('conversation-1', {
      chat_profile_id: 'profile-2', thinking_enabled: true, thinking_effort: 'high',
      permission_mode: 'full_access', agent_mode: 'plan',
    })

    expect(request).toHaveBeenCalledWith('/conversations/conversation-1', expect.anything(), {
      method: 'PATCH',
      body: JSON.stringify({
        chat_profile_id: 'profile-2', thinking_enabled: true, thinking_effort: 'high',
        permission_mode: 'full_access', agent_mode: 'plan',
      }),
    })
  })
})
