import { useEffect } from 'react'
import { Link } from 'react-router'
import { query } from '../api/client'
import { useApi } from '../api/useApi'
import { BarList, ChartFrame, LineChart, Meter, StackedColumns } from '../charts'
import RunsTable from '../features/runs/RunsTable'
import { ActiveRunsList, useActiveRuns } from '../layout/ActiveRuns'
import { PageHeader } from '../layout/PageContext'
import { TAGLINE } from '../brand/Logo'
import { formatDuration, formatNumber, formatPercent, formatRelative, parseTime, plural } from '../lib/format'
import { useMedia, useStored } from '../lib/storage'
import { RUN_STATUS, SEVERITY, SEVERITY_ORDER } from '../lib/status'
import { Button, EmptyState, ErrorState, Icon, IconButton, LoadingBlock, Panel, Segmented, Severity } from '../ui'

const PERIODS = [['30', '30 days'], ['90', '90 days'], ['0', 'All time']]
const LISTED_SITES = 6
const SERIES = [
  { key: 'completed', label: 'Completed', color: 'var(--pass)' },
  { key: 'blocked', label: 'Blocked', color: 'var(--warn)' },
  { key: 'failed', label: 'Failed', color: 'var(--fail)' },
  { key: 'cancelled', label: 'Cancelled', color: 'var(--slate)' },
]

/** Names of the points in time, for the axis and for reading values. */
function pointNames(start, unit) {
  const date = parseTime(start)
  const utc = options => date.toLocaleDateString(undefined, { timeZone: 'UTC', ...options })
  if (unit === 'month') return { tick: utc({ month: 'short', year: '2-digit' }), label: utc({ month: 'long', year: 'numeric' }) }
  const day = utc({ day: 'numeric', month: 'short' })
  return unit === 'week' ? { tick: day, label: `Week from ${utc({ day: 'numeric', month: 'long', year: 'numeric' })}` } : { tick: day, label: utc({ weekday: 'long', day: 'numeric', month: 'long' }) }
}

/** Change against the period before. ``better`` says which direction is good; without it the change is neutral. */
function Change({ now, before, format = formatNumber, better }) {
  if (now === null || now === undefined || before === null || before === undefined) return null
  const difference = now - before
  if (Math.abs(difference) < 0.05) return <span className="change-note">as before</span>
  const good = better ? (difference > 0) === (better === 'up') : null
  return (
    <span className={`change-note ${good === null ? '' : good ? 'is-good' : 'is-bad'}`}>
      <Icon name={difference > 0 ? 'arrow-up' : 'arrow-down'} size={12} />
      {format(Math.abs(difference))}
      <span className="sr-only">{difference > 0 ? 'more' : 'less'} than in the period before</span>
    </span>
  )
}

function Figure({ label, value, note, change, tone, to }) {
  const content = (
    <>
      <span className="stat-label">{label}</span>
      <span className="figure-line"><span className={`stat-value ${tone ? `text-${tone}` : ''}`}>{value}</span>{change}</span>
      {note && <span className="stat-note">{note}</span>}
    </>
  )
  return to ? <Link className="stat stat-link" to={to}>{content}</Link> : <div className="stat">{content}</div>
}

function Figures({ totals, previous }) {
  const before = previous || {}
  const percent = value => `${formatNumber(Math.round(value * 10) / 10)} pts`
  const issues = totals.confirmed_defects === null
    ? { value: '–', note: 'No run in this period classified defects' }
    : { value: formatNumber(totals.confirmed_defects), note: `and ${formatNumber(totals.suspected_defects)} suspected, from ${plural(totals.runs_with_verdicts, 'autonomous run')}` }
  return (
    <div className="ledger ledger-wide">
      <Figure label="Test runs" value={formatNumber(totals.runs)} change={<Change now={totals.runs} before={before.runs} />} to="/runs" />
      <Figure label="Success rate" value={formatPercent(totals.success_rate_pct, 1)} change={<Change now={totals.success_rate_pct} before={before.success_rate_pct} format={percent} better="up" />} note="Runs that were completed" />
      <Figure label="Completed" value={formatNumber(totals.completed)} change={<Change now={totals.completed} before={before.completed} />} to="/runs?status=completed" />
      <Figure label="Failed" value={formatNumber(totals.failed)} change={<Change now={totals.failed} before={before.failed} better="down" />} note={totals.blocked ? `and ${formatNumber(totals.blocked)} blocked before testing` : ''} to="/runs?status=failed" />
      <Figure label="Confirmed defects" value={issues.value} note={issues.note} tone={totals.confirmed_defects ? 'fail' : ''} to="/bugs?classification=confirmed_defect" />
      <Figure label="Findings" value={formatNumber(totals.findings)} change={<Change now={totals.findings} before={before.findings} />} note="Reported by all runs" to="/bugs" />
      <Figure label="Websites tested" value={formatNumber(totals.websites)} change={<Change now={totals.websites} before={before.websites} />} note={`${plural(totals.pages, 'page')} visited`} />
      <Figure label="Page coverage" value={formatPercent(totals.average_page_coverage_pct, 1)} change={<Change now={totals.average_page_coverage_pct} before={before.average_page_coverage_pct} format={percent} better="up" />} note={`Average of ${plural(totals.runs_with_coverage, 'run')} that measured it`} />
    </div>
  )
}

