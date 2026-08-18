import { act, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { usePacedText } from '../features/chat/usePacedText'

function Probe({text}: {text: string}) {
  return <div data-testid="text">{usePacedText(text, true)}</div>
}

describe('usePacedText', () => {
  it('drains a burst over short display frames', async () => {
    vi.useFakeTimers()
    const target = '这是一段一次到达但应当平滑展示的较长流式回答。'.repeat(5)
    const {rerender} = render(<Probe text="" />)
    rerender(<Probe text={target} />)

    expect(screen.getByTestId('text')).toHaveTextContent('')
    await act(() => vi.advanceTimersByTimeAsync(24))
    const firstFrame = screen.getByTestId('text').textContent ?? ''
    expect(firstFrame.length).toBeGreaterThan(0)
    expect(firstFrame.length).toBeLessThan(target.length)

    await act(() => vi.advanceTimersByTimeAsync(1_000))
    expect(screen.getByTestId('text')).toHaveTextContent(target)
    vi.useRealTimers()
  })
})
