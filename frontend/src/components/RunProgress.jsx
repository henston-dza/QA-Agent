import { useEffect, useRef, useState } from 'react'

const STAGES = [
  ['preparing', 'Prepare'], ['exploring', 'Explore'], ['generating', 'Plan'], ['executing', 'Test'], ['verifying', 'Verify'], ['reporting', 'Report'],
]
const POLL_MS = 1500

/** Live view of a run in progress. Calls onFinished once the backend has stored the result. */
export default function RunProgress({ runId, initial, onFinished }) {
  const [progress, setProgress] = useState(initial)
  const [error, setError] = useState('')
  const [cancelling, setCancelling] = useState(false)
  const finished = useRef(onFinished)
  finished.current = onFinished

  useEffect(() => {
    let stopped = false
    let timer
    const poll = async () => {
      try {
        const response = await fetch(`/api/runs/${runId}/progress`)
        if (!response.ok) throw new Error(`The server answered HTTP ${response.status}`)
        const next = await response.json()
        if (stopped) return
        setProgress(next)
        setError('')
        if (next.finished) {
          finished.current(next)
          return
        }
      } catch (problem) {
        if (stopped) return
        setError(`Progress is not available: ${problem.message}. Trying again…`)
      }
      timer = setTimeout(poll, POLL_MS)
    }
    timer = setTimeout(poll, POLL_MS)
    return () => { stopped = true; clearTimeout(timer) }
  }, [runId])

  const cancel = async () => {
    setCancelling(true)
    try {
      const response = await fetch(`/api/runs/${runId}/cancel`, { method: 'POST' })
      if (!response.ok && response.status !== 409) throw new Error(`The server answered HTTP ${response.status}`)
    } catch (problem) {
      setError(`The run could not be cancelled: ${problem.message}`)
      setCancelling(false)
    }
  }

  const current = STAGES.findIndex(([id]) => id === progress.stage)
  const { scenarios_total: total = 0, scenarios_done: done = 0, outcomes = {} } = progress
  const stopping = cancelling || progress.cancel_requested

  return (
    <section className="panel" aria-label="Run progress">
      <div className="panel-head">
        <div>
          <h2>{progress.status === 'queued' ? 'Waiting for a free slot' : 'Test in progress'}</h2>
          <p className="text-muted">{progress.url} · {Math.round(progress.elapsed_s || 0)} s</p>
        </div>
        <button type="button" className="btn btn-ghost" onClick={cancel} disabled={stopping}>{stopping ? 'Stopping…' : 'Cancel run'}</button>
      </div>

      <ol className="stage-list">
        {STAGES.map(([id, label], index) => (
          <li key={id} className={index < current ? 'done' : index === current ? 'current' : ''} aria-current={index === current ? 'step' : undefined}>{label}</li>
        ))}
      </ol>

      <p role="status" className="progress-message">{progress.message}</p>
      {total > 0 && <progress value={done} max={total} aria-label="Scenarios completed" />}
      {error && <p className="notice notice-warning">{error}</p>}

      <dl className="fact-row">
        <div><dt>Pages found</dt><dd>{progress.pages_explored || 0}</dd></div>
        <div><dt>{progress.workflow_mode === 'autonomous' ? 'Scenarios' : 'Tests'}</dt><dd>{progress.workflow_mode === 'autonomous' ? `${done} / ${total}` : total}</dd></div>
        {['passed', 'failed', 'blocked', 'inconclusive'].map(name => outcomes[name] > 0 && <div key={name}><dt>{name}</dt><dd>{outcomes[name]}</dd></div>)}
        <div><dt>Recoveries</dt><dd>{progress.recoveries || 0}</dd></div>
        <div><dt>{progress.workflow_mode === 'autonomous' ? 'Defects' : 'Findings'}</dt><dd>{progress.defects || 0}</dd></div>
      </dl>

      <details open>
        <summary>Activity</summary>
        <ul className="activity-log">
          {[...(progress.events || [])].reverse().map((event, index) => (
            <li key={`${event.time}-${index}`}><time>{new Date(event.time).toLocaleTimeString()}</time> {event.message}</li>
          ))}
        </ul>
      </details>
    </section>
  )
}
