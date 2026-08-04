import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ConversationTasks } from '../features/projects/ConversationTasks'
import {
  getConversationTaskOutput,
  getConversationTasks,
  stopConversationTask,
} from '../shared/api'
import type { RuntimeTask } from '../shared/types'

vi.mock('../shared/api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../shared/api')>(),
  getConversationTasks: vi.fn(),
  getConversationTaskOutput: vi.fn(),
  stopConversationTask: vi.fn(),
}))

const task: RuntimeTask = {
  id: 'task-1',
  run_id: 'run-1',
  call_id: 'call-1',
  kind: 'detached_service',
  status: 'running',
  command: 'npm run dev -- --host 127.0.0.1',
  cwd: 'D:\\workspace',
  effect: 'mutating',
  pid: 4242,
  shell_version: '7.6.3',
  exit_code: null,
  elapsed_ms: null,
  timed_out: false,
  artifact_available: true,
  error: '',
  notification_run_id: null,
  notification_consumed_at: null,
  created_at: '2026-07-29T00:00:00Z',
  started_at: '2026-07-29T00:00:00Z',
  finished_at: null,
}

describe('ConversationTasks', () => {
  beforeEach(() => {
    vi.mocked(getConversationTasks).mockReset().mockResolvedValue([task])
    vi.mocked(getConversationTaskOutput).mockReset().mockResolvedValue({
      content: 'server started',
      start: 0,
      end: 14,
      total_bytes: 14,
      has_more_before: false,
      status: 'running',
    })
    vi.mocked(stopConversationTask).mockReset()
  })

  it('shows current-conversation command details, live output, and stops the task', async () => {
    vi.mocked(stopConversationTask).mockResolvedValue({
      ...task,
      status: 'canceled',
      error: '后台任务已停止',
      finished_at: '2026-07-29T00:00:01Z',
    })
    render(<ConversationTasks conversationId="chat-1" />)

    expect(await screen.findByRole('button', { name: /后台任务 1/ })).toBeInTheDocument()
    expect(getConversationTasks).toHaveBeenCalledWith('chat-1')
    fireEvent.click(screen.getByRole('button', { name: /后台任务 1/ }))
    fireEvent.click(screen.getByRole('button', { name: /npm run dev/ }))

    const dialog = await screen.findByRole('dialog', { name: '后台任务详情' })
    expect(dialog).toBeInTheDocument()
    expect(dialog.parentElement).toHaveClass('task-details-backdrop')
    expect(screen.getByText('D:\\workspace')).toBeInTheDocument()
    expect(screen.getAllByText('PID 4242')).toHaveLength(2)
    expect(await screen.findByText('server started')).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '停止任务' }))
    expect(screen.getByText(/终止该命令及其子进程/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '确认停止' }))
    await waitFor(() => expect(stopConversationTask).toHaveBeenCalledWith('chat-1', 'task-1'))
    expect((await screen.findAllByText('已停止')).length).toBeGreaterThan(0)
    expect(screen.getByText('用户停止（无正常退出码）')).toBeInTheDocument()
  })

  it('loads older terminal output inside the modal', async () => {
    const completed = {
      ...task,
      status: 'succeeded' as const,
      exit_code: 0,
      elapsed_ms: 1500,
      notification_run_id: 'run-2',
      notification_consumed_at: '2026-07-29T00:00:02Z',
    }
    vi.mocked(getConversationTasks).mockResolvedValue([completed])
    vi.mocked(getConversationTaskOutput)
      .mockResolvedValueOnce({
        content: 'new', start: 128, end: 131, total_bytes: 131,
        has_more_before: true, status: 'succeeded',
      })
      .mockResolvedValueOnce({
        content: 'old\n', start: 0, end: 128, total_bytes: 131,
        has_more_before: false, status: 'succeeded',
      })
    render(<ConversationTasks conversationId="chat-2" />)

    fireEvent.click(await screen.findByRole('button', { name: '后台任务' }))
    fireEvent.click(screen.getByRole('button', { name: /npm run dev/ }))
    fireEvent.click(await screen.findByRole('button', { name: '加载更早输出' }))

    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('old new'))
    expect(screen.getAllByText('2 秒').length).toBeGreaterThan(0)
    expect(screen.getAllByText('已通知模型').length).toBeGreaterThan(0)
    expect(getConversationTaskOutput).toHaveBeenLastCalledWith('chat-2', 'task-1', 128)
  })

  it('shows when a terminal result is waiting for the next model boundary', async () => {
    vi.mocked(getConversationTasks).mockResolvedValue([{
      ...task,
      status: 'failed',
      finished_at: '2026-07-29T00:00:02Z',
    }])
    render(<ConversationTasks conversationId="chat-3" />)

    fireEvent.click(await screen.findByRole('button', { name: '后台任务' }))
    expect(screen.getByText('等待通知模型')).toBeInTheDocument()
  })

  it('treats timezone-less API timestamps as UTC for live durations', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-08-04T11:00:08Z'))
    vi.mocked(getConversationTasks).mockResolvedValue([{
      ...task,
      started_at: '2026-08-04T11:00:00',
    }])
    render(<ConversationTasks conversationId="chat-4" />)

    fireEvent.click(await screen.findByRole('button', { name: /后台任务 1/ }))
    expect(screen.getByText('8 秒')).toBeInTheDocument()
    expect(screen.queryByText('28808 秒')).not.toBeInTheDocument()
    now.mockRestore()
  })
})
