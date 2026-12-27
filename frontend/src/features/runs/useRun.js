import { useEffect } from 'react'
import { query } from '../../api/client'
import { useApi } from '../../api/useApi'

/** Finished runs do not change, so the last ones are kept while the person moves between pages. */
const cache = new Map()
const MAX_KEPT = 4

export const runPath = runId => `/api/runs/${encodeURIComponent(runId)}`

export function forgetRuns() {
  cache.clear()
}

/** The complete record of a finished run. */
export function useRun(runId, { enabled = true } = {}) {
  const path = runId ? runPath(runId) : ''
  const kept = cache.get(path)
  const loaded = useApi(path, { enabled: enabled && !kept })
  useEffect(() => {
    if (!loaded.data || loaded.data.run_id !== runId) return
    cache.set(path, loaded.data)
    if (cache.size > MAX_KEPT) cache.delete(cache.keys().next().value)
  }, [loaded.data, path, runId])
  return kept ? { data: kept, error: null, loading: false, refreshing: false, reload: loaded.reload } : loaded
}

/** The entry of a run in the list of runs. It knows when the run started, the record does not. */
export function useRunEntry(runId) {
  const { data } = useApi(runId ? `/api/runs${query({ limit: 1, q: runId })}` : '', { paged: true })
  const entry = data?.items?.[0]
  return entry?.run_id === runId ? entry : null
}

/** The record of the site test, which autonomous runs of the current engine store. */
export const siteTestOf = run => run?.adaptive_telemetry?.site_test || null
