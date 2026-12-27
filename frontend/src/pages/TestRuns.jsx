import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import { query } from '../api/client'
import { useApi } from '../api/useApi'
import { useRunActions } from '../features/runs/actions'
import RunsTable from '../features/runs/RunsTable'
import { ActiveRunsList, useActiveRuns } from '../layout/ActiveRuns'
import { PageHeader } from '../layout/PageContext'
import { useDelayed } from '../lib/useDelayed'
import { Button, EmptyState, ErrorState, FilterChips, IconButton, LoadingBlock, Pagination, Panel, SearchInput, Select } from '../ui'

const LIMIT = 25
/** Filters of the page and the stored states they stand for. */
const STATES = [['all', 'All', ''], ['completed', 'Completed', 'completed'], ['failed', 'Failed', 'failed,error'], ['blocked', 'Blocked', 'blocked'], ['cancelled', 'Cancelled', 'cancelled']]

export default function TestRuns() {
  const [params, setParams] = useSearchParams()
  const state = params.get('status') || 'all'
  const mode = params.get('mode') || ''
  const site = params.get('site') || ''
  const [text, setText] = useState(params.get('q') || '')
  const search = useDelayed(text.trim())
  const [sort, setSort] = useState({ key: 'started_at', order: 'desc' })
  const [offset, setOffset] = useState(0)
  const { finished } = useActiveRuns()
  const actions = useRunActions()

  const filter = { q: search, mode, site }
  const status = STATES.find(([id]) => id === state)?.[2] || ''
  const runs = useApi(`/api/runs${query({ ...filter, status, sort: sort.key, order: sort.order, limit: LIMIT, offset })}`, { paged: true, keep: true })
  const { reload } = runs
  useEffect(() => { if (finished) reload() }, [finished, reload])
  const { items = [], total = 0 } = runs.data || {}
  const filtered = Boolean(search || mode || site || status)

  function set(name, value) {
    const next = new URLSearchParams(params)
    if (value && value !== 'all') next.set(name, value)
    else next.delete(name)
    setParams(next, { replace: true })
    setOffset(0)
  }
  const clear = () => { setText(''); setParams({}, { replace: true }); setOffset(0) }

  return (
    <>
      <PageHeader title="Test Runs" description="Every test that was carried out, with its result." />
      <ActiveRunsList />
      <Panel flush className="panel-list" aria-label="Stored test runs" aria-busy={runs.refreshing || undefined}>
        <div className="toolbar">
          <FilterChips label="Status" value={state} onChange={value => set('status', value)} options={STATES.map(([id, label]) => [id, label])} />
          <span className="toolbar-end">
            {site && <Button size="md" iconEnd="close" onClick={() => set('site', '')} aria-label={`Remove the filter for ${site}`}>{site}</Button>}
            <Select aria-label="Mode" value={mode} onChange={event => set('mode', event.target.value)} options={[['', 'All modes'], ['autonomous', 'Autonomous'], ['exploratory', 'Exploratory']]} />
            <SearchInput label="Search test runs" placeholder="Name, address or run ID" value={text} onChange={value => { setText(value); setOffset(0) }} />
            <IconButton label="Refresh" icon="refresh" variant="secondary" loading={runs.refreshing} onClick={runs.reload} />
          </span>
        </div>
        {runs.error && !items.length ? <ErrorState error={runs.error} onRetry={runs.reload} />
          : runs.loading ? <LoadingBlock label="Loading test runs" lines={8} />
          : items.length ? (
            <>
              <RunsTable runs={items} sort={sort} onSort={value => { setSort(value); setOffset(0) }} onOpenReport={actions.open} onDelete={async run => { if (await actions.remove(run)) runs.reload() }} />
              <Pagination offset={offset} limit={LIMIT} total={total} onChange={value => { setOffset(value); window.scrollTo(0, 0) }} noun="runs" />
            </>
          ) : filtered ? <EmptyState icon="filter" title="No run matches" action={<Button onClick={clear}>Clear filters</Button>}>Change the filter or the search text.</EmptyState>
          : <EmptyState title="No test has been run yet" action={<Button to="/new" variant="primary" icon="add">Start the first test</Button>}>Give HINSHO the address of a website. The result appears here.</EmptyState>}
      </Panel>
    </>
  )
}
