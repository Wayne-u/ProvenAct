import {useCallback, useEffect, useRef, useState} from 'react'
import {Box, measureElement, Text, useInput, type DOMElement} from 'ink'

import {Transcript, type TranscriptProps} from './Transcript.js'
import {inkColor} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

export function TranscriptViewport({enabled = true, alternateScroll = false, mouseScroll = false, ...props}: TranscriptProps & {
  enabled?: boolean
  alternateScroll?: boolean
  mouseScroll?: boolean
}) {
  const viewportRef = useRef<DOMElement>(null)
  const contentRef = useRef<DOMElement>(null)
  const previousHeight = useRef(0)
  const dragging = useRef(false)
  const [sizes, setSizes] = useState({viewport: 0, content: 0})
  const [scroll, setScroll] = useState(0)
  const maxScroll = Math.max(0, sizes.content - sizes.viewport)
  const maxScrollRef = useRef(maxScroll)
  maxScrollRef.current = maxScroll
  const move = useCallback((lines: number) => {
    setScroll((current) => Math.max(0, Math.min(maxScrollRef.current, current + lines)))
  }, [])

  useEffect(() => {
    if (!enabled || !viewportRef.current || !contentRef.current) return
    const viewport = measureElement(viewportRef.current).height
    const content = measureElement(contentRef.current).height
    const delta = content - previousHeight.current
    previousHeight.current = content
    setSizes((current) => current.viewport === viewport && current.content === content ? current : {viewport, content})
    setScroll((current) => current === 0 ? 0 : Math.max(0, Math.min(content - viewport, current + delta)))
  })
  useKeyInput((_input, key) => {
    const page = Math.max(3, sizes.viewport - 2)
    if (key.pageUp) move(page)
    if (key.pageDown) move(-page)
    if (alternateScroll && key.eventType === undefined && key.upArrow) move(3)
    if (alternateScroll && key.eventType === undefined && key.downArrow) move(-3)
  }, {isActive: enabled})
  useInput((input) => {
    const viewport = viewportRef.current && measureElement(viewportRef.current)
    if (!viewport) return
    for (const event of input.matchAll(/\[<(\d+);(\d+);(\d+)([Mm])/gu)) {
      const button = Number(event[1]) & 99
      if (button === 64) { move(3); continue }
      if (button === 65) { move(-3); continue }
      if (event[4] === 'm') { dragging.current = false; continue }
      const column = Number(event[2]); const row = Number(event[3]) - viewport.y - 1
      const onRail = column >= viewport.x + viewport.width
      if (button === 0 && onRail) dragging.current = true
      if ((button !== 0 && button !== 32) || (!dragging.current && !onRail)) continue
      const thumb = Math.max(1, Math.round(viewport.height * viewport.height / Math.max(viewport.height, sizes.content)))
      const track = Math.max(1, viewport.height - thumb)
      const top = Math.max(0, Math.min(track, row - Math.floor(thumb / 2)))
      setScroll(maxScroll - Math.round(top / track * maxScroll))
    }
  }, {isActive: enabled && mouseScroll})
  const top = Math.min(0, sizes.viewport - sizes.content + scroll)
  const thumbHeight = Math.max(1, Math.round(sizes.viewport * sizes.viewport / Math.max(sizes.viewport, sizes.content)))
  const thumbTop = maxScroll ? Math.round((maxScroll - scroll) / maxScroll * (sizes.viewport - thumbHeight)) : 0
  return <Box ref={viewportRef} flexGrow={1} flexShrink={1} position="relative" overflow="hidden">
    <Box ref={contentRef} position="absolute" top={top} width="100%" flexDirection="column">
      <Transcript {...props} />
    </Box>
    {scroll > 0 && <Box position="absolute" top={0} right={1}><Text inverse dimColor>滚轮/拖动/PgUp/PgDn · 历史 {scroll}/{maxScroll}</Text></Box>}
    {maxScroll > 0 && <Box position="absolute" top={0} right={0} flexDirection="column">
      {Array.from({length: sizes.viewport}, (_, row) => <Text key={row} {...inkColor(row >= thumbTop && row < thumbTop + thumbHeight ? props.theme.mode : props.theme.secondary)}>
        {row >= thumbTop && row < thumbTop + thumbHeight ? '┃' : '│'}
      </Text>)}
    </Box>}
  </Box>
}
