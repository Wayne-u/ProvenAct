import type { Document, DocumentFolder, ZoteroCollection } from '../../shared/types'

export interface TrashedFolder {
  id: string
  name: string
  parent_id: string | null
  deleted_at: string
  purge_after: string
}

export const DOCUMENT_BATCH_SIZE = 100

const expandedFoldersKey = (kbId: string) => `kb:${kbId}:expandedFolders`

export function loadExpandedFolders(kbId: string): Set<string> | null {
  const saved = localStorage.getItem(expandedFoldersKey(kbId))
  if (saved === null) return null
  try {
    return new Set(JSON.parse(saved))
  } catch {
    return new Set()
  }
}

export function saveExpandedFolders(kbId: string, expanded: Set<string>): void {
  localStorage.setItem(expandedFoldersKey(kbId), JSON.stringify([...expanded]))
}

export function folderChildren(folders: DocumentFolder[], parentId: string | null): DocumentFolder[] {
  return folders.filter((item) => item.parent_id === parentId).sort((a, b) => a.name.localeCompare(b.name))
}

export function folderHasChildren(folders: DocumentFolder[], folderId: string): boolean {
  return folders.some((item) => item.parent_id === folderId)
}

export function isFolderDescendant(folder: DocumentFolder, ancestorId: string, folders: DocumentFolder[]): boolean {
  let parent = folder.parent_id
  while (parent) {
    if (parent === ancestorId) return true
    parent = folders.find((item) => item.id === parent)?.parent_id || null
  }
  return false
}

export function orderedZoteroCollections(
  collections: ZoteroCollection[],
): Array<{ collection: ZoteroCollection; depth: number }> {
  const result: Array<{ collection: ZoteroCollection; depth: number }> = []
  const visit = (parent: string | null, depth: number) => {
    collections
      .filter((item) => item.parent_key === parent)
      .sort((a, b) => a.name.localeCompare(b.name))
      .forEach((collection) => {
        result.push({ collection, depth })
        visit(collection.key, depth + 1)
      })
  }
  visit(null, 0)
  return result
}

export const IMPORT_CHANGE_LABELS: Record<string, string> = {
  new: '新增',
  updated: '更新',
  renamed: '改名',
  deleted: '删除',
  unchanged: '未变化',
  unsupported: '不支持',
}

export function formatFileSize(bytes: number): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function browserCanOpen(document: Document): boolean {
  const mime = document.mime_type || ''
  return document.source_type === 'web'
    || mime === 'application/pdf'
    || mime === 'application/json'
    || mime === 'application/xml'
    || mime.startsWith('text/')
    || mime.startsWith('image/')
    || mime.startsWith('audio/')
    || mime.startsWith('video/')
}
