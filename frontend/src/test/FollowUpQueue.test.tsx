import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { FollowUp } from '../shared/types'
import { FollowUpQueue } from '../features/chat/FollowUpQueue'

const item: FollowUp = {
  id: 'followup-1',
  conversation_id: 'conversation-1',
  mode: 'queue',
  status: 'pending',
  composer_text: '检查发布前状态',
  mentions: [],
  attachments: [],
  thinking_effort: 'medium',
  permission_mode: 'auto',
  agent_mode: 'default',
  requested_skill: null,
  skill_arguments: '',
  model_profile_id: 'profile-1',
  created_at: '2026-08-03T00:00:00Z',
  updated_at: '2026-08-03T00:00:00Z',
}

describe('FollowUpQueue', () => {
  it('keeps queue text and all three actions visible', () => {
    const onSteer = vi.fn()
    const onEdit = vi.fn()
    const onDelete = vi.fn()
    render(
      <FollowUpQueue
        items={[item]}
        busyId={null}
        canEdit
        canSteer
        onSteer={onSteer}
        onEdit={onEdit}
        onDelete={onDelete}
      />,
    )

    expect(screen.getByLabelText('排队消息')).toHaveTextContent('检查发布前状态')
    fireEvent.click(screen.getByRole('button', { name: '引导：检查发布前状态' }))
    fireEvent.click(screen.getByRole('button', { name: '编辑：检查发布前状态' }))
    fireEvent.click(screen.getByRole('button', { name: '删除：检查发布前状态' }))
    expect(onSteer).toHaveBeenCalledWith(item.id)
    expect(onEdit).toHaveBeenCalledWith(item.id)
    expect(onDelete).toHaveBeenCalledWith(item.id)
  })

  it('shows steered content as pending without queue actions', () => {
    render(
      <FollowUpQueue
        items={[{ ...item, mode: 'steer' }]}
        busyId={null}
        canEdit
        canSteer
        onSteer={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    )

    expect(screen.getByLabelText('排队消息')).toHaveTextContent('等待引导生效 · 检查发布前状态')
    expect(screen.getByText('等待生效')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /引导：|编辑：|删除：/ })).not.toBeInTheDocument()
  })
})
