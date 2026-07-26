import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CodeChangesCard } from '../features/chat/CodeChangesCard'
import { api } from '../shared/api'
import type { ConversationRun, WorkspaceChanges } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))

const run = {
  id: 'run-1', status: 'succeeded', workspace_change_count: 3, can_revert: true,
} as ConversationRun

const changes: WorkspaceChanges = {
  run_id: 'run-1', source_change_count: 2, metadata_change_count: 1, notice: '',
  changes: [
    { id: '1', path: 'src/app.ts', change_type: 'modified', content_kind: 'text', revertable: true, before_size: 10, after_size: 20 },
    { id: '2', path: 'README.md', change_type: 'created', content_kind: 'text', revertable: true, before_size: null, after_size: 30 },
    { id: '3', path: 'build/app.exe', change_type: 'created', content_kind: 'metadata', revertable: false, before_size: null, after_size: 300 },
  ],
}

describe('CodeChangesCard', () => {
  beforeEach(() => vi.mocked(api).mockResolvedValue(changes))

  it('loads, expands, and reverts the run changes', async () => {
    const onRevert = vi.fn()
    render(<CodeChangesCard run={run} disabled={false} onRevert={onRevert} />)

    await waitFor(() => expect(api).toHaveBeenCalledWith('/runs/run-1/workspace-changes'))
    expect(screen.getByText('已编辑 2 个文件 · 产物 1')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /已编辑 2 个文件/ }))
    expect(screen.getByText('src/app.ts')).toBeInTheDocument()
    expect(screen.getByText('README.md')).toBeInTheDocument()
    expect(screen.queryByText('build/app.exe')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /撤销/ }))
    expect(onRevert).toHaveBeenCalledOnce()
  })
})
