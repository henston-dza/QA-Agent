import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router'
import { get } from '../api/client'
import { useApi } from '../api/useApi'
import { formatTimer, nameOf } from '../lib/format'
import { ACTIVITY, RUN_STATUS, STAGES } from '../lib/status'
import { Button, Icon, ModeBadge, useToast } from '../ui'

const ActiveRunsContext = createContext({ runs: [], reload: () => {}, finished: 0 })

/** Runs that are waiting or in progress, shared by the whole application. */
export const useActiveRuns = () => useContext(ActiveRunsContext)

export function ActiveRunsProvider({ children }) {
  const { data, reload } = useApi('/api/active-runs', { interval: 4000 })
  const [finished, setFinished] = useState(0)
  const known = useRef(null)
  const { pathname } = useLocation()
  const path = useRef(pathname)
  path.current = pathname
  const toast = useToast()

  // Tell the person when a run ended that they are not looking at.
  useEffect(() => {
    if (!data) return
    const current = new Map(data.map(run => [run.run_id, run]))
    const ended = [...(known.current || [])].filter(([id]) => !current.has(id))
    known.current = current
    if (!ended.length) return
    setFinished(count => count + ended.length)
    for (const [id, run] of ended) {
      if (path.current === `/runs/${id}`) continue
      get(`/api/runs/${encodeURIComponent(id)}/progress`)
        .then(progress => {
          const text = `${nameOf(run)}: test ${(RUN_STATUS[progress.status]?.label || progress.status).toLowerCase()}.`
          if (progress.status === 'completed') toast.success(text)
          else toast.info(text)
        })
        .catch(() => {}) // the run was deleted meanwhile
    }
  }, [data, toast])

  const value = useMemo(() => ({ runs: data || [], reload, finished }), [data, reload, finished])
  return <ActiveRunsContext.Provider value={value}>{children}</ActiveRunsContext.Provider>
}

export function runProgressText(run) {
  if (run.stage === 'executing' && run.scenarios_total) return `${run.scenarios_done} of ${run.scenarios_total} scenarios`
  if (run.stage === 'exploring' && run.pages_explored) return `${run.pages_explored} pages explored`
  return run.message
}

/** Runs in progress as a strip on a page. Nothing is shown while nothing runs. */
export function ActiveRunsList() {
  const { runs } = useActiveRuns()
  if (!runs.length) return null
  return (
    <section className="board active-strip" aria-label="Tests in progress">
      {runs.map(run => {
        const share = run.stage === 'executing' && run.scenarios_total ? run.scenarios_done / run.scenarios_total : null
        return (
          <Link key={run.run_id} to={`/runs/${run.run_id}`} className="active-run">
            <span className="live-dot" aria-hidden="true" />
            <span className="active-run-name"><strong className="truncate">{nameOf(run)}</strong><ModeBadge mode={run.workflow_mode} /></span>
            <span className="active-run-stage"><span>{STAGES.find(stage => stage.id === run.stage)?.label || run.message}</span><span className="muted small truncate">{ACTIVITY[run.activity] || run.current_scenario?.name || runProgressText(run)}</span></span>
            <span className={`active-run-bar ${share === null ? 'is-open' : ''}`} aria-hidden="true"><i style={share === null ? undefined : { width: `${share * 100}%` }} /></span>
            <span className="muted num">{formatTimer(run.elapsed_s)}</span>
            <Icon name="chevron-right" size={15} />
          </Link>
        )
      })}
    </section>
  )
}

/** Indicator in the top bar. Hidden while nothing runs. */
export function ActiveRunsButton() {
  const { runs } = useActiveRuns()
  const [open, setOpen] = useState(false)
  const root = useRef(null)
  const { pathname } = useLocation()

  useEffect(() => setOpen(false), [pathname])
  useEffect(() => {
    if (!open) return undefined
    const outside = event => !root.current?.contains(event.target) && setOpen(false)
    const escape = event => event.key === 'Escape' && setOpen(false)
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('keydown', escape)
    }
  }, [open])

  if (!runs.length) return null
  const waiting = runs.filter(run => run.status === 'queued').length
  const text = [runs.length > waiting && `${runs.length - waiting} running`, waiting > 0 && `${waiting} waiting`].filter(Boolean).join(', ')
  return (
    <div className="menu" ref={root}>
      <Button size="md" variant="secondary" className="active-runs" aria-label={`Tests in progress: ${text}`} aria-expanded={open} aria-haspopup="true" onClick={() => setOpen(value => !value)}>
        <span className="live-dot" aria-hidden="true" /><span className="active-runs-text num">{text}</span><span className="active-runs-count num">{runs.length}</span>
      </Button>
      {open && (
        <div className="menu-list active-list">
          {runs.map(run => (
            <Link key={run.run_id} to={`/runs/${run.run_id}`}>
              <Icon name="pulse" size={15} />
              <span className="truncate">
                <strong className="truncate">{nameOf(run)}</strong>
                <span className="muted xsmall truncate">{runProgressText(run)}</span>
              </span>
              <Icon name="chevron-right" size={14} />
            </Link>
          ))}
        </div>
      )}
    </div>
  )
}
