import { useEffect, useState } from 'react'

/** ``value`` as soon as it has not changed for a moment, for requests that follow typing. */
export function useDelayed(value, delay = 220) {
  const [delayed, setDelayed] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setDelayed(value), delay)
    return () => window.clearTimeout(timer)
  }, [value, delay])
  return delayed
}
