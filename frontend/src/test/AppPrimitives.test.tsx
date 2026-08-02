import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { Modal } from '../app/AppPrimitives'

describe('Modal', () => {
  it('portals the viewport backdrop to the document body', () => {
    const onClose = vi.fn()
    const { container } = render(
      <div><Modal title="测试弹窗" onClose={onClose}>内容</Modal></div>,
    )

    const dialog = screen.getByRole('dialog', { name: '测试弹窗' })
    const backdrop = dialog.parentElement
    expect(backdrop).toHaveClass('modal-backdrop')
    expect(backdrop?.parentElement).toBe(document.body)
    expect(container.querySelector('.modal-backdrop')).toBeNull()
    fireEvent.mouseDown(backdrop!)
    expect(onClose).toHaveBeenCalledOnce()
  })
})
