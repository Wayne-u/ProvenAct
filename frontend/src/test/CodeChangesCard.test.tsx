import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CodeChangesCard } from '../features/chat/CodeChangesCard'
import { api } from '../shared/api'
import type { ConversationRun, RunEvent, WorkspaceChanges } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))

const run = {
  id: 'run-1', status: 'succeeded', workspace_change_count: 3, can_revert: true,
} as ConversationRun

const changes: WorkspaceChanges = {
  run_id: 'run-1', source_change_count: 2, metadata_change_count: 1, added_lines: 12, deleted_lines: 4, notice: '',
  changes: [
    { id: '1', path: 'src/app.ts', change_type: 'modified', content_kind: 'text', revertable: true, before_size: 10, after_size: 20 },
    { id: '2', path: 'README.md', change_type: 'created', content_kind: 'text', revertable: true, before_size: null, after_size: 30 },
    { id: '3', path: 'build/app.exe', change_type: 'created', content_kind: 'metadata', revertable: false, before_size: null, after_size: 300 },
  ],
}

describe('CodeChangesCard', () => {
  beforeEach(() => vi.mocked(api).mockReset().mockResolvedValue(changes))

  it('loads, expands, and reverts the run changes', async () => {
    const onRevert = vi.fn()
    render(<CodeChangesCard run={run} events={[]} disabled={false} onRevert={onRevert} />)

    await waitFor(() => expect(api).toHaveBeenCalledWith('/runs/run-1/workspace-changes'))
    expect(screen.getByText('已编辑 2 个文件 · 产物 1')).toBeInTheDocument()
    expect(screen.getByLabelText('新增 12 行，删除 4 行')).toHaveTextContent('+12-4')
    fireEvent.click(screen.getByRole('button', { name: /已编辑 2 个文件/ }))
    expect(screen.getByText('src/app.ts')).toBeInTheDocument()
    expect(screen.getByText('README.md')).toBeInTheDocument()
    expect(screen.queryByText('build/app.exe')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /撤销/ }))
    expect(onRevert).toHaveBeenCalledOnce()
  })

  it('refreshes the totals after a successful edit tool finishes', async () => {
    vi.mocked(api)
      .mockResolvedValueOnce(changes)
      .mockResolvedValueOnce({ ...changes, added_lines: 20, deleted_lines: 7 })
    const props = { run, disabled: false, onRevert: vi.fn() }
    const { rerender } = render(<CodeChangesCard {...props} events={[]} />)
    await waitFor(() => expect(screen.getByLabelText('新增 12 行，删除 4 行')).toBeInTheDocument())

    const event = {
      id: 9,
      event_type: 'tool_finished',
      status: 'succeeded',
      tool: { tool_name: 'edit_file' },
    } as RunEvent
    rerender(<CodeChangesCard {...props} events={[event]} />)

    await waitFor(() => expect(screen.getByLabelText('新增 20 行，删除 7 行')).toBeInTheDocument())
    expect(api).toHaveBeenCalledTimes(2)
  })

  it.each([
    [8, 0, '+8'],
    [0, 5, '-5'],
    [0, 0, ''],
  ])('hides zero line-change directions for %i additions and %i deletions', async (added, deleted, expected) => {
    vi.mocked(api).mockResolvedValue({ ...changes, added_lines: added, deleted_lines: deleted })
    const { container } = render(<CodeChangesCard run={run} events={[]} disabled={false} />)

    await waitFor(() => expect(api).toHaveBeenCalledOnce())
    expect(container.querySelector('.code-line-delta')?.textContent || '').toBe(expected)
    expect(screen.queryByText('+0')).not.toBeInTheDocument()
    expect(screen.queryByText('-0')).not.toBeInTheDocument()
  })
})
