import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DocumentsPanel } from '../features/documents/DocumentsPanel'
import { useDocumentImports } from '../features/documents/useDocumentImports'
import { useDocumentLibraryData } from '../features/documents/useDocumentLibraryData'
import { api } from '../shared/api'
import type { Document, KnowledgeBase } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))
vi.mock('../features/documents/useDocumentImports', () => ({ useDocumentImports: vi.fn() }))
vi.mock('../features/documents/useDocumentLibraryData', () => ({ useDocumentLibraryData: vi.fn() }))

const knowledgeBase: KnowledgeBase = {
  id: 'kb-1', name: '资料库', description: '', embedding_profile_id: 'embedding-1',
  evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null,
  rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}

const documents: Document[] = ['doc-1', 'doc-2'].map((id) => ({
  id, knowledge_base_id: knowledgeBase.id, name: `${id}.pdf`, source_type: 'file', source_uri: null,
  mime_type: 'application/pdf', status: 'succeeded', error: null, chunk_count: 1,
  primary_folder_id: null, tag_ids: [], source_relative_path: null, version_count: 1,
  deleted_at: null, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}))

function imports(overrides: Partial<ReturnType<typeof useDocumentImports>> = {}): ReturnType<typeof useDocumentImports> {
  return {
    applyDirectoryImport: vi.fn(), applyingDirectoryImport: false, cancelingDirectoryImport: false,
    cancelingZotero: false, cancelDirectoryImport: vi.fn(), cancelUpload: vi.fn(), cancelZotero: vi.fn(),
    importPreview: null, importingWeb: false, importUrl: vi.fn(), openZotero: vi.fn(), pendingUpload: null,
    previewDirectory: vi.fn(), selectedCollections: [], setPendingUpload: vi.fn(), setSelectedCollections: vi.fn(),
    setUrl: vi.fn(), setZoteroCollections: vi.fn(), syncingZotero: false, syncZotero: vi.fn(), upload: vi.fn(),
    uploadCancelable: false, uploadCancelPending: false, uploadSubmitting: false, url: '', zoteroCollections: null,
    ...overrides,
  }
}

describe('DocumentsPanel request safety', () => {
  beforeEach(() => {
    vi.mocked(api).mockReset()
    vi.mocked(useDocumentLibraryData).mockReturnValue({
      documentTotal: 3, documents, folders: [], jobs: [], loadMore: vi.fn(), loadingMore: false,
      refresh: vi.fn().mockResolvedValue(undefined), tags: [], trashedFolders: [],
    })
    vi.mocked(useDocumentImports).mockReturnValue(imports())
  })

  it('discards a select-all response after the active filter changes', async () => {
    let resolveIds!: (ids: string[]) => void
    const idsRequest = new Promise<string[]>((resolve) => { resolveIds = resolve })
    vi.mocked(api).mockReturnValue(idsRequest as never)
    render(<DocumentsPanel kb={knowledgeBase} />)
    fireEvent.click(screen.getByRole('checkbox', { name: '全选资料' }))
    fireEvent.click(screen.getByRole('button', { name: '选择符合条件的全部 3 项' }))
    fireEvent.change(screen.getByPlaceholderText('搜索资料名称'), { target: { value: '新筛选' } })

    await act(async () => { resolveIds(['doc-1', 'doc-2', 'old-hidden']); await idsRequest })

    await waitFor(() => expect(screen.queryByText(/项已选择/)).not.toBeInTheDocument())
  })

  it('keeps the Zotero cancellation control mounted during a sync', () => {
    const setZoteroCollections = vi.fn()
    const cancelZotero = vi.fn()
    vi.mocked(useDocumentImports).mockReturnValue(imports({
      syncingZotero: true,
      selectedCollections: ['collection-1'],
      setZoteroCollections,
      cancelZotero,
      zoteroCollections: [{ key: 'collection-1', name: '论文', parent_key: null, item_count: 2 }],
    }))
    const { container } = render(<DocumentsPanel kb={knowledgeBase} />)

    fireEvent.mouseDown(container.ownerDocument.querySelector('.modal-backdrop')!)
    expect(screen.getByRole('dialog', { name: '选择 Zotero Collection' })).toBeInTheDocument()
    expect(setZoteroCollections).not.toHaveBeenCalled()
    expect(screen.getByRole('checkbox', { name: /论文/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '取消同步' }))
    expect(cancelZotero).toHaveBeenCalledTimes(1)
  })
})
