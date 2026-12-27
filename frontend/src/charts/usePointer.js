import { useState } from 'react'

/** One selected position for pointer and arrow keys alike. ``locate(x)`` turns a position in the chart into an index. */
export function usePosition(count, locate) {
  const [index, setIndex] = useState(null)
  const clamp = value => Math.max(0, Math.min(count - 1, value))
  return {
    index: index !== null && index < count ? index : null,
    handlers: {
      onPointerMove: event => {
        const box = event.currentTarget.getBoundingClientRect()
        const found = locate(event.clientX - box.left)
        setIndex(found === null ? null : clamp(found))
      },
      onPointerLeave: () => setIndex(null),
      onBlur: () => setIndex(null),
      onKeyDown: event => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key]
        if (step) setIndex(current => clamp(current === null ? (step > 0 ? 0 : count - 1) : current + step))
        else if (event.key === 'Home') setIndex(0)
        else if (event.key === 'End') setIndex(count - 1)
        else if (event.key === 'Escape') setIndex(null)
        else return
        event.preventDefault()
      },
    },
  }
}
