import { useEffect, useRef, useState } from 'react'
import { Button } from './Button'
import Icon from './Icon'

/** A button that opens a list of actions. ``items``: ``[{ label, icon?, note?, onSelect, danger? }]``. */
export default function Menu({ label, icon, items, variant = 'secondary', size = 'md', disabled = false, loading = false }) {
  const [open, setOpen] = useState(false)
  const root = useRef(null)
  const trigger = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    root.current.querySelector('[role="menuitem"]')?.focus()
    const outside = event => !root.current.contains(event.target) && setOpen(false)
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])

  function onKeyDown(event) {
    if (!open) return
    const entries = [...root.current.querySelectorAll('[role="menuitem"]')]
    const index = entries.indexOf(document.activeElement)
    const move = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: entries.length - 1 }[event.key]
    if (move !== undefined) {
      event.preventDefault()
      entries[(move + entries.length) % entries.length].focus()
    } else if (event.key === 'Escape') {
      event.preventDefault()
      setOpen(false)
      trigger.current.focus()
    } else if (event.key === 'Tab') {
      setOpen(false)
    }
  }

  return (
    <div className="menu" ref={root} onKeyDown={onKeyDown}>
      <Button ref={trigger} variant={variant} size={size} icon={icon} iconEnd="chevron-down" disabled={disabled} loading={loading} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(value => !value)}>{label}</Button>
      {open && (
        <div className="menu-list" role="menu" aria-label={label}>
          {items.map(item => (
            <button key={item.label} type="button" role="menuitem" tabIndex={-1} className={item.danger ? 'is-danger' : ''} onClick={() => { setOpen(false); trigger.current.focus(); item.onSelect() }}>
              {item.icon && <Icon name={item.icon} size={15} />}
              <span>{item.label}</span>
              {item.note && <span className="menu-note">{item.note}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
