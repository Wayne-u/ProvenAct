import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useDocumentLibraryData } from '../features/documents/useDocumentLibraryData'
import { api } from '../shared/api'
import type { Document, DocumentList } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))

class FakeEventSource {
  static instances: FakeEventSource[] = []
  readonly close = vi.fn()

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this)
  }

  addEventListener() {}
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, reject, resolve }
}

function document(id: string): Document {
  return {
    id,
    knowledge_base_id: 'kb',
    name: `${id}.md`,
    source_type: 'file',
    source_uri: null,
    mime_type: 'text/markdown',
    status: 'succeeded',
    error: null,
    chunk_count: 1,
    primary_folder_id: null,
    tag_ids: [],
    source_relative_path: `${id}.md`,
    version_count: 1,
    deleted_at: null,
    created_at: '2026-07-16T00:00:00Z',
    updated_at: '2026-07-16T00:00:00Z',
  }
}

function list(ids: string[], total = ids.length): DocumentList {
  return { items: ids.map(document), total, offset: 0, limit: 100 }
}

function metadataResponse(path: string): unknown {
  if (path.includes('/folders') || path.includes('/tags') || path.startsWith('/jobs?')) return []
  throw new Error(`Unexpected API call: ${path}`)
}

describe('useDocumentLibraryData', () => {
  beforeEach(() => {
    vi.mocked(api).mockReset()
    FakeEventSource.instances = []
    vi.stubGlobal('EventSource', FakeEventSource)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('reports current refresh failures but ignores a stale request and keeps one SSE connection', async () => {
    const oldRequest = deferred<DocumentList>()
    const newRequest = deferred<DocumentList>()
    const reportError = vi.fn()
    vi.mocked(api).mockImplementation((path) => {
      if (path.includes('/documents?') && path.includes('search=old')) return oldRequest.promise
      if (path.includes('/documents?') && path.includes('search=new')) return newRequest.promise
      return Promise.resolve(metadataResponse(path))
    })
    const { rerender, result } = renderHook(
      ({ search }) => useDocumentLibraryData({
        activeTagId: null,
        knowledgeBaseId: 'kb',
        reportError,
        search,
        selectedFolderId: null,
        trashView: false,
      }),
      { initialProps: { search: 'old' } },
    )
    await waitFor(() => expect(vi.mocked(api).mock.calls.some(([path]) => String(path).includes('search=old'))).toBe(true))

    rerender({ search: 'new' })
    await waitFor(() => expect(vi.mocked(api).mock.calls.some(([path]) => String(path).includes('search=new'))).toBe(true))
    await act(async () => newRequest.resolve(list(['new'])))
    await waitFor(() => expect(result.current.documents.map(({ id }) => id)).toEqual(['new']))
    await act(async () => oldRequest.reject(new Error('stale failure')))

    expect(reportError).not.toHaveBeenCalled()
    expect(FakeEventSource.instances).toHaveLength(1)
  })

  it('reports a fire-and-forget initial refresh failure', async () => {
    const reportError = vi.fn()
    vi.mocked(api).mockImplementation((path) => {
      if (path.includes('/documents?')) return Promise.reject(new Error('资料加载失败'))
      return Promise.resolve(metadataResponse(path))
    })

    renderHook(() => useDocumentLibraryData({
      activeTagId: null,
      knowledgeBaseId: 'kb',
      reportError,
      search: '',
      selectedFolderId: null,
      trashView: false,
    }))

    await waitFor(() => expect(reportError).toHaveBeenCalledWith('资料加载失败'))
  })

  it('does not append a load-more response after the filter changes', async () => {
    const oldNextPage = deferred<DocumentList>()
    const reportError = vi.fn()
    vi.mocked(api).mockImplementation((path) => {
      if (!path.includes('/documents?')) return Promise.resolve(metadataResponse(path))
      if (path.includes('search=new')) return Promise.resolve(list(['new']))
      if (path.includes('offset=1')) return oldNextPage.promise
      return Promise.resolve(list(['old'], 2))
    })
    const { rerender, result } = renderHook(
      ({ search }) => useDocumentLibraryData({
        activeTagId: null,
        knowledgeBaseId: 'kb',
        reportError,
        search,
        selectedFolderId: null,
        trashView: false,
      }),
      { initialProps: { search: 'old' } },
    )
    await waitFor(() => expect(result.current.documents.map(({ id }) => id)).toEqual(['old']))
    act(() => { void result.current.loadMore() })
    await waitFor(() => expect(vi.mocked(api).mock.calls.some(([path]) => String(path).includes('offset=1'))).toBe(true))

    rerender({ search: 'new' })
    await waitFor(() => expect(result.current.documents.map(({ id }) => id)).toEqual(['new']))
    await act(async () => oldNextPage.resolve(list(['old-2'], 2)))

    expect(result.current.documents.map(({ id }) => id)).toEqual(['new'])
    expect(reportError).not.toHaveBeenCalled()
  })
})
