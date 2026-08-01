import {describe, expect, it, vi} from 'vitest'

import type {ApiClient} from '../core/api.js'
import {NavigationClient} from './navigation.js'

describe('navigation mutations', () => {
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
