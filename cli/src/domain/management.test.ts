import {describe, expect, it, vi} from 'vitest'

import type {ApiClient} from '../core/api.js'
import {ManagementClient} from './management.js'

describe('management API', () => {
  it('updates Skill state with optimistic concurrency metadata', async () => {
    const request = vi.fn(async () => ({}))
    const client = new ManagementClient({request} as unknown as ApiClient)

    await client.setSkill('project-1', 'docs', false, 'abc')

    expect(request).toHaveBeenCalledWith('/projects/project-1/skills/docs', expect.anything(), {
      method: 'PUT', body: JSON.stringify({enabled: false, expected_sha256: 'abc'}),
    })
  })

  it('replaces mounted knowledge bases', async () => {
    const request = vi.fn(async () => ({}))
    const client = new ManagementClient({request} as unknown as ApiClient)

    await client.setKnowledgeBases('project-1', ['kb-1'])

    expect(request).toHaveBeenCalledWith('/projects/project-1/knowledge-bases', expect.anything(), {
      method: 'PUT', body: JSON.stringify({knowledge_base_ids: ['kb-1']}),
    })
  })

  it('uses explicit archived collections for lifecycle management', async () => {
    const request = vi.fn(async () => [])
    const client = new ManagementClient({request} as unknown as ApiClient)

    await client.projects(true)
    await client.conversations('project 1', true)

    expect(request.mock.calls[0]?.[0]).toBe('/projects?archived=true')
    expect(request.mock.calls[1]?.[0]).toBe('/conversations?project_id=project%201&archived=true')
  })
})
