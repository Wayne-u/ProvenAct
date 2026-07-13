import type { DocumentFolder } from '../../shared/types'

const MENTION_BOUNDARY = '(?=$|[\\s，,。！？!?；;：:])'

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function mentionPattern(path: string): RegExp {
  return new RegExp(`@${escapeRegExp(path)}${MENTION_BOUNDARY}`, 'g')
}

export function folderPath(folder: DocumentFolder, folders: DocumentFolder[]): string {
  const parts = [folder.name]
  const seen = new Set([folder.id])
  let parentId = folder.parent_id
  while (parentId && !seen.has(parentId)) {
    seen.add(parentId)
    const parent = folders.find((item) => item.id === parentId)
    if (!parent) break
    parts.unshift(parent.name)
    parentId = parent.parent_id
  }
  return parts.join('/')
}

export function mentionedFolderIds(input: string, folders: DocumentFolder[]): string[] {
  return folders
    .filter((folder) => mentionPattern(folderPath(folder, folders)).test(input))
    .map((folder) => folder.id)
}

export function stripFolderMentions(input: string, folders: DocumentFolder[]): string {
  const paths = folders.map((folder) => folderPath(folder, folders)).sort((a, b) => b.length - a.length)
  let result = input
  for (const path of paths) result = result.replace(mentionPattern(path), ' ')
  return result.replace(/@全部资料(?=$|[\s，,。！？!?；;：:])/g, ' ').replace(/\s+/g, ' ').trim()
}

export function mentionSearchTerm(input: string, folders: DocumentFolder[]): string | null {
  const match = input.match(/@([^@\n]*)$/)
  if (!match) return null
  const raw = match[1]
  const term = raw.trim()
  if (/\s$/.test(raw) && folders.some((folder) => folderPath(folder, folders) === term)) {
    return null
  }
  return term
}

export function replaceActiveMention(input: string, path: string): string {
  return input.replace(/@([^@\n]*)$/, `@${path} `)
}
