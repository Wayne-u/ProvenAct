import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useDocumentImports } from '../features/documents/useDocumentImports'
import { api } from '../shared/api'
import type { DirectoryImportPreview, Job, ZoteroSyncResult } from '../shared/types'

vi.mock('../shared/api', async () => {
  const actual = await vi.importActual<typeof import('../shared/api')>('../shared/api')
  return { ...actual, api: vi.fn() }
})

function job(status: string): Job {
  return {
    id: 'job-1',
    knowledge_base_id: 'kb',
    document_id: 'doc-1',
    job_type: 'ingest',
    status,
    progress: status === 'succeeded' ? 100 : 10,
    error: null,
    created_at: '2026-07-16T00:00:00Z',
  }
}

const preview: DirectoryImportPreview = {
  id: 'preview-1',
  source_id: null,
  root_name: 'docs',
  summary: { new: 1 },
  entries: [],
  expires_at: '2026-07-16T01:00:00Z',
}

function options(jobs: Job[], reportError = vi.fn(), refresh = vi.fn().mockResolvedValue(undefined)) {
  return {
    jobs,
    knowledgeBaseId: 'kb',
    refresh,
    reportError,
    reportNotice: vi.fn(),
    retrievalDisabled: false,
    retrievalDisabledReason: '',
    selectedFolderId: null,
  }
}

describe('useDocumentImports', () => {
  beforeEach(() => { vi.mocked(api).mockReset() })

  it('keeps uploaded jobs cancelable until every tracked job is terminal', async () => {
    const props = options([])
    vi.mocked(api).mockResolvedValueOnce([job('queued')])
    const { rerender, result } = renderHook(
      ({ jobs }) => useDocumentImports({ ...props, jobs }),
      { initialProps: { jobs: [] as Job[] } },
    )

    await act(async () => result.current.upload([new File(['body'], 'guide.md')]))
    expect(result.current.uploadSubmitting).toBe(false)
    expect(result.current.uploadCancelable).toBe(true)

    rerender({ jobs: [job('queued')] })
    expect(result.current.uploadCancelable).toBe(true)
    rerender({ jobs: [job('succeeded')] })
    await waitFor(() => expect(result.current.uploadCancelable).toBe(false))
  })

  it('reports upload cancellation failures and keeps the active job retryable', async () => {
    const reportError = vi.fn()
    const props = options([], reportError)
    vi.mocked(api).mockImplementation((path) => {
      const requestPath = String(path)
      if (requestPath.includes('/documents')) return Promise.resolve([job('queued')])
      if (requestPath.includes('/jobs/job-1/cancel')) return Promise.reject(new Error('取消任务失败'))
      throw new Error(`Unexpected API call: ${path}`)
    })
    const { rerender, result } = renderHook(
      ({ jobs }) => useDocumentImports({ ...props, jobs }),
      { initialProps: { jobs: [] as Job[] } },
    )
    await act(async () => result.current.upload([new File(['body'], 'guide.md')]))
    rerender({ jobs: [job('running')] })

    await act(async () => result.current.cancelUpload())

    expect(reportError).toHaveBeenLastCalledWith('取消任务失败')
    expect(result.current.uploadCancelable).toBe(true)
    expect(result.current.uploadCancelPending).toBe(false)
  })

  it('keeps a directory preview open when server-side cancellation fails', async () => {
    const reportError = vi.fn()
    const props = options([], reportError)
    vi.mocked(api).mockImplementation((path) => {
      const requestPath = String(path)
      if (requestPath.endsWith('/directory-imports/preview')) return Promise.resolve(preview)
      if (requestPath === '/directory-imports/preview-1') return Promise.reject(new Error('取消预览失败'))
      throw new Error(`Unexpected API call: ${path}`)
    })
    const { result } = renderHook(() => useDocumentImports(props))
    const files = [new File(['body'], 'guide.md')] as unknown as FileList
    await act(async () => result.current.previewDirectory(files))

    await act(async () => result.current.cancelDirectoryImport())

    expect(result.current.importPreview?.id).toBe('preview-1')
    expect(reportError).toHaveBeenLastCalledWith('取消预览失败')
  })

  it('does not stop an in-flight Zotero sync when server cancellation fails', async () => {
    const reportError = vi.fn()
    const props = options([], reportError)
    let finishSync!: (value: ZoteroSyncResult) => void
    const syncResponse = new Promise<ZoteroSyncResult>((resolve) => { finishSync = resolve })
    vi.mocked(api).mockImplementation((path) => {
      const requestPath = String(path)
      if (requestPath.endsWith('/sources/zotero/cancel')) return Promise.reject(new Error('取消 Zotero 失败'))
      if (requestPath.endsWith('/sources/zotero')) return syncResponse
      throw new Error(`Unexpected API call: ${path}`)
    })
    const { result } = renderHook(() => useDocumentImports(props))
    let pendingSync!: Promise<void>
    act(() => { pendingSync = result.current.syncZotero() })
    await waitFor(() => expect(result.current.syncingZotero).toBe(true))

    await act(async () => result.current.cancelZotero())
    expect(reportError).toHaveBeenLastCalledWith('取消 Zotero 失败')
    expect(result.current.syncingZotero).toBe(true)

    await act(async () => {
      finishSync({ total: 0, imported: 0, updated: 0, unchanged: 0, reclassified: 0, skipped: 0, job_ids: [] })
      await pendingSync
    })
    expect(result.current.syncingZotero).toBe(false)
  })
})
