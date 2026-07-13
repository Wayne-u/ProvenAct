import { describe, expect, it } from 'vitest'

import {
  folderPath,
  mentionedFolderIds,
  mentionSearchTerm,
  replaceActiveMention,
  stripFolderMentions,
} from '../features/chat/mentions'
import type { DocumentFolder } from '../shared/types'

const folders: DocumentFolder[] = [
  { id: 'root', knowledge_base_id: 'kb', parent_id: null, name: '资料', source_kind: 'manual', external_key: null, is_system: false, direct_document_count: 1, total_document_count: 2 },
  { id: 'child', knowledge_base_id: 'kb', parent_id: 'root', name: '风电 故障', source_kind: 'manual', external_key: null, is_system: false, direct_document_count: 1, total_document_count: 1 },
]

describe('folder mentions', () => {
  it('resolves manual nested mentions without retaining the parent by prefix', () => {
    const input = '@资料/风电 故障 比较诊断方法'

    expect(folderPath(folders[1], folders)).toBe('资料/风电 故障')
    expect(mentionedFolderIds(input, folders)).toEqual(['child'])
    expect(stripFolderMentions(input, folders)).toBe('比较诊断方法')
  })

  it('supports multiple folders and removes the full-scope token', () => {
    expect(mentionedFolderIds('@资料 总结 @资料/风电 故障', folders)).toEqual(['root', 'child'])
    expect(stripFolderMentions('@全部资料 比较不同方案', folders)).toBe('比较不同方案')
  })

  it('closes suggestions after selection and can replace an active mention', () => {
    const selected = replaceActiveMention('/agent @风电', '资料/风电 故障')

    expect(selected).toBe('/agent @资料/风电 故障 ')
    expect(mentionSearchTerm(selected, folders)).toBeNull()
    expect(mentionSearchTerm('请检索 @风电', folders)).toBe('风电')
  })
})
