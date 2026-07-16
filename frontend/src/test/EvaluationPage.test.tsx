import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../shared/api'
import { EvaluationPage } from '../features/knowledge/EvaluationPage'

vi.mock('../shared/api', () => ({ api: vi.fn() }))
vi.mock('../app/AppContext', () => ({
  useApp: () => ({
    modelProfiles: [{
      id: 'profile-1', name: '远程模型', kind: 'chat', provider: 'openai', base_url: 'https://example.test',
      model: 'test-model', dimensions: null, context_window: 128000, max_output_tokens: 8000,
      is_enabled: true, is_default: true, has_api_key: true, is_local: false, created_at: '2026-07-16T00:00:00Z',
    }],
  }),
}))
vi.mock('../features/knowledge/currentKnowledgeBase', () => ({
  useCurrentKnowledgeBase: () => ({
    id: 'kb-1', name: '项目资料', description: '', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5,
    retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready',
    created_at: '2026-07-16T00:00:00Z', updated_at: '2026-07-16T00:00:00Z',
  }),
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((complete) => { resolve = complete })
  return { promise, resolve }
}

const datasets = [
  { id: 'dataset-a', knowledge_base_id: 'kb-1', name: '数据集 A', created_at: '2026-07-16T00:00:00Z' },
  { id: 'dataset-b', knowledge_base_id: 'kb-1', name: '数据集 B', created_at: '2026-07-16T00:00:00Z' },
]
const caseFor = (id: string, question: string) => ({
  id, question, reference_answer: '', answerable: true, expected_document_ids: [], expected_evidence_texts: [],
  retrieval_folder_ids: [], tags: [], notes: '', status: 'approved' as const,
})
const runFor = (id: string, datasetId: string) => ({
  id, dataset_id: datasetId, status: 'succeeded', config_json: '{}', metrics_json: '{}', error: null,
  created_at: '2026-07-16T00:00:00Z',
})

describe('EvaluationPage', () => {
  beforeEach(() => { vi.mocked(api).mockReset() })

  it('ignores an older dataset response after the user changes selection', async () => {
    const oldRuns = deferred<ReturnType<typeof runFor>[]>()
    const oldCases = deferred<ReturnType<typeof caseFor>[]>()
    vi.mocked(api).mockImplementation((path) => {
      if (path.endsWith('/folders')) return Promise.resolve([])
      if (path.includes('/evaluations/datasets?')) return Promise.resolve(datasets)
      if (path.includes('dataset-a/cases')) return oldCases.promise
      if (path.includes('dataset_id=dataset-a')) return oldRuns.promise
      if (path.includes('dataset-b/cases')) return Promise.resolve([caseFor('case-b', '问题 B')])
      if (path.includes('dataset_id=dataset-b')) return Promise.resolve([runFor('run-b', 'dataset-b')])
      throw new Error(`unexpected API call: ${path}`)
    })

    render(<EvaluationPage />)
    const selector = await screen.findByRole('combobox', { name: '当前评测集' })
    await screen.findByRole('option', { name: '数据集 B' })
    fireEvent.change(selector, { target: { value: 'dataset-b' } })

    expect(await screen.findByText('问题 B')).toBeInTheDocument()
    expect(screen.getByText('run-b')).toBeInTheDocument()
    await act(async () => {
      oldRuns.resolve([runFor('run-a', 'dataset-a')])
      oldCases.resolve([caseFor('case-a', '问题 A')])
      await Promise.resolve()
    })

    expect(selector).toHaveValue('dataset-b')
    expect(screen.queryByText('问题 A')).not.toBeInTheDocument()
    expect(screen.queryByText('run-a')).not.toBeInTheDocument()
  })

  it('locks an evaluation start before React commits the disabled state', async () => {
    const runStarted = deferred<unknown>()
    vi.mocked(api).mockImplementation((path, init) => {
      if (path.endsWith('/folders')) return Promise.resolve([])
      if (path.includes('/evaluations/datasets?')) return Promise.resolve([datasets[1]])
      if (path.includes('dataset-b/cases')) return Promise.resolve([caseFor('case-b', '问题 B')])
      if (path.includes('dataset_id=dataset-b')) return Promise.resolve([])
      if (path === '/evaluations/datasets/dataset-b/runs' && init?.method === 'POST') return runStarted.promise
      throw new Error(`unexpected API call: ${path}`)
    })

    render(<EvaluationPage />)
    const button = await screen.findByRole('button', { name: '运行评测' })
    await waitFor(() => expect(button).toBeEnabled())
    act(() => {
      button.click()
      button.click()
    })

    expect(vi.mocked(api).mock.calls.filter(([path, init]) => path === '/evaluations/datasets/dataset-b/runs' && init?.method === 'POST')).toHaveLength(1)
    expect(screen.getByRole('button', { name: '正在启动…' })).toBeDisabled()
    await act(async () => { runStarted.resolve({}); await Promise.resolve() })
    await waitFor(() => expect(screen.getByRole('button', { name: '运行评测' })).toBeEnabled())
  })

  it('resets the import input after a failed upload so the same file can be retried', async () => {
    vi.mocked(api).mockImplementation((path, init) => {
      if (path.endsWith('/folders')) return Promise.resolve([])
      if (path.includes('/evaluations/datasets?')) return Promise.resolve([datasets[1]])
      if (path.includes('dataset-b/cases') && init?.method === 'POST') return Promise.reject(new Error('导入格式错误'))
      if (path.includes('dataset-b/cases')) return Promise.resolve([caseFor('case-b', '问题 B')])
      if (path.includes('dataset_id=dataset-b')) return Promise.resolve([])
      throw new Error(`unexpected API call: ${path}`)
    })
    const { container } = render(<EvaluationPage />)
    await screen.findByText('问题 B')
    const input = container.querySelector<HTMLInputElement>('.eval-transfer input[type="file"]')!
    Object.defineProperty(input, 'value', { configurable: true, writable: true, value: 'cases.json' })

    fireEvent.change(input, { target: { files: [new File(['{}'], 'cases.json', { type: 'application/json' })] } })

    expect(await screen.findByText('导入格式错误')).toBeInTheDocument()
    expect(input.value).toBe('')
  })
})
