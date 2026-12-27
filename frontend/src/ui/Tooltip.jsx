import { cloneElement, useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

/** A short explanation on hover and on keyboard focus. Never the only place where information is given. */
export default function Tooltip({ label, side = 'top', children, disabled = false }) {
  const id = useId()
  const anchor = useRef(null)
  const bubble = useRef(null)
  const [open, setOpen] = useState(false)
  const [position, setPosition] = useState({ left: -9999, top: -9999 })
  const show = useCallback(() => !disabled && label && setOpen(true), [disabled, label])
  const hide = useCallback(() => setOpen(false), [])

  useLayoutEffect(() => {
    if (!open || !anchor.current || !bubble.current) return
    const a = anchor.current.getBoundingClientRect()
    const b = bubble.current.getBoundingClientRect()
    const gap = 8
    let left = side === 'right' ? a.right + gap : a.left + a.width / 2 - b.width / 2
    let top = side === 'right' ? a.top + a.height / 2 - b.height / 2 : side === 'bottom' ? a.bottom + gap : a.top - b.height - gap
    if (top < 6) top = a.bottom + gap
    left = Math.max(6, Math.min(left, window.innerWidth - b.width - 6))
    setPosition({ left, top })
  }, [open, side, label])

  useEffect(() => {
    if (!open) return undefined
    const onKey = event => event.key === 'Escape' && setOpen(false)
    window.addEventListener('keydown', onKey)
    window.addEventListener('scroll', hide, true)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', hide, true)
    }
  }, [open, hide])

  return (
    <span className="tip-anchor" ref={anchor} onPointerEnter={event => event.pointerType === 'mouse' && show()} onPointerLeave={hide} onPointerDown={hide} onFocus={event => event.target.matches(':focus-visible') && show()} onBlur={hide}>
      {cloneElement(children, { 'aria-describedby': open ? id : children.props['aria-describedby'] })}
      {open && createPortal(<span role="tooltip" id={id} ref={bubble} className="tip" style={position}>{label}</span>, document.body)}
    </span>
  )
}
