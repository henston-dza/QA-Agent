import { useCallback, useEffect, useState } from 'react'
import { get, getApiKey, getPage, request } from './client'

const EMPTY = { data: undefined, error: null, path: null, loading: false }

/**
 * Load ``path`` and keep it up to date.
 *
 * While something is loaded again, the previous data stays in place (``refreshing``), so nothing
 * jumps or flashes. Data of another address is dropped unless ``keep`` is set, as in lists where
 * only the filter changes; ``stale`` says that the answer to the present address is still to come.
 * ``interval`` repeats the request while the browser tab is visible.
 */
export function useApi(path, { enabled = true, interval = 0, paged = false, keep = false } = {}) {
  const [state, setState] = useState(EMPTY)
  const [attempt, setAttempt] = useState(0)
  const active = Boolean(enabled && path)

  useEffect(() => {
    if (!active) return undefined
    const abort = new AbortController()
    let timer = 0
    setState(previous => ({ ...previous, loading: true, data: keep || previous.path === path ? previous.data : undefined, error: previous.path === path ? previous.error : null }))
    async function load() {
      if (interval && document.hidden) {
        timer = window.setTimeout(load, interval)
        return
      }
      try {
        const data = await (paged ? getPage : get)(path, { signal: abort.signal })
        if (!abort.signal.aborted) setState({ data, error: null, path, loading: false })
      } catch (error) {
        if (abort.signal.aborted) return
        setState(previous => ({ data: previous.path === path || keep ? previous.data : undefined, error, path, loading: false }))
      }
      if (interval && !abort.signal.aborted) timer = window.setTimeout(load, interval)
    }
    load()
    return () => {
      abort.abort()
      window.clearTimeout(timer)
    }
  }, [path, active, interval, paged, keep, attempt])

  const reload = useCallback(() => setAttempt(value => value + 1), [])
  // Before the first answer there is nothing to keep: that is loading, not an empty result.
  const current = active && (state.path === path || (keep && state.path !== null)) ? state : { ...EMPTY, loading: active }
  return { data: current.data, error: current.error, loading: current.loading && current.data === undefined, refreshing: current.loading && current.data !== undefined, stale: active && state.path !== path, reload }
}

/** The address of a stored file for ``<img>``: direct, or fetched first when the server needs the API key. */
export function useFile(url) {
  const [state, setState] = useState({ url: '', source: '', failed: false })
  const direct = !getApiKey() || !url?.startsWith('/api/')

  useEffect(() => {
    if (direct || !url) return undefined
    let source = ''
    const abort = new AbortController()
    request(url, { signal: abort.signal })
      .then(response => response.blob())
      .then(blob => {
        source = URL.createObjectURL(blob)
        if (abort.signal.aborted) URL.revokeObjectURL(source)
        else setState({ url, source, failed: false })
      })
      .catch(() => !abort.signal.aborted && setState({ url, source: '', failed: true }))
    return () => {
      abort.abort()
      if (source) URL.revokeObjectURL(source)
    }
  }, [url, direct])

  if (direct) return { source: url || '', failed: false }
  return state.url === url ? { source: state.source, failed: state.failed } : { source: '', failed: false }
}
