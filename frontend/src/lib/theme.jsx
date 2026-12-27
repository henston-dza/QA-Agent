import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'

const ThemeContext = createContext(null)
const CHOICES = ['dark', 'light', 'system']
const systemPrefersLight = () => window.matchMedia('(prefers-color-scheme: light)').matches

/** Stored as plain text, because index.html reads it before the application starts. */
function storedChoice() {
  try {
    const stored = window.localStorage.getItem('theme')
    return CHOICES.includes(stored) ? stored : 'dark'
  } catch {
    return 'dark'
  }
}

/** ``choice`` is ``dark``, ``light`` or ``system``; ``theme`` is what is shown. index.html applies it before the first paint. */
export function ThemeProvider({ children }) {
  const [choice, setChoice] = useState(storedChoice)
  const [systemLight, setSystemLight] = useState(systemPrefersLight)
  const theme = choice === 'system' ? (systemLight ? 'light' : 'dark') : choice

  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: light)')
    const update = () => setSystemLight(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme)
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'light' ? '#fafafa' : '#0e1012')
  }, [theme])

  const choose = useCallback(value => {
    try {
      window.localStorage.setItem('theme', value)
    } catch {
      // The choice then lasts until the page is closed.
    }
    setChoice(value)
  }, [])
  const value = useMemo(() => ({ theme, choice, choose, toggle: () => choose(theme === 'light' ? 'dark' : 'light') }), [theme, choice, choose])
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}

export const useTheme = () => useContext(ThemeContext)
