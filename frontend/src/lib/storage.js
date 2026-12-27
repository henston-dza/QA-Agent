import { useCallback, useEffect, useState } from 'react'

/** Settings of this browser. Storage may be unavailable, for example in private windows; then the default applies. */
export function readStored(name, fallback) {
  try {
    const text = window.localStorage.getItem(name)
    return text === null ? fallback : JSON.parse(text)
  } catch {
    return fallback
  }
}

export function writeStored(name, value) {
  try {
    if (value === undefined) window.localStorage.removeItem(name)
    else window.localStorage.setItem(name, JSON.stringify(value))
  } catch {
    // Nothing is lost except the convenience of remembering it.
  }
}

export function useStored(name, fallback) {
  const [value, setValue] = useState(() => readStored(name, fallback))
  const update = useCallback(next => {
    setValue(next)
    writeStored(name, next)
  }, [name])
  return [value, update]
}

/** Whether a media query applies, also after the window has changed. */
export function useMedia(query) {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches)
  useEffect(() => {
    const media = window.matchMedia(query)
    const update = () => setMatches(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [query])
  return matches
}
