import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { useChatAction } from '../features/chat/useChatAction'

describe('useChatAction', () => {
  it('rejects a competing action before it can produce a second side effect', async () => {
    let finish!: () => void
    const firstAction = vi.fn(() => new Promise<void>((resolve) => { finish = resolve }))
    const secondAction = vi.fn().mockResolvedValue(undefined)
    const { result } = renderHook(() => useChatAction(vi.fn(), vi.fn()))
    let pending!: Promise<boolean>

    act(() => { pending = result.current.run('approval', '提交审批', firstAction) })
    await expect(result.current.run('cancel', '取消运行', secondAction, { rethrow: true })).rejects.toThrow('已有运行操作正在处理')
    expect(secondAction).not.toHaveBeenCalled()

    await act(async () => { finish(); await pending })
    expect(result.current.busy).toBe('')
  })
})