function History({ trend, busy }) {
  const data = trend.points.map(point => ({ key: point.start, ...pointNames(point.start, trend.unit), values: point }))
  const used = SERIES.filter(series => trend.points.some(point => point[series.key]))
  const sum = key => trend.points.reduce((total, point) => total + point[key], 0)
  return (
    <ChartFrame
      title="Execution history"
      description={`Test runs per ${trend.unit}, by how they ended`}
      busy={busy}
      className="span-main"
      legend={used.map(series => ({ label: series.label, color: series.color, value: formatNumber(sum(series.key)) }))}
      table={{ columns: [trend.unit[0].toUpperCase() + trend.unit.slice(1), ...SERIES.map(series => series.label)], rows: [...data].reverse().map(entry => [entry.label, ...SERIES.map(series => entry.values[series.key])]) }}
    >
      <StackedColumns data={data} series={used} height={312} label={`Test runs per ${trend.unit}`} />
    </ChartFrame>
  )
}

/** ``rows``: length of the list beside it, so that both parts of the board end together. */
function Duration({ trend, totals, rows, busy }) {
  const beside = useMedia('(min-width: 1025px)')
  const data = trend.points.map(point => ({ key: point.start, ...pointNames(point.start, trend.unit), value: point.average_duration_s }))
  const known = data.filter(point => point.value !== null)
  return (
    <ChartFrame
      title="Average duration"
      description={totals.average_duration_s ? `${formatDuration(totals.average_duration_s)} on average, only completed runs` : 'Only completed runs count'}
      busy={busy}
      table={{ columns: ['From', 'Average duration'], rows: [...known].reverse().map(point => [point.label, formatDuration(point.value)]) }}
    >
      {known.length ? <LineChart data={data} format={formatDuration} height={beside ? Math.max(188, rows * 55 - 8) : 188} name="Average duration" label="Average duration of a run" /> : <p className="secondary">No completed run in this period.</p>}
    </ChartFrame>
  )
}

function SeverityChart({ severities, busy }) {
  const total = Object.values(severities).reduce((sum, count) => sum + count, 0)
  const levels = SEVERITY_ORDER.filter(name => name in severities || name !== 'informational')
  const color = { critical: 'var(--fail)', high: 'var(--serious)', medium: 'var(--warn)', low: 'var(--slate)', informational: 'var(--line-strong)' }
  return (
    <ChartFrame title="Findings by severity" description={`${formatNumber(total)} reported in this period`} busy={busy} table={{ columns: ['Severity', 'Findings'], rows: levels.map(name => [SEVERITY[name].label, formatNumber(severities[name] || 0)]) }}>
      {total ? <BarList label="Findings by severity" rows={levels.map(name => ({ key: name, label: <Severity value={name} />, value: severities[name] || 0, color: color[name], to: `/bugs?severity=${name}` }))} /> : <p className="secondary">Nothing was reported in this period.</p>}
    </ChartFrame>
  )
}

/** Not every kind of run measures these two, so there may be nothing to say. */
function Shares({ totals }) {
  const { recoveries, average_accessibility_score: score, runs_with_accessibility: scored } = totals
  const attempted = recoveries?.attempted || 0
  return (
    <section className="region shares" aria-label="Recovery and accessibility">
      <Meter
        label="Failed steps recovered"
        value={attempted ? (recoveries.succeeded / attempted) * 100 : null}
        note={attempted ? `${formatNumber(recoveries.succeeded)} of ${plural(attempted, 'attempt')} reached the objective` : recoveries ? 'No recovery was carried out' : 'Only autonomous runs recover'}
      />
      <Meter label="Accessibility score" value={score} format={value => `${Math.round(value)} of 100`} note={scored ? `Average of ${plural(scored, 'run')} that measured it` : 'No run in this period measured it'} />
    </section>
  )
}

