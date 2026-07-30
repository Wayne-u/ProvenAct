import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ModelSettingsPage } from '../features/models/ModelSettingsPage'
import type { ModelProfile } from '../shared/types'

const profile: ModelProfile = {
  id: 'profile-1', name: '远程模型', kind: 'chat', provider: 'openai', base_url: 'https://example.test/v1',
  model: 'test-model', dimensions: null, context_window: 128000, max_output_tokens: 8000,
  supports_vision: true,
  is_enabled: true, is_default: false, has_api_key: true, is_local: false, created_at: '2026-07-16T00:00:00Z',
}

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

  it('enables RAG only after an explicit click', async () => {
    const runtime = { enabled: true, auto_start: false, state: 'starting', error: '', embedding_ready: false, reranker_ready: false }
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(runtime), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
    render(<ModelSettingsPage profiles={[]} refreshModelProfiles={vi.fn()} />)

    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '启用 RAG' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/rag-runtime')
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: 'PUT', body: JSON.stringify({ enabled: true }) })
    expect(await screen.findByRole('button', { name: '关闭 RAG' })).toBeInTheDocument()
  })

  it('keeps the fixed 32K output budget out of provider settings', () => {
    render(<ModelSettingsPage profiles={[]} refreshModelProfiles={vi.fn()} />)

    const provider = screen.getByLabelText('供应商')
    expect(screen.queryByLabelText(/^最大输出 Token/)).not.toBeInTheDocument()
    fireEvent.change(provider, { target: { value: 'opencode_go' } })
    fireEvent.change(provider, { target: { value: 'ollama' } })
    expect(screen.queryByLabelText(/^最大输出 Token/)).not.toBeInTheDocument()
  })

  it('locks a model mutation and surfaces its API error', async () => {
    let resolveRequest!: (response: Response) => void
    const request = new Promise<Response>((resolve) => { resolveRequest = resolve })
    const fetchMock = vi.fn(() => request)
    vi.stubGlobal('fetch', fetchMock)
    render(<ModelSettingsPage profiles={[profile]} refreshModelProfiles={vi.fn()} />)
    const toggle = screen.getByRole('button', { name: '禁用' })

    act(() => { toggle.click(); toggle.click() })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(toggle).toBeDisabled()
    await act(async () => {
      resolveRequest(new Response(JSON.stringify({ detail: '模型正在被运行使用' }), { status: 409, headers: { 'Content-Type': 'application/json' } }))
      await request
    })

    expect(await screen.findByText('模型正在被运行使用')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '禁用' })).toBeEnabled())
  })

  it('loads sanitized network provider state from the network tab', async () => {
    const providers = [{ provider: 'tavily', display_name: 'Tavily', enabled: false, configured: true, api_key_length: 11, updated_at: null }]
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(providers), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ api_key: 'tvly-secret' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
    vi.stubGlobal('fetch', fetchMock)
    render(<ModelSettingsPage profiles={[]} refreshModelProfiles={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: '联网' }))

    expect(await screen.findByText('API Key 已安全保存')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith('/api/network/providers', expect.anything())
    expect(screen.queryByLabelText('Tavily API Key')).not.toBeInTheDocument()
    expect(screen.getByText('API Key').parentElement).toHaveClass('network-key-field')
    expect(screen.getByText('•••••••••••')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显示 API Key' }))
    await screen.findByText('tvly-secret')
    fireEvent.click(screen.getByRole('button', { name: '隐藏 API Key' }))
    expect(screen.getByText('•••••••••••')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '替换 Key' }))
    const keyInput = screen.getByLabelText('Tavily API Key')
    fireEvent.change(keyInput, { target: { value: 'replacement-key' } })
    expect(keyInput).toHaveValue('replacement-key')
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    expect(screen.queryByLabelText('Tavily API Key')).not.toBeInTheDocument()
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({
      ok: true, provider: 'tavily', latency_ms: 42, result_count: 1,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    fireEvent.click(screen.getByRole('button', { name: '测试连接' }))
    expect(await screen.findByText('连接正常 · 42 ms · 1 条结果')).toBeInTheDocument()
  })
})
