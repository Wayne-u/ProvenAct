import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ModelSettingsPage } from '../features/models/ModelSettingsPage'

describe('ModelSettingsPage', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('loads local models only after explicit refresh', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(['qwen3.5:4b']), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
    render(<ModelSettingsPage profiles={[]} refreshModelProfiles={vi.fn()} />)

    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '刷新本地模型列表' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/local-models')
  })
})
