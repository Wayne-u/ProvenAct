import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { useChatScroll } from '../features/chat/useChatScroll'

describe('useChatScroll', () => {
  it('keeps the jump control hidden at the follow threshold boundary', () => {
    const { result } = renderHook(() => useChatScroll())
    const viewport = document.createElement('div')
    Object.defineProperties(viewport, {
      scrollHeight: { value: 1_200 },
      clientHeight: { value: 400 },
      scrollTop: { value: 720, writable: true },
    })

    act(() => {
      result.current.viewport.current = viewport
      result.current.handleScroll()
    })

    expect(result.current.showJump).toBe(false)
  })

  it('smoothly returns the chat viewport to the latest content', () => {
    const { result } = renderHook(() => useChatScroll())
    const viewport = document.createElement('div')
    const scrollTo = vi.fn()
    Object.defineProperties(viewport, {
      scrollHeight: { value: 1_200 },
      clientHeight: { value: 400 },
      scrollTop: { value: 100, writable: true },
      scrollTo: { value: scrollTo },
    })

    act(() => {
      result.current.viewport.current = viewport
      result.current.handleScroll()
    })
    expect(result.current.showJump).toBe(true)

    act(() => result.current.jumpToLatest())

    expect(scrollTo).toHaveBeenCalledWith({ top: 1_200, behavior: 'smooth' })
    expect(result.current.showJump).toBe(false)
  })
})
