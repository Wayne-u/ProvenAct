import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { RunDisclosure } from '../features/chat/RunDisclosure'
import type { ConversationRun, RunEvent } from '../shared/types'

const run: ConversationRun = {
  id: 'run-1', conversation_id: 'conversation-1', user_message_id: 'user-1', assistant_message_id: 'assistant-1',
  mode: 'deep_research', status: 'succeeded', stage: 'done', model_profile_id: 'profile-1', thinking_effort: 'high',
  retrieval_folder_ids: [], max_parallel_agents: 3, max_tool_calls: 32, tool_calls_used: 1, current_activity: '完成',
  report_summary: '摘要', has_evidence_gaps: false, input_tokens: 10, output_tokens: 20, reasoning_tokens: 5,
  error: null, active_agent_count: 0, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:02Z',
  started_at: '2026-07-14T00:00:00Z', finished_at: '2026-07-14T00:00:02Z',
  steps: [{ id: 'step-1', key: 'step_1', title: '查找证据', position: 0, depends_on: [], acceptance_criteria: '至少一条证据', status: 'completed', supplemental: false, evidence_count: 1, current_activity: '完成', review_summary: '通过', missing_evidence: [] }],
}

const events: RunEvent[] = [{
  id: 1, event_type: 'tool_finished', status: 'succeeded', title: '搜索知识库', detail: '找到 1 条证据', step_id: 'step-1', fields: [], citations: [], created_at: '2026-07-14T00:00:01Z',
  tool: { id: 'tool-1', call_id: 'call-1', tool_name: 'search_knowledge_base', display_name: '搜索知识库', status: 'succeeded', summary: '找到 1 条证据', elapsed_ms: 800, parameters: [{ label: '检索词', value: 'TPSN 动态场景' }], results: [{ label: '命中', value: ['论文 A', '论文 B'] }], citations: [], error: null },
}]

describe('RunDisclosure', () => {
  it('renders readable nested tool details without raw JSON', () => {
    render(<RunDisclosure run={run} events={events} citationCount={1} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)
    fireEvent.click(screen.getByText(/研究完成/))
    fireEvent.click(screen.getByText('查找证据'))
    fireEvent.click(screen.getByText('搜索知识库'))
    expect(screen.getByText('TPSN 动态场景')).toBeInTheDocument()
    expect(screen.getByText('论文 A')).toBeInTheDocument()
    expect(document.querySelector('pre')).toBeNull()
    expect(document.body.textContent).not.toContain('{"')
  })
})
