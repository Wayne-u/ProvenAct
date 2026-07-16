import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ShellPolicyDialog } from '../features/projects/ShellPolicyDialog'

const defaultPolicy = {
  path: '.my-rag/permissions.json', source: 'default', status: 'valid', raw: '{\n  "version": 1\n}',
  file_sha256: '', policy_hash: 'default-hash', policy: { version: 1 }, errors: [],
}

describe('ShellPolicyDialog', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('loads and saves the raw project policy with optimistic concurrency', async () => {
    const saved = { ...defaultPolicy, source: 'file', file_sha256: 'a'.repeat(64) }
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(defaultPolicy), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify(saved), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)
    render(<ShellPolicyDialog projectId="project-1" onClose={vi.fn()} />)

    const editor = await screen.findByRole('textbox', { name: '策略 JSON' })
    fireEvent.change(editor, { target: { value: '{"version":1,"permission":{}}' } })
    fireEvent.click(screen.getByRole('button', { name: '保存策略' }))

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(String(fetchMock.mock.calls[1][0])).toBe('/api/projects/project-1/shell-policy')
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      policy: { version: 1, permission: {} }, expected_sha256: '',
    })
    expect(await screen.findByText('.my-rag/permissions.json')).toBeInTheDocument()
  })

  it('rejects malformed JSON before sending a request', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(defaultPolicy), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)
    render(<ShellPolicyDialog projectId="project-1" onClose={vi.fn()} />)

    fireEvent.change(await screen.findByRole('textbox', { name: '策略 JSON' }), { target: { value: '{' } })
    fireEvent.click(screen.getByRole('button', { name: '保存策略' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('请输入有效的 JSON')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
