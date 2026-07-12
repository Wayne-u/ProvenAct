import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../app/App'

describe('App', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn((input: string | URL | Request) => {
      const url = String(input)
      const data = url.includes('/health')
        ? { status: 'ok', database: true, ollama: false, chat_model: 'qwen3.5:4b', embedding_model: 'qwen3-embedding:0.6b-rag' }
        : []
      return Promise.resolve(new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    }))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('renders the local knowledge dashboard', async () => {
    render(<MemoryRouter><App /></MemoryRouter>)
    expect(await screen.findByText('你的本地知识工作台')).toBeInTheDocument()
    expect(screen.getByText('创建第一个知识库')).toBeInTheDocument()
  })
})
