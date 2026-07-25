import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ProjectSettingsDrawer } from '../features/projects/ProjectSettingsDrawer'
import { api } from '../shared/api'
import type { Project, SkillDetail, SkillSummary } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))
vi.mock('../app/AppContext', () => ({
  useApp: () => ({ knowledgeBases: [], upsertProject: vi.fn() }),
}))

const project: Project = {
  id: 'project-1', name: 'my-rag', root_path: 'D:\\my-rag', archived_at: null,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
  knowledge_bases: [],
}
const skill: SkillSummary = {
  name: 'review', description: '检查代码', version: '1', argument_hint: '[范围]',
  when_to_use: '需要代码审查时', allowed_tools: ['read_file'], user_invocable: true,
  model_invocable: true, source: 'project', relative_path: '.claude/skills/review/SKILL.md',
  sha256: 'a'.repeat(64), enabled: true, valid: true, errors: [], shadowed_source: null,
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
    expect(await screen.findByText('审查流程')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch', { name: '禁用 review' }))

    await waitFor(() => expect(api).toHaveBeenLastCalledWith('/projects/project-1/skills/review', {
      method: 'PUT',
      body: JSON.stringify({ enabled: false, expected_sha256: skill.sha256 }),
    }))
    expect(onSkills).toHaveBeenCalledWith([{ ...skill, enabled: false }])
  })

  it('filters invalid Skills while keeping the result selectable', async () => {
    const invalid = { ...skill, name: 'broken', valid: false, enabled: true, errors: ['YAML 无效'] }
    vi.mocked(api).mockResolvedValue({ ...invalid, content: '' })
    render(<ProjectSettingsDrawer project={project} skills={[skill, invalid]} skillError="" onSkills={vi.fn()} onClose={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: '无效' }))

    expect(screen.getByRole('button', { name: /broken/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /review/ })).not.toBeInTheDocument()
  })

  it('labels bundled Skills as built in', async () => {
    const bundled = { ...skill, name: 'skill-creator', source: 'system' as const }
    vi.mocked(api).mockResolvedValue({ ...bundled, content: '# Skill Creator' })

    render(<ProjectSettingsDrawer project={project} skills={[bundled]} skillError="" onSkills={vi.fn()} onClose={vi.fn()} />)

    expect(await screen.findByText('内置')).toBeInTheDocument()
  })
})
