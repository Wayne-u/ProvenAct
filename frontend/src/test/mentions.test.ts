import { describe, expect, it } from 'vitest'
import {
  activeMention,
  draftReferences,
  insertMention,
  reconcileMentionTokens,
  stripStructuredMentions,
  type MentionOption,
} from '../features/chat/mentions'

const folderOption: MentionOption = {
  key: 'knowledge-folder:kb:child',
  label: '知识库/项目资料/资料/风电 故障',
  group: '知识库文件夹',
  reference: { kind: 'knowledge_folder', knowledge_base_id: 'kb', folder_id: 'child' },
}

describe('structured mentions', () => {
  it('only scopes a mention selected from structured suggestions', () => {
    const inserted = insertMention('请比较 @风电', folderOption)

    expect(inserted.text).toBe('请比较 @知识库/项目资料/资料/风电 故障 ')
    expect(draftReferences(inserted)).toEqual([folderOption.reference])
    expect(stripStructuredMentions(inserted)).toBe('请比较')
  })

  it('treats manually typed @ text as ordinary content', () => {
    const draft = { text: '请比较 @知识库/项目资料', tokens: [] }

    expect(draftReferences(draft)).toEqual([])
    expect(stripStructuredMentions(draft)).toBe(draft.text)
  })

  it('moves intact tokens after edits and invalidates edited tokens', () => {
    const inserted = insertMention('@风电', folderOption)
    const prefixed = `重点：${inserted.text}`
    const moved = reconcileMentionTokens(inserted.text, prefixed, inserted.tokens)

    expect(moved[0].start).toBe(inserted.tokens[0].start + 3)
    expect(reconcileMentionTokens(prefixed, prefixed.replace('风电', '叶片'), moved)).toEqual([])
  })

  it('detects only the active trailing mention query', () => {
    expect(activeMention('请看 @项目/src')).toEqual({ start: 3, end: 10, term: '项目/src' })
    expect(activeMention('请看 @项目/src\n继续')).toBeNull()
  })
})
