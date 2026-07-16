import { beforeEach, describe, expect, it } from 'vitest'
import type { Document, DocumentFolder } from '../shared/types'
import {
  browserCanOpen,
  folderChildren,
  isFolderDescendant,
  loadExpandedFolders,
  orderedZoteroCollections,
  saveExpandedFolders,
} from '../features/documents/documentLibraryModel'

function folder(id: string, parentId: string | null, name = id): DocumentFolder {
  return {
    id,
    knowledge_base_id: 'kb',
    parent_id: parentId,
    name,
    source_kind: 'manual',
    external_key: null,
    is_system: false,
    direct_document_count: 0,
    total_document_count: 0,
  }
}

describe('document library model', () => {
  beforeEach(() => localStorage.clear())

  it('persists expanded folders per knowledge base', () => {
    expect(loadExpandedFolders('one')).toBeNull()
    saveExpandedFolders('one', new Set(['a', 'b']))
    expect([...loadExpandedFolders('one')!]).toEqual(['a', 'b'])
    expect(loadExpandedFolders('two')).toBeNull()
  })

  it('orders folder trees and detects descendants', () => {
    const folders = [folder('b', null, 'Beta'), folder('a', null, 'Alpha'), folder('child', 'a')]
    expect(folderChildren(folders, null).map((item) => item.id)).toEqual(['a', 'b'])
    expect(isFolderDescendant(folders[2], 'a', folders)).toBe(true)
    expect(isFolderDescendant(folders[1], 'a', folders)).toBe(false)
  })

  it('orders nested Zotero collections depth-first', () => {
    const ordered = orderedZoteroCollections([
      { key: 'child', name: 'Child', parent_key: 'root', item_count: 1 },
      { key: 'root', name: 'Root', parent_key: null, item_count: 2 },
    ])
    expect(ordered.map(({ collection, depth }) => [collection.key, depth])).toEqual([
      ['root', 0],
      ['child', 1],
    ])
  })

  it('recognizes browser-readable sources', () => {
    expect(browserCanOpen({ source_type: 'web', mime_type: null } as Document)).toBe(true)
    expect(browserCanOpen({ source_type: 'file', mime_type: 'text/markdown' } as Document)).toBe(true)
    expect(browserCanOpen({ source_type: 'file', mime_type: 'application/octet-stream' } as Document)).toBe(false)
  })
})
