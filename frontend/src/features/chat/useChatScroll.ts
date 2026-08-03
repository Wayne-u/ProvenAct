import { useCallback, useEffect, useRef, useState } from 'react'

const BOTTOM_THRESHOLD = 80

export function useChatScroll() {
  const viewport = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const jumping = useRef(false)
  const frame = useRef(0)
  const toggleFrame = useRef(0)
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
    jumping.current = false
    setShowJump(false)
    scheduleLatest()
  }, [scheduleLatest])

  const jumpToLatest = useCallback(() => {
    const element = viewport.current
    if (!element) return
    following.current = true
    jumping.current = true
    setShowJump(false)
    element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' })
  }, [])

  const followContent = useCallback(() => {
    if (following.current) scheduleLatest()
  }, [scheduleLatest])

  const handleScroll = useCallback(() => {
    const element = viewport.current
    if (!element) return
    const atBottom = (
      element.scrollHeight - element.scrollTop - element.clientHeight
      <= BOTTOM_THRESHOLD
    )
    if (jumping.current) {
      if (atBottom) jumping.current = false
      following.current = true
      setShowJump(false)
      return
    }
    following.current = atBottom
    setShowJump(!atBottom)
  }, [])

  useEffect(() => {
    const element = content.current
    const viewportElement = viewport.current
    if (!element || !viewportElement) return
    const observer = new ResizeObserver(followContent)
    observer.observe(element)

    const cancelJump = () => {
      jumping.current = false
    }
    const handleToggle = (event: Event) => {
      const details = event.target
      if (details instanceof HTMLDetailsElement && details.open) {
        following.current = false
        window.cancelAnimationFrame(toggleFrame.current)
        toggleFrame.current = window.requestAnimationFrame(handleScroll)
      }
    }
    viewportElement.addEventListener('wheel', cancelJump, { passive: true })
    viewportElement.addEventListener('touchstart', cancelJump, { passive: true })
    viewportElement.addEventListener('toggle', handleToggle, true)

    return () => {
      observer.disconnect()
      window.cancelAnimationFrame(toggleFrame.current)
      viewportElement.removeEventListener('wheel', cancelJump)
      viewportElement.removeEventListener('touchstart', cancelJump)
      viewportElement.removeEventListener('toggle', handleToggle, true)
    }
  }, [followContent, handleScroll])

  useEffect(() => () => {
    window.cancelAnimationFrame(frame.current)
    window.cancelAnimationFrame(toggleFrame.current)
  }, [])

  return {
    viewport,
    content,
    showJump,
    pinLatest,
    jumpToLatest,
    followContent,
    handleScroll,
  }
}
