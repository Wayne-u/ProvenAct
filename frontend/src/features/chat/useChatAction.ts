import { useRef, useState } from 'react'

export function useChatAction(onError: (key: string, message: string) => void, onStart: () => void) {
  const [busy, setBusy] = useState('')
  const busyRef = useRef('')

  const run = async (key: string, label: string, action: () => Promise<void>, options: { rethrow?: boolean } = {}) => {
    if (busyRef.current) {
      if (options.rethrow) throw new Error('已有运行操作正在处理')
      return false
    }
    busyRef.current = key
    setBusy(key)
    onStart()
    try {
      await action()
      return true
    } catch (error) {
      onError(key, `${label}失败：${(error as Error).message}`)
      if (options.rethrow) throw error
      return false
    } finally {
      busyRef.current = ''
      setBusy('')
    }
  }

  return { busy, isBusy: () => Boolean(busyRef.current), run }
}
