import type { DocumentFolder, RunReference } from '../../shared/types'

export interface MentionOption {
  key: string
  label: string
  group: '项目文件夹' | '知识库' | '知识库文件夹'
  detail?: string
  reference: RunReference
}

export interface MentionToken {
  start: number
  end: number
  label: string
  reference: RunReference
}

export interface MentionDraft {
  text: string
  tokens: MentionToken[]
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

export function activeMention(input: string): { start: number; end: number; term: string } | null {
  const match = input.match(/@([^@\n]*)$/)
  if (!match || match.index === undefined) return null
  return { start: match.index, end: input.length, term: match[1].trimStart() }
}

export function insertMention(input: string, option: MentionOption): MentionDraft {
  const active = activeMention(input)
  if (!active) return { text: input, tokens: [] }
  const visible = `@${option.label}`
  return {
    text: `${input.slice(0, active.start)}${visible} ${input.slice(active.end)}`,
    tokens: [{
      start: active.start,
      end: active.start + visible.length,
      label: option.label,
      reference: option.reference,
    }],
  }
}

export function reconcileMentionTokens(
  previous: string,
  next: string,
  tokens: MentionToken[],
): MentionToken[] {
  if (previous === next) return tokens
  let prefix = 0
  while (prefix < previous.length && prefix < next.length && previous[prefix] === next[prefix]) prefix += 1
  let suffix = 0
  while (
    suffix < previous.length - prefix
    && suffix < next.length - prefix
    && previous[previous.length - suffix - 1] === next[next.length - suffix - 1]
  ) suffix += 1
  const previousChangeEnd = previous.length - suffix
  const delta = next.length - previous.length
  return tokens.flatMap((token) => {
    let updated: MentionToken
    if (token.end <= prefix) updated = token
    else if (token.start >= previousChangeEnd) {
      updated = { ...token, start: token.start + delta, end: token.end + delta }
    } else return []
    return next.slice(updated.start, updated.end) === `@${updated.label}` ? [updated] : []
  })
}

export function stripStructuredMentions(draft: MentionDraft): string {
  let result = draft.text
  for (const token of [...draft.tokens].sort((left, right) => right.start - left.start)) {
    if (result.slice(token.start, token.end) === `@${token.label}`) {
      result = `${result.slice(0, token.start)} ${result.slice(token.end)}`
    }
  }
  return result.replace(/\s+/g, ' ').trim()
}

export function draftReferences(draft: MentionDraft): RunReference[] {
  const seen = new Set<string>()
  return draft.tokens.flatMap(({ reference }) => {
    const key = JSON.stringify(reference)
    if (seen.has(key)) return []
    seen.add(key)
    return [reference]
  })
}
