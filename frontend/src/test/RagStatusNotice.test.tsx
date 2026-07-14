import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { RagStatusNotice } from '../features/rag/RagStatusNotice'
import type { KnowledgeBase } from '../shared/types'

const knowledgeBase: KnowledgeBase = {
  id: 'kb-1',
  name: '项目资料',
  description: '',
  embedding_profile_id: null,
  evidence_threshold: 0.5,
  retrieval_available: false,
  retrieval_unavailable_reason: 'embedding_not_configured',
  rag_state: 'unavailable',
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
}

describe('RagStatusNotice', () => {
  it('explains Chat-only mode and disappears when retrieval becomes ready', () => {
    const { rerender } = render(<RagStatusNotice kb={knowledgeBase} />)
    expect(screen.getByRole('status')).toHaveTextContent('普通聊天仍可使用')

    rerender(<RagStatusNotice kb={{ ...knowledgeBase, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready' }} />)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })
})
