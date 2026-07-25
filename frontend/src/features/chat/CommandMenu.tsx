import { useEffect, useRef } from 'react'
import type { SlashCommand } from './commands'

export function CommandMenu({ commands, activeIndex, onSelect }: {
  commands: SlashCommand[]
  activeIndex: number
  onSelect: (command: SlashCommand) => void
}) {
  const activeOption = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    activeOption.current?.scrollIntoView({ block: 'nearest' })
  }, [activeIndex])
  if (!commands.length) return null
  return <div className="suggestion-menu command-menu" role="listbox">{commands.map((command, index) => <button ref={index === activeIndex ? activeOption : undefined} type="button" role="option" aria-selected={index === activeIndex} className={index === activeIndex ? 'active' : ''} key={command.name} onMouseDown={(event) => { event.preventDefault(); onSelect(command) }}><code>{command.usage}</code><span>{command.description}</span></button>)}</div>
}
