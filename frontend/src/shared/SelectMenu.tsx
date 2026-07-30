import { Check, ChevronDown, type LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

export interface SelectMenuOption<T extends string = string> {
  value: T
  label: string
  description?: string
  icon?: LucideIcon
}

export function SelectMenu<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  active = false,
  placement = 'below',
  className = '',
  showChevron = true,
  showTriggerIcon = false,
}: {
  label: string
  value: T
  options: SelectMenuOption<T>[]
  onChange: (value: T) => void
  disabled?: boolean
  active?: boolean
  placement?: 'above' | 'below'
  className?: string
  showChevron?: boolean
  showTriggerIcon?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)
  const root = useRef<HTMLDivElement>(null)
  const optionRefs = useRef<(HTMLButtonElement | null)[]>([])
  const selectedIndex = Math.max(0, options.findIndex((option) => option.value === value))
  const selected = options[selectedIndex]
  const SelectedIcon = selected?.icon

  useEffect(() => {
    if (!open) return
    const closeOutside = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', closeOutside)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOutside)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    setActiveIndex(selectedIndex)
  }, [open, selectedIndex])

  useEffect(() => {
    if (open) optionRefs.current[activeIndex]?.scrollIntoView({ block: 'nearest' })
  }, [activeIndex, open])

  const choose = (index: number) => {
    const option = options[index]
    if (!option) return
    onChange(option.value)
    setOpen(false)
  }
  const onTriggerKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (!options.length || !['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(event.key)) return
    event.preventDefault()
    if (!open) {
      setOpen(true)
      return
    }
    if (event.key === 'Enter' || event.key === ' ') {
      choose(activeIndex)
      return
    }
    const direction = event.key === 'ArrowDown' ? 1 : -1
    setActiveIndex((index) => (index + direction + options.length) % options.length)
  }

  return (
    <div ref={root} className={`select-menu ${className}${active ? ' active' : ''}${open ? ' open' : ''}`} data-placement={placement} data-value={value}>
      <button
        type="button"
        className={`select-menu-trigger${showTriggerIcon ? ' with-icon' : ''}${showChevron ? '' : ' no-chevron'}`}
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
        onKeyDown={onTriggerKeyDown}
        disabled={disabled || !options.length}
      >
        {showTriggerIcon && SelectedIcon && <SelectedIcon className="select-menu-trigger-icon" size={15} />}
        <span title={selected?.label}>{selected?.label || '未选择'}</span>
        {showChevron && <ChevronDown className="select-menu-chevron" size={14} />}
      </button>
      {open && (
        <div className="select-menu-popover" role="listbox" aria-label={`${label}选项`}>
          {options.map((option, index) => {
            const Icon = option.icon
            return (
              <button
                ref={(element) => { optionRefs.current[index] = element }}
                type="button"
                role="option"
                aria-selected={option.value === value}
                className={`select-menu-option${option.description ? ' detailed' : ''}${Icon ? ' has-icon' : ''}${index === activeIndex ? ' focused' : ''}`}
                key={option.value}
                onMouseEnter={() => setActiveIndex(index)}
                onClick={() => choose(index)}
              >
                {Icon && <Icon className="select-menu-option-icon" size={17} />}
                <span className="select-menu-option-copy">
                  <strong>{option.label}</strong>
                  {option.description && <small>{option.description}</small>}
                </span>
                {option.value === value && <Check className="select-menu-option-check" size={17} />}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}
