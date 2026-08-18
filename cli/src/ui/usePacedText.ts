import {useEffect, useRef, useState} from 'react'

const FRAME_MS = 24

function nextLength(current: string, target: string): number {
  const remaining = target.length - current.length
  const step = remaining > 128 ? Math.ceil(remaining / 10) : remaining > 48 ? 8 : remaining > 16 ? 4 : 2
  return Math.min(target.length, current.length + step)
}

export function usePacedText(text: string, active: boolean): string {
  const [shown, setShown] = useState(text)
  const shownRef = useRef(text)
  const targetRef = useRef(text)

  useEffect(() => {
    targetRef.current = text
    if (!active || !text.startsWith(shownRef.current)) {
      shownRef.current = text
      setShown(text)
    }
  }, [active, text])

  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => {
      const target = targetRef.current
      const current = shownRef.current
      if (current.length >= target.length) return
      const next = target.slice(0, nextLength(current, target))
      shownRef.current = next
      setShown(next)
    }, FRAME_MS)
    return () => clearInterval(timer)
  }, [active])

  return shown
}
