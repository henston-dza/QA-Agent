import { useEffect, useState } from 'react'
import { useApi } from '../../api/useApi'
import { runPath } from '../runs/useRun'

const POLL_MS = 1000

/** What a run is doing at this moment. Stops asking when the run has ended or does not exist. */
export function useProgress(runId) {
  const [over, setOver] = useState('')
  const progress = useApi(`${runPath(runId)}/progress`, { interval: over === runId ? 0 : POLL_MS })
  const ended = Boolean(progress.data?.finished) || progress.error?.status === 404
  useEffect(() => {
    if (ended) setOver(runId)
  }, [ended, runId])
  return progress
}