function Websites({ websites, busy }) {
  const shown = websites.slice(0, LISTED_SITES)
  return (
    <ChartFrame title="Website activity" description={websites.length > shown.length ? `The ${shown.length} most tested of ${websites.length}` : 'Test runs per website'} busy={busy} table={{ columns: ['Website', 'Runs', 'Findings in the last run', 'Page coverage'], rows: websites.map(site => [site.site, formatNumber(site.runs), formatNumber(site.last_findings), formatPercent(site.page_coverage_pct, 1)]) }}>
      <BarList
        label="Test runs per website"
        rows={shown.map(site => ({ key: site.site, label: site.site, value: site.runs, to: `/runs${query({ site: site.site })}`, note: `Last: ${(RUN_STATUS[site.last_status]?.label || site.last_status).toLowerCase()}, ${formatRelative(site.last_run_at)}` }))}
      />
    </ChartFrame>
  )
}

function Welcome() {
  return (
    <EmptyState title={TAGLINE} action={<Button to="/new" variant="primary" size="lg" icon="add">Start the first test</Button>}>
      Enter the address of a website. HINSHO explores it, works out what it can do, tests it step by step and shows you the evidence. This page fills with the results.
    </EmptyState>
  )
}

export default function Overview() {
  const [period, setPeriod] = useStored('hinsho.period', '30')
  const days = PERIODS.some(([id]) => id === period) ? period : '30'
  const insights = useApi(`/api/insights?days=${days}`, { keep: true })
  const recent = useApi('/api/runs?limit=6&sort=started_at', { paged: true, keep: true })
  const { finished } = useActiveRuns()
  const { reload: reloadInsights } = insights
  const { reload: reloadRecent } = recent
  useEffect(() => {
    if (!finished) return
    reloadInsights()
    reloadRecent()
  }, [finished, reloadInsights, reloadRecent])

  const { data } = insights
  const busy = insights.refreshing
  const header = (
    <PageHeader
      title="Overview"
      description={data?.stored_runs ? `State of ${plural(data.totals.websites, 'website')}, updated ${formatRelative(data.generated_at)}` : 'What was tested, and what it showed'}
      actions={data?.stored_runs > 0 && (
        <>
          <Segmented label="Period" value={days} onChange={setPeriod} options={PERIODS} />
          <IconButton label="Refresh" icon="refresh" variant="secondary" loading={busy || recent.refreshing} onClick={() => { reloadInsights(); reloadRecent() }} />
        </>
      )}
    />
  )
  if (insights.loading) return <>{header}<div className="stack-loose"><LoadingBlock label="Loading figures" height={150} /><LoadingBlock label="Loading charts" height={320} /></div></>
  if (insights.error && !data) return <>{header}<ErrorState error={insights.error} onRetry={reloadInsights} /></>
  if (!data.stored_runs) return <>{header}<ActiveRunsList /><Panel><Welcome /></Panel></>

  return (
    <>
      {header}
      <ActiveRunsList />
      {data.totals.runs === 0 ? (
        <Panel><EmptyState icon="clock" title="No test in this period" action={<Button onClick={() => setPeriod('0')}>Show all time</Button>}>{plural(data.stored_runs, 'older run')} {data.stored_runs === 1 ? 'is' : 'are'} stored.</EmptyState></Panel>
      ) : (
        <>
          <section className="board" aria-label="Key figures" aria-busy={busy || undefined}><Figures totals={data.totals} previous={data.previous} /></section>
          <div className="board board-charts">
            <History trend={data.trend} busy={busy} />
            <div className="side-regions">
              <SeverityChart severities={data.severities} busy={busy} />
              <Shares totals={data.totals} />
            </div>
          </div>
          <div className="board board-half">
            <Duration trend={data.trend} totals={data.totals} rows={Math.min(data.websites.length, LISTED_SITES)} busy={busy} />
            <Websites websites={data.websites} busy={busy} />
          </div>
        </>
      )}
      <Panel title="Recent runs" flush actions={<Button variant="ghost" size="sm" iconEnd="arrow-right" to="/runs">All test runs</Button>}>
        {recent.error && !recent.data ? <ErrorState compact error={recent.error} onRetry={reloadRecent} /> : recent.loading ? <LoadingBlock label="Loading recent runs" lines={6} /> : <RunsTable runs={recent.data.items} compact caption="The latest test runs" />}
      </Panel>
    </>
  )
}
