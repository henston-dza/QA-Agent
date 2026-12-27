import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import { query } from '../api/client'
import { useApi } from '../api/useApi'
import DefectDialog from '../features/defects/DefectDialog'
import { useActiveRuns } from '../layout/ActiveRuns'
import { PageHeader } from '../layout/PageContext'
import { formatDateTime, formatRelative, humanize, pathOf, plural } from '../lib/format'
import { CLASSIFICATION, SEVERITY, SEVERITY_ORDER } from '../lib/status'
import { useDelayed } from '../lib/useDelayed'
import { Button, ClassificationBadge, EmptyState, ErrorState, FilterChips, IconButton, LoadingBlock, Pagination, Panel, SearchInput, Select, Severity, Table, Tooltip } from '../ui'

const LIMIT = 25
const KINDS = Object.keys(CLASSIFICATION)
/** Kinds that are shown even when there are none, because "none" is an answer. */
const ALWAYS = ['confirmed_defect', 'suspected_defect']

function columns(open) {
  return [
    {
      key: 'title', label: 'Defect', className: 'cell-main',
      render: row => (
        <>
          <button type="button" className="row-link text-button" onClick={() => open(row)}>{row.title}</button>
          <span className="cell-note truncate">{humanize(row.category)} · {row.site}{pathOf(row.url)}</span>
        </>
      ),
    },
    { key: 'classification', label: 'Certainty', render: row => <ClassificationBadge value={row.classification} /> },
    { key: 'severity', label: 'Severity', render: row => <Severity value={row.severity} /> },
    { key: 'scenario', label: 'Scenario', className: 'cell-text', render: row => row.scenario || <span className="muted">Standard check</span> },
    { key: 'evidence', label: 'Evidence', align: 'right', from: 1060, render: row => row.evidence_count || <span className="muted">None</span> },
    {
      key: 'state', label: 'Latest run', className: 'nowrap', render: row => (
        <span>{row.in_latest_run ? 'Seen' : <span className="muted">Not seen</span>}<span className="cell-note">found in {plural(row.occurrences, 'run')}</span></span>
      ),
    },
    { key: 'seen', label: 'Detected', align: 'right', render: row => <Tooltip label={formatDateTime(row.detected_at)}><span className="nowrap">{formatRelative(row.detected_at)}</span></Tooltip> },
  ]
}

/** Problems of all websites. The same problem of several runs is one entry. */
export default function Bugs() {
  const [params, setParams] = useSearchParams()
  const kind = params.get('classification') || 'all'
  const severity = params.get('severity') || ''
  const state = params.get('state') || ''
  const site = params.get('site') || ''
  const [text, setText] = useState(params.get('q') || '')
  const search = useDelayed(text.trim())
  const [offset, setOffset] = useState(0)
  const { finished } = useActiveRuns()
  const list = useApi(`/api/defects${query({ q: search, classification: kind, severity, state, site, limit: LIMIT, offset })}`, { keep: true })
  const { reload } = list
  useEffect(() => { if (finished) reload() }, [finished, reload])

  const { items = [], total = 0, counts = {} } = list.data || {}
  // Before the first answer nothing is known, which is not the same as zero.
  const amount = value => (list.data ? value || 0 : undefined)
  const withAmount = (label, value) => (list.data ? `${label} (${value || 0})` : label)
  const kinds = counts.classification || {}
  const severities = counts.severity || {}
  const filtered = Boolean(search || kind !== 'all' || severity || state || site)
  const [runId, defectId] = (params.get('defect') || '').split('~')

  function set(changes, keepPage = false) {
    const next = new URLSearchParams(params)
    for (const [name, value] of Object.entries(changes)) {
      if (value && value !== 'all') next.set(name, value)
      else next.delete(name)
    }
    setParams(next, { replace: true })
    if (!keepPage) setOffset(0)
  }
  const clear = () => { setText(''); setParams({}, { replace: true }); setOffset(0) }

  return (
    <>
      <PageHeader title="Bugs" description="Problems found on all websites, each listed once. Only confirmed defects were observed again when they were repeated." />
      <Panel flush className="panel-list" aria-label="Defects and findings" aria-busy={list.refreshing || undefined}>
        <div className="toolbar">
          <FilterChips
            label="Certainty"
            value={kind}
            onChange={value => set({ classification: value })}
            options={[['all', 'All', amount(Object.values(kinds).reduce((sum, count) => sum + count, 0))], ...KINDS.filter(name => kinds[name] || ALWAYS.includes(name) || kind === name).map(name => [name, CLASSIFICATION[name].short, amount(kinds[name])])]}
          />
          <span className="toolbar-end">
            {site && <Button iconEnd="close" onClick={() => set({ site: '' })} aria-label={`Remove the filter for ${site}`}>{site}</Button>}
            <Select aria-label="Severity" value={severity} onChange={event => set({ severity: event.target.value })} options={[['', 'All severities'], ...SEVERITY_ORDER.map(name => [name, withAmount(SEVERITY[name].label, severities[name])])]} />
            <Select aria-label="Latest run" value={state} onChange={event => set({ state: event.target.value })} options={[['', 'Any run'], ['current', withAmount('In the latest run', counts.state?.current)], ['gone', withAmount('Not in the latest run', counts.state?.gone)]]} />
            <SearchInput label="Search defects" placeholder="Title, address or scenario" value={text} onChange={value => { setText(value); setOffset(0) }} />
            <IconButton label="Refresh" icon="refresh" variant="secondary" loading={list.refreshing} onClick={reload} />
          </span>
        </div>
        {list.error && !list.data ? <ErrorState error={list.error} onRetry={reload} />
          : list.loading ? <LoadingBlock label="Loading defects" lines={8} />
          : items.length ? (
            <>
              <Table caption="Defects and findings" columns={columns(row => set({ defect: `${row.run_id}~${row.defect_id}` }, true))} rows={items} rowKey={row => row.key} records={860} />
              <Pagination offset={offset} limit={LIMIT} total={total} onChange={value => { setOffset(value); window.scrollTo(0, 0) }} noun="entries" />
            </>
          ) : filtered ? <EmptyState icon="filter" title="Nothing matches" action={<Button onClick={clear}>Clear filters</Button>}>Change the filter or the search text.</EmptyState>
          : <EmptyState icon="check-circle" title="No defects recorded" action={<Button to="/new" variant="primary" icon="add">New Test</Button>}>What the tests find appears here, with the evidence for it.</EmptyState>}
      </Panel>
      <DefectDialog runId={runId} defectId={defectId} entry={items.find(item => item.run_id === runId && item.defect_id === defectId)} onClose={() => set({ defect: '' }, true)} />
    </>
  )
}
