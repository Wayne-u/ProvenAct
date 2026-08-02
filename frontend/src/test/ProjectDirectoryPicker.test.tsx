import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ProjectDirectoryPicker } from '../features/projects/ProjectDirectoryPicker'
import { browseWorkspace, getWorkspaceRoots } from '../shared/api'

vi.mock('../shared/api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../shared/api')>(),
  browseWorkspace: vi.fn(),
  getWorkspaceRoots: vi.fn(),
}))

describe('ProjectDirectoryPicker', () => {
  beforeEach(() => {
    vi.mocked(getWorkspaceRoots).mockReset().mockResolvedValue({ roots: ['D:\\', 'E:\\'] })
    vi.mocked(browseWorkspace).mockReset().mockImplementation(async (path) => {
      if (path === 'D:\\work') {
        return { path, parent: 'D:\\', directories: [] }
      }
      return {
        path: 'D:\\',
        parent: null,
        directories: [{ name: 'work', path: 'D:\\work' }],
      }
    })
  })

  it('returns from a drive root to the drive list and still supports parent navigation', async () => {
    render(<ProjectDirectoryPicker onClose={vi.fn()} onSelect={vi.fn()} />)

    fireEvent.click(await screen.findByRole('button', { name: 'D:\\' }))
    expect(await screen.findByRole('button', { name: '返回磁盘列表' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: '返回磁盘列表' }))
    expect(screen.getByRole('button', { name: 'D:\\' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'D:\\' }))
    fireEvent.click(await screen.findByRole('button', { name: 'work' }))
    fireEvent.click(await screen.findByRole('button', { name: '上一级' }))
    await waitFor(() => expect(browseWorkspace).toHaveBeenLastCalledWith('D:\\'))
  })

  it('keeps the current-directory action stable and selects the browsed directory', async () => {
    const onSelect = vi.fn().mockResolvedValue(undefined)
    render(<ProjectDirectoryPicker onClose={vi.fn()} onSelect={onSelect} />)

    const useButton = screen.getByRole('button', { name: '使用当前目录' })
    expect(useButton).toBeDisabled()
    expect(useButton).toHaveClass('workspace-picker-use-button')
    fireEvent.click(await screen.findByRole('button', { name: 'D:\\' }))
    await waitFor(() => expect(useButton).toBeEnabled())
    fireEvent.click(useButton)

    await waitFor(() => expect(onSelect).toHaveBeenCalledWith('D:\\'))
  })
})
