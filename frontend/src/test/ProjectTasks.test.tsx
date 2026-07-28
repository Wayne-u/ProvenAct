import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ProjectTasks } from '../features/projects/ProjectTasks'
import { cancelProjectTask, getProjectTasks } from '../shared/api'
import type { RuntimeTask } from '../shared/types'

vi.mock('../shared/api', () => ({
  getProjectTasks: vi.fn(),
  cancelProjectTask: vi.fn(),
}))

const task: RuntimeTask = {
  id: 'task-1',
  run_id: 'run-1',
  conversation_id: 'chat-1',
  conversation_title: '启动开发服务器',
  call_id: 'call-1',
  kind: 'detached_service',
  status: 'running',
  pid: 4242,
  shell_version: '7.6.3',
  exit_code: null,
  elapsed_ms: null,
  timed_out: false,
  artifact_available: true,
  error: '',
  created_at: '2026-07-29T00:00:00Z',
  started_at: '2026-07-29T00:00:00Z',
  finished_at: null,
}

describe('ProjectTasks', () => {
  beforeEach(() => {
    vi.mocked(getProjectTasks).mockReset()
    vi.mocked(getProjectTasks).mockResolvedValue([task])
    vi.mocked(cancelProjectTask).mockReset()
  })

  it('shows project-scoped services, output, and cancellation', async () => {
    vi.mocked(cancelProjectTask).mockResolvedValue({
      ...task,
      status: 'canceled',
      error: '后台任务已取消',
      finished_at: '2026-07-29T00:00:01Z',
    })
    render(<MemoryRouter><ProjectTasks projectId="project-1" /></MemoryRouter>)

    expect(await screen.findByRole('button', { name: /项目任务 1/ })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /项目任务 1/ }))
    expect(screen.getByText('常驻服务')).toBeInTheDocument()
    expect(screen.getByText('PID 4242')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '启动开发服务器' })).toHaveAttribute(
      'href',
      '/projects/project-1/chat/chat-1',
    )
    expect(screen.getByRole('link', { name: '完整输出' })).toHaveAttribute(
      'href',
      '/api/projects/project-1/tasks/task-1/output',
    )

    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    await waitFor(() => expect(cancelProjectTask).toHaveBeenCalledWith('project-1', 'task-1'))
    expect(await screen.findByText('已取消')).toBeInTheDocument()
  })
})
