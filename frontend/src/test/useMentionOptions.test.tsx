import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useMentionOptions } from '../features/chat/useMentionOptions'
import { browseProject } from '../shared/api'
import type { DocumentFolder, KnowledgeBase, Project } from '../shared/types'

vi.mock('../shared/api', () => ({ browseProject: vi.fn() }))

const timestamp = '2026-07-16T00:00:00Z'
const project: Project = {
  id: 'project-1',
  name: 'agent-project',
  root_path: 'D:\\agent-project',
  archived_at: null,
  created_at: timestamp,
  updated_at: timestamp,
  knowledge_bases: [
    { id: 'kb-a', name: '方法库 A' },
    { id: 'kb-b', name: '方法库 B' },
  ],
}

function knowledgeBase(id: string, name: string, retrievalAvailable = true): KnowledgeBase {
  return {
    id,
    name,
    description: '',
    embedding_profile_id: null,
    evidence_threshold: 0.5,
    retrieval_available: retrievalAvailable,
    retrieval_unavailable_reason: retrievalAvailable ? null : 'embedding_not_configured',
    rag_state: retrievalAvailable ? 'ready' : 'unavailable',
    created_at: timestamp,
    updated_at: timestamp,
  }
}

function folder(id: string, knowledgeBaseId: string, name: string): DocumentFolder {
  return {
    id,
    knowledge_base_id: knowledgeBaseId,
    parent_id: null,
    name,
    source_kind: 'manual',
    external_key: null,
    is_system: false,
    direct_document_count: 1,
    total_document_count: 1,
  }
}

describe('useMentionOptions', () => {
  beforeEach(() => {
    vi.mocked(browseProject).mockResolvedValue({
      path: '.',
      parent: null,
      directories: [{ name: 'src', path: 'src' }],
    })
  })

  it('keeps mounted knowledge bases separate and submits stable ids', () => {
    const folders = [folder('folder-a', 'kb-a', '工况'), folder('folder-b', 'kb-b', '实验')]
    const { result } = renderHook(() => useMentionOptions(
      project,
      [knowledgeBase('kb-a', '方法库 A'), knowledgeBase('kb-b', '方法库 B')],
      folders,
      '@知识库/',
    ))

    expect(result.current.options.map(({ label }) => label)).toEqual([
      '知识库/方法库 A',
      '知识库/方法库 A/工况',
      '知识库/方法库 B',
      '知识库/方法库 B/实验',
    ])
    expect(result.current.options.map(({ reference }) => reference)).toEqual([
      { kind: 'knowledge_base', knowledge_base_id: 'kb-a' },
      { kind: 'knowledge_folder', knowledge_base_id: 'kb-a', folder_id: 'folder-a' },
      { kind: 'knowledge_base', knowledge_base_id: 'kb-b' },
      { kind: 'knowledge_folder', knowledge_base_id: 'kb-b', folder_id: 'folder-b' },
    ])
  })

  it('uses project-relative directory ids and omits unavailable knowledge scopes', async () => {
    const { result } = renderHook(() => useMentionOptions(
      project,
      [knowledgeBase('kb-a', '方法库 A'), knowledgeBase('kb-b', '方法库 B', false)],
      [],
      '@项目/',
    ))

    await waitFor(() => expect(result.current.options).toContainEqual(expect.objectContaining({
      label: '项目/src',
      reference: { kind: 'workspace_path', path: 'src' },
    })))
    expect(result.current.options.some(({ key }) => key === 'knowledge-base:kb-b')).toBe(false)
  })
})
