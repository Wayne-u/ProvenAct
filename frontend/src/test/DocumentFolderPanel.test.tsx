import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DocumentFolderPanel } from '../features/documents/DocumentFolderPanel'
import type { DocumentFolder } from '../shared/types'

function folder(id: string, parentId: string | null): DocumentFolder {
  return {
    id,
    knowledge_base_id: 'kb',
    parent_id: parentId,
    name: id,
    source_kind: 'manual',
    external_key: null,
    is_system: false,
    direct_document_count: 0,
    total_document_count: 0,
  }
}

describe('DocumentFolderPanel', () => {
  beforeEach(() => localStorage.clear())

  it('expands every folder on first load before persisting the selection', async () => {
    render(
      <DocumentFolderPanel
        folders={[folder('root', null), folder('child', 'root')]}
        knowledgeBaseId="kb"
        selectedFolderId={null}
        trashView={false}
        onAction={vi.fn()}
        onClose={vi.fn()}
        onFocusFolder={vi.fn()}
        onNewFolder={vi.fn()}
        onSelectAll={vi.fn()}
        onSelectFolder={vi.fn()}
        onSelectTrash={vi.fn()}
      />,
    )

    expect(await screen.findByText('child')).toBeInTheDocument()
    await waitFor(() => expect(JSON.parse(localStorage.getItem('kb:kb:expandedFolders')!)).toEqual(['root', 'child']))
  })
})
