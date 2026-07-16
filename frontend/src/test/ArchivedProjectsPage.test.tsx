import { fireEvent, render, screen, waitFor } from '@testing-library/react'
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

describe('ArchivedProjectsPage', () => {
  beforeEach(() => vi.mocked(api).mockReset())

  it('loads archived projects and shows their local path and status', async () => {
    vi.mocked(api).mockResolvedValueOnce([project])

    render(<ArchivedProjectsPage onProjectsChanged={vi.fn()} />)

    expect(await screen.findByText('旧项目')).toBeInTheDocument()
    expect(screen.getByText('D:\\projects\\legacy')).toBeInTheDocument()
    expect(screen.getByText('已归档')).toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/projects?archived=true')
  })

  it('restores a project and refreshes the active project list', async () => {
    const onProjectsChanged = vi.fn().mockResolvedValue(undefined)
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce({ ...project, archived_at: null })
    render(<ArchivedProjectsPage onProjectsChanged={onProjectsChanged} />)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1/restore', { method: 'POST' }))
    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
  })

  it('keeps the archived project visible when restore fails', async () => {
    vi.mocked(api).mockResolvedValueOnce([project]).mockRejectedValueOnce(new Error('本地项目目录不存在'))
    render(<ArchivedProjectsPage onProjectsChanged={vi.fn()} />)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    expect(await screen.findByText('本地项目目录不存在')).toBeInTheDocument()
    expect(screen.getByText('旧项目')).toBeInTheDocument()
  })

  it('keeps a successful restore when the active project list refresh fails', async () => {
    const onProjectsChanged = vi.fn().mockRejectedValue(new Error('网络中断'))
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce({ ...project, archived_at: null })
    render(<ArchivedProjectsPage onProjectsChanged={onProjectsChanged} />)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '恢复' }))

    expect(await screen.findByText('项目已恢复，但列表刷新失败：网络中断')).toBeInTheDocument()
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/projects/project-1/restore', { method: 'POST' })
    expect(api).toHaveBeenCalledTimes(2)
  })

  it('requires confirmation before permanently deleting a project', async () => {
    const onProjectsChanged = vi.fn().mockResolvedValue(undefined)
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce(undefined)
    render(<ArchivedProjectsPage onProjectsChanged={onProjectsChanged} />)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '永久删除' }))
    expect(screen.getByRole('dialog', { name: '永久删除项目' })).toBeInTheDocument()
    expect(api).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: '确认永久删除' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1', { method: 'DELETE' }))
    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('dialog', { name: '永久删除项目' })).not.toBeInTheDocument()
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
  })

  it('keeps a successful deletion when the project list refresh fails', async () => {
    const onProjectsChanged = vi.fn().mockRejectedValue(new Error('刷新超时'))
    vi.mocked(api).mockResolvedValueOnce([project]).mockResolvedValueOnce(undefined)
    render(<ArchivedProjectsPage onProjectsChanged={onProjectsChanged} />)
    await screen.findByText('旧项目')

    fireEvent.click(screen.getByRole('button', { name: '永久删除' }))
    fireEvent.click(screen.getByRole('button', { name: '确认永久删除' }))

    expect(await screen.findByText('项目已永久删除，但列表刷新失败：刷新超时')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: '永久删除项目' })).not.toBeInTheDocument()
    expect(screen.queryByText('旧项目')).not.toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/projects/project-1', { method: 'DELETE' })
    expect(api).toHaveBeenCalledTimes(2)
  })
})
