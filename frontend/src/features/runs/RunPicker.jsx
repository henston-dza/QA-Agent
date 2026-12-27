import { useEffect, useMemo } from 'react'
import { Link, useSearchParams } from 'react-router'
import { useApi } from '../../api/useApi'
import { PageHeader } from '../../layout/PageContext'
import { formatDateTime, formatRelative, hostOf } from '../../lib/format'
import { Button, EmptyState, ErrorState, LoadingBlock, ModeBadge, PageLink, RunStatus, Select } from '../../ui'
import { useRun } from './useRun'

const LISTED = 100

/**
 * The run a page talks about: the one in the address (``?run=``), otherwise the latest suitable one.
 * ``mode`` limits the choice to runs that recorded what the page shows.
 */
export function useChosenRun({ mode = '' } = {}) {
  const [params, setParams] = useSearchParams()
  const list = useApi(`/api/runs?limit=${LISTED}&sort=started_at&status=completed,failed,cancelled${mode ? `&mode=${mode}` : ''}`, { paged: true })
  const runs = useMemo(() => list.data?.items || [], [list.data])
  const wanted = params.get('run') || ''
  const runId = wanted || runs[0]?.run_id || ''
  const run = useRun(runId)
  const choose = id => setParams(previous => { const next = new URLSearchParams(previous); next.set('run', id); next.delete('item'); return next })
  return { runs, runId, run, choose, list, params, setParams }
}

/** Heading of a page about one run, with the choice of the run. */
export function RunScopedPage({ title, description, choice, empty, children }) {
  const { runs, runId, run, choose, list } = choice
  const record = run.data
  const entry = runs.find(candidate => candidate.run_id === runId)
  const known = Boolean(entry)
  const options = runs.map(option => [option.run_id, `${option.application_name || option.site} · ${formatRelative(option.started_at || option.created_at)}`])
  if (runId && !known) options.unshift([runId, record ? `${record.request?.application_name || hostOf(record.request?.url)} · ${runId}` : runId])

  useEffect(() => {
    if (runId && run.error?.status === 404 && known) list.reload()
  }, [runId, run.error, known, list])

  return (
    <>
      <PageHeader
        title={title}
        description={description}
        actions={options.length > 0 && <label className="run-picker"><span>Test run</span><Select value={runId} onChange={event => choose(event.target.value)} options={options} /></label>}
        meta={record && (
          <>
            <RunStatus status={record.status} />
            <ModeBadge mode={record.workflow_mode || 'exploratory'} />
            <PageLink url={record.request?.url} className="truncate">{hostOf(record.request?.url)}</PageLink>
            {entry && <span>{formatDateTime(entry.started_at || entry.created_at)}</span>}
            <Link className="link" to={`/runs/${record.run_id}`}>Complete result</Link>
          </>
        )}
      />
      {list.error && !runs.length && !runId ? <ErrorState error={list.error} onRetry={list.reload} />
        : list.loading && !runId ? <LoadingBlock label="Loading test runs" height={320} />
        : !runId ? <EmptyState icon={empty.icon} title={empty.title} action={<Button to="/new" variant="primary" icon="add">New Test</Button>}>{empty.text}</EmptyState>
        : run.error ? <ErrorState error={run.error} onRetry={run.reload} />
        : !record ? <LoadingBlock label="Loading the test run" height={320} />
        : children(record)}
    </>
  )
}
