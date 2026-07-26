import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ArchivedProjectsPage } from '../features/projects/ArchivedProjectsPage'
import { api } from '../shared/api'
import type { Project } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))

const project: Project = {
  id: 'project-1',
  name: '旧项目',
  root_path: 'D:\\projects\\legacy',
  archived_at: '2026-07-15T08:00:00Z',
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-15T08:00:00Z',
  knowledge_bases: [],
}
const activeProject: Project = { ...project, id: 'project-active', name: '活动项目', archived_at: null }
const conversation = {
  id: 'conversation-1',
  project_id: activeProject.id,
  title: '已归档会话',
  chat_profile_id: null,
  thinking_enabled: false,
  thinking_effort: 'medium' as const,
  archived_at: '2026-07-16T08:00:00Z',
  created_at: '2026-07-02T00:00:00Z',
  updated_at: '2026-07-16T08:00:00Z',
}

const renderPage = (onProjectsChanged = vi.fn()) => render(
  <MemoryRouter><ArchivedProjectsPage activeProjects={[activeProject]} onProjectsChanged={onProjectsChanged} /></MemoryRouter>,
)

describe('ArchivedProjectsPage', () => {
  beforeEach(() => vi.mocked(api).mockReset())

  it('loads archived projects and shows their local path and status', async () => {
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce([])

    renderPage()

    expect(await screen.findByText('旧项目')).toBeInTheDocument()
    expect(screen.getByText('D:\\projects\\legacy')).toBeInTheDocument()
    expect(screen.getByText('已归档')).toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/projects?archived=true')
    expect(api).toHaveBeenCalledWith('/conversations?archived=true')
  })

  it('shows archived conversations with their project and restores them', async () => {
    const onProjectsChanged = vi.fn().mockResolvedValue(undefined)
    vi.mocked(api)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([conversation])
      .mockResolvedValueOnce({ ...conversation, archived_at: null })
    renderPage(onProjectsChanged)

    expect(await screen.findByText('已归档会话')).toBeInTheDocument()
    expect(screen.getByText('活动项目')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    await waitFor(() => expect(api).toHaveBeenCalledWith(
      '/conversations/conversation-1/restore',
      { method: 'POST' },
    ))
    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('已归档会话')).not.toBeInTheDocument()
  })

  it('restores a project and refreshes the active project list', async () => {
    const onProjectsChanged = vi.fn().mockResolvedValue(undefined)
    vi.mocked(api)
      .mockResolvedValueOnce([project])
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce({ ...project, archived_at: null })
      .mockResolvedValueOnce([])
    renderPage(onProjectsChanged)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1/restore', { method: 'POST' }))
    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
  })

  it('keeps the archived project visible when restore fails', async () => {
    vi.mocked(api)
      .mockResolvedValueOnce([project])
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error('本地项目目录不存在'))
    renderPage()
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    expect(await screen.findByText('本地项目目录不存在')).toBeInTheDocument()
    expect(screen.getByText('旧项目')).toBeInTheDocument()
  })

  it('keeps a successful restore when the active project list refresh fails', async () => {
    const onProjectsChanged = vi.fn().mockRejectedValue(new Error('网络中断'))
    vi.mocked(api)
      .mockResolvedValueOnce([project])
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce({ ...project, archived_at: null })
      .mockResolvedValueOnce([])
    renderPage(onProjectsChanged)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    expect(await screen.findByText('项目已恢复，但列表刷新失败：网络中断')).toBeInTheDocument()
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/projects/project-1/restore', { method: 'POST' })
    expect(api).toHaveBeenCalledTimes(4)
  })

  it('requires confirmation before permanently deleting a project', async () => {
    const onProjectsChanged = vi.fn().mockResolvedValue(undefined)
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce([]).mockResolvedValueOnce(undefined)
    renderPage(onProjectsChanged)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '永久删除' }))
    expect(screen.getByRole('dialog', { name: '永久删除项目' })).toBeInTheDocument()
    expect(api).toHaveBeenCalledTimes(2)

    fireEvent.click(screen.getByRole('button', { name: '确认永久删除' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1', { method: 'DELETE' }))
    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('dialog', { name: '永久删除项目' })).not.toBeInTheDocument()
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
  })

  it('requires confirmation before permanently deleting an archived conversation', async () => {
    const onProjectsChanged = vi.fn().mockResolvedValue(undefined)
    vi.mocked(api)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([conversation])
      .mockResolvedValueOnce(undefined)
    renderPage(onProjectsChanged)
    await screen.findByText('已归档会话')

    fireEvent.click(screen.getByRole('button', { name: '永久删除' }))
    expect(screen.getByRole('dialog', { name: '永久删除会话' })).toBeInTheDocument()
    expect(api).toHaveBeenCalledTimes(2)

    fireEvent.click(screen.getByRole('button', { name: '确认永久删除' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith(
      '/conversations/conversation-1',
      { method: 'DELETE' },
    ))
    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('dialog', { name: '永久删除会话' })).not.toBeInTheDocument()
    expect(screen.queryByText('已归档会话')).not.toBeInTheDocument()
  })

  it('keeps a successful deletion when the project list refresh fails', async () => {
    const onProjectsChanged = vi.fn().mockRejectedValue(new Error('刷新超时'))
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce([]).mockResolvedValueOnce(undefined)
    renderPage(onProjectsChanged)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '永久删除' }))
    fireEvent.click(screen.getByRole('button', { name: '确认永久删除' }))

    expect(await screen.findByText('项目已永久删除，但列表刷新失败：刷新超时')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: '永久删除项目' })).not.toBeInTheDocument()
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/projects/project-1', { method: 'DELETE' })
    expect(api).toHaveBeenCalledTimes(3)
  })
})
