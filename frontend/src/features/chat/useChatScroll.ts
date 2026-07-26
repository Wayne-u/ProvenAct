import { useCallback, useEffect, useRef, useState } from 'react'

const BOTTOM_THRESHOLD = 80

export function useChatScroll() {
  const viewport = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const frame = useRef(0)
  const [showJump, setShowJump] = useState(false)

  const scheduleLatest = useCallback(() => {
    window.cancelAnimationFrame(frame.current)
    frame.current = window.requestAnimationFrame(() => {
      const element = viewport.current
      if (element && following.current) element.scrollTop = element.scrollHeight
    })
  }, [])

  const pinLatest = useCallback(() => {
    following.current = true
    setShowJump(false)
    scheduleLatest()
  }, [scheduleLatest])

  const followContent = useCallback(() => {
    if (following.current) scheduleLatest()
  }, [scheduleLatest])

  const handleScroll = useCallback(() => {
    const element = viewport.current
    if (!element) return
    const atBottom = (
      element.scrollHeight - element.scrollTop - element.clientHeight
      < BOTTOM_THRESHOLD
    )
    following.current = atBottom
    setShowJump(!atBottom)
  }, [])

  useEffect(() => {
    const element = content.current
    const viewportElement = viewport.current
    if (!element || !viewportElement) return
    const observer = new ResizeObserver(followContent)
    observer.observe(element)

    const handleToggle = (event: Event) => {
      const details = event.target
      if (event.isTrusted && details instanceof HTMLDetailsElement && details.open) {
        following.current = false
        setShowJump(true)
      }
    }
    viewportElement.addEventListener('toggle', handleToggle, true)

    return () => {
      observer.disconnect()
      viewportElement.removeEventListener('toggle', handleToggle, true)
    }
  }, [followContent])

  useEffect(() => () => window.cancelAnimationFrame(frame.current), [])

  return {
    viewport,
    content,
    showJump,
    pinLatest,
    followContent,
    handleScroll,
  }
}
