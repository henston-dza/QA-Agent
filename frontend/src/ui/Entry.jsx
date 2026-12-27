import { useEffect, useRef, useState } from 'react'
import Icon from './Icon'

/**
 * One line of a list that opens to its details. The details are only built while they are open,
 * so long lists stay fast. ``selected`` opens the entry and brings it into view, for links to it.
 */
export default function Entry({ id, title, badges, meta, side, selected = false, children }) {
  const [open, setOpen] = useState(selected)
  const ref = useRef(null)
  useEffect(() => {
    if (!selected) return
    setOpen(true)
    ref.current.scrollIntoView({ block: 'start' })
  }, [selected])

  return (
    <details ref={ref} id={id} className="entry" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>
        <Icon name="chevron-right" size={14} />
        <span className="entry-main">
          <span className="entry-title">{title}</span>
          {meta && <span className="entry-meta">{meta}</span>}
        </span>
        <span className="entry-side">{side}{badges}</span>
      </summary>
      {open && <div className="entry-body">{children}</div>}
    </details>
  )
}
