import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ProjectSettingsDrawer } from '../features/projects/ProjectSettingsDrawer'
import { api } from '../shared/api'
import type { Project, SkillDetail, SkillSummary } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))
vi.mock('../app/AppContext', () => ({
  useApp: () => ({ knowledgeBases: [], upsertProject: vi.fn() }),
}))

const project: Project = {
  id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
  knowledge_bases: [],
}
const skill: SkillSummary = {
  name: 'review', description: '检查代码', version: '1', argument_hint: '[范围]',
  when_to_use: '需要代码审查时', allowed_tools: ['read_file'], user_invocable: true,
  model_invocable: true, source: 'project', relative_path: '.claude/skills/review/SKILL.md', paths: ['src/**/*.py'],
  sha256: 'a'.repeat(64), enabled: true, valid: true, removable: true, errors: [], shadowed_source: null,
}
const detail: SkillDetail = { ...skill, content: '# 审查流程\n\n先读取目标文件。' }

describe('ProjectSettingsDrawer', () => {
  it('opens on Skills, loads details, and updates the project preference', async () => {
    const onSkills = vi.fn()
    vi.mocked(api)
      .mockResolvedValueOnce(detail)
      .mockResolvedValueOnce({ ...skill, enabled: false })

    render(<ProjectSettingsDrawer project={project} skills={[skill]} skillError="" onSkills={onSkills} onClose={vi.fn()} />)

    expect(screen.getByRole('button', { name: /Skills/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByRole('button', { name: 'Shell' })).not.toBeInTheDocument()
    expect(await screen.findByText('审查流程')).toBeInTheDocument()
    expect(screen.getByText('src/**/*.py')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch', { name: '在列表中禁用 review' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1/skills/review', {
      method: 'PUT',
      body: JSON.stringify({ enabled: false, expected_sha256: skill.sha256 }),
    }))
    expect(onSkills).toHaveBeenCalledWith([{ ...skill, enabled: false }])
  })

  it('opens the selected Skill in the system file manager', async () => {
    vi.mocked(api)
      .mockResolvedValueOnce(detail)
      .mockResolvedValueOnce(undefined)
    render(<ProjectSettingsDrawer project={project} skills={[skill]} skillError="" onSkills={vi.fn()} onClose={vi.fn()} />)

    await screen.findByText('审查流程')
    fireEvent.click(screen.getByRole('button', { name: '在资源管理器打开 review' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith(
      '/projects/project-1/skills/review/reveal',
      { method: 'POST' },
    ))
  })

  it('filters invalid Skills while keeping the result selectable', async () => {
    const invalid = { ...skill, name: 'broken', valid: false, enabled: true, errors: ['YAML 无效'] }
    vi.mocked(api).mockResolvedValue({ ...invalid, content: '' })
    render(<ProjectSettingsDrawer project={project} skills={[skill, invalid]} skillError="" onSkills={vi.fn()} onClose={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: '无效' }))

    expect(screen.getByRole('button', { name: /broken/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /review/ })).not.toBeInTheDocument()
  })

  it('uninstalls a removable Skill and refreshes the catalog', async () => {
    const onSkills = vi.fn()
    vi.mocked(api)
      .mockResolvedValueOnce(detail)
      .mockResolvedValueOnce(undefined)
      .mockResolvedValueOnce([])
    render(<ProjectSettingsDrawer project={project} skills={[skill]} skillError="" onSkills={onSkills} onClose={vi.fn()} />)

    await screen.findByText('审查流程')
    fireEvent.click(screen.getByRole('button', { name: '卸载 review' }))
    fireEvent.click(screen.getByRole('button', { name: '确认卸载' }))

    await waitFor(() => expect(api).toHaveBeenCalledWith(
      `/projects/project-1/skills/review?expected_sha256=${skill.sha256}`,
      { method: 'DELETE' },
    ))
    expect(onSkills).toHaveBeenCalledWith([])
  })

  it('loads and saves project network settings with optimistic conflict hash', async () => {
    const network = {
      enabled: false, search_enabled: true, fetch_enabled: true,
      search_provider: 'tavily' as const, search_mode: 'balanced' as const,
      safe_search: 'moderate' as const, blocked_domains: [], sha256: 'b'.repeat(64),
      provider_configured: false, provider_enabled: false,
      search_available: false, fetch_available: false, updated_at: null,
    }
    vi.mocked(api)
      .mockResolvedValueOnce(detail)
      .mockResolvedValueOnce(network)
      .mockResolvedValueOnce({ ...network, enabled: true, fetch_available: true })
    render(<MemoryRouter><ProjectSettingsDrawer project={project} skills={[skill]} skillError="" onSkills={vi.fn()} onClose={vi.fn()} /></MemoryRouter>)

    fireEvent.click(screen.getByRole('button', { name: /联网/ }))
    await screen.findByText('当前供应商尚未配置 Key。')
    expect(document.querySelector('.network-project-settings select')).not.toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('搜索供应商'))
    fireEvent.click(screen.getByRole('option', { name: 'Brave' }))
    fireEvent.click(screen.getByRole('switch', { name: '项目联网' }))
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1/network', {
      method: 'PUT',
      body: JSON.stringify({
        enabled: true,
        search_enabled: true,
        fetch_enabled: true,
        search_provider: 'brave',
        search_mode: 'balanced',
        safe_search: 'moderate',
        blocked_domains: [],
        expected_sha256: network.sha256,
      }),
    }))
  })
})
