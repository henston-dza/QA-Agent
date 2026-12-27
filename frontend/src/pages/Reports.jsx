import { query } from '../api/client'
import { useApi } from '../api/useApi'
import { BarList, ChartFrame, OUTCOME_COLOR, StackedColumns } from '../charts'
import { useRunActions } from '../features/runs/actions'
import Comparison from '../features/runs/Comparison'
import { EXPORTS } from '../features/runs/exports'
import { CoverageMeters } from '../features/runs/RunOverview'
import { RunScopedPage, useChosenRun } from '../features/runs/RunPicker'
import { siteTestOf } from '../features/runs/useRun'
import { formatDate, formatDateTime, formatDuration, formatNumber, formatPercent, humanize, plural } from '../lib/format'
import { OUTCOME, OUTCOME_ORDER, recoveryNote, SEVERITY, SEVERITY_ORDER } from '../lib/status'
import { Button, ErrorState, Icon, IconButton, LoadingBlock, Panel, Severity, Stat } from '../ui'

const EMPTY = { icon: 'reports', title: 'No report yet', text: 'Every finished test creates a report with its evidence. Start one to see it here.' }
const SEVERITY_COLOR = { critical: 'var(--fail)', high: 'var(--serious)', medium: 'var(--warn)', low: 'var(--slate)', informational: 'var(--line-strong)' }
const count = (entries, value) => entries.reduce((result, entry) => ({ ...result, [value(entry)]: (result[value(entry)] || 0) + 1 }), {})
const lower = value => String(value || '').toLowerCase()

/** The same figures for both kinds of runs. */
function summarise(run) {
  const data = siteTestOf(run)
  const problems = data ? data.defects : run.findings || []
  const results = data ? data.scenarios.map(scenario => scenario.outcome) : (run.test_cases || []).map(test => test.status)
  const pictures = new Set([
    ...(run.pages || []).flatMap(page => [page.screenshot, page.dark_screenshot]),
    ...(data ? [...data.scenarios, ...data.defects].map(entry => entry.screenshot) : problems.flatMap(finding => (finding.evidence || []).filter(entry => entry.kind === 'screenshot').map(entry => entry.path))),
  ].filter(Boolean))
  return { data, problems, results, outcomes: count(results, value => value), severities: count(problems, entry => lower(entry.severity)), pictures: pictures.size }
}

function Files({ run }) {
  const actions = useRunActions()
  return (
    <Panel title="Files" description="Created from the stored run whenever you need them." className="report-files">
      <Button variant="primary" size="lg" icon="external" className="btn-block" onClick={() => actions.open(run.run_id)}>Open report</Button>
      <ul className="file-list">
        {EXPORTS.map(entry => (
          <li key={entry.format}>
            <Icon name={entry.icon} size={18} />
            <span><strong>{entry.label}</strong><span className="muted small">{entry.text}</span></span>
            <IconButton label={`Download ${entry.label}`} icon="download" onClick={() => actions.save(run.run_id, entry)} />
          </li>
        ))}
      </ul>
    </Panel>
  )
}

/** Findings of the latest runs of one website in one mode, oldest first. */
function Trend({ run, site }) {
  const autonomous = run.workflow_mode === 'autonomous'
  const { data, error, loading, reload } = useApi(`/api/runs${query({ limit: 12, sort: 'started_at', site, mode: run.workflow_mode || 'exploratory', status: 'completed,failed' })}`, { paged: true })
  if (loading) return <LoadingBlock label="Loading earlier runs" height={240} />
  if (error) return <Panel><ErrorState compact error={error} onRetry={reload} title="Earlier runs could not be loaded" /></Panel>
  const runs = [...(data?.items || [])].reverse()
  if (runs.length < 2) return null
  const classified = autonomous && runs.every(entry => entry.confirmed_defects !== null)
  const series = classified
    ? [{ key: 'confirmed_defects', label: 'Confirmed defects', color: 'var(--fail)' }, { key: 'suspected_defects', label: 'Suspected defects', color: 'var(--warn)' }]
    : [{ key: 'findings_count', label: 'Findings', color: 'var(--accent-mark)' }]
  return (
    <ChartFrame
      title={`The latest ${runs.length} runs of ${site}`}
      description={classified ? 'Defects in each run, oldest first' : 'Findings in each run, oldest first'}
      legend={series.length > 1 ? series.map(({ label, color }) => ({ label, color })) : undefined}
      table={{
        columns: ['Run', ...series.map(entry => entry.label), 'Duration', 'Pages', 'Page coverage'],
        rows: [...runs].reverse().map(entry => [formatDateTime(entry.started_at || entry.created_at), ...series.map(({ key }) => formatNumber(entry[key])), formatDuration(entry.duration_s), formatNumber(entry.pages_count), formatPercent(entry.page_coverage_pct, 1)]),
      }}
    >
      <StackedColumns height={200} series={series} label="Findings per run" nothing="Nothing found" data={runs.map(entry => ({ key: entry.run_id, label: formatDateTime(entry.started_at || entry.created_at), tick: formatDate(entry.started_at || entry.created_at).replace(/,? \d{4}$/, ''), values: entry }))} />
    </ChartFrame>
  )
}

function Report({ run }) {
  const { data, problems, results, outcomes, severities, pictures } = summarise(run)
  const noun = data ? 'scenario' : 'test'
  const confirmed = data?.defects.filter(defect => defect.classification === 'confirmed_defect').length
  const recovery = data?.recovery
  const order = [...OUTCOME_ORDER, ...Object.keys(outcomes).filter(name => !OUTCOME_ORDER.includes(name))].filter(name => outcomes[name])
  const duration = run.metrics?.run_duration_s
  return (
    <div className="report-layout">
      <div className="stack-loose">
        <section className="board" aria-label="Summary">
          <div className="region"><p className="lead">{data ? data.summary : `${plural((run.pages || []).length, 'page')} visited, ${outcomes.passed || 0} of ${plural(results.length, 'test')} passed, ${plural(problems.length, 'finding')} reported.`}</p></div>
          <div className="ledger ledger-wide ledger-four">
            <Stat label="Duration" value={formatDuration(duration > 0 ? duration : null)} />
            <Stat label="Pages" value={formatNumber((run.pages || []).length)} />
            <Stat label={data ? 'Scenarios passed' : 'Tests passed'} value={`${outcomes.passed || 0} / ${results.length}`} />
            {data ? <Stat label="Defects" value={`${confirmed} / ${data.defects.length}`} note="confirmed / all" tone={confirmed ? 'fail' : ''} /> : <Stat label="Findings" value={formatNumber(problems.length)} note="unverified" />}
            {recovery ? <Stat label="Recoveries" value={recovery.attempted ? `${recovery.recovered} / ${recovery.attempted}` : '0'} note={recoveryNote(recovery)} /> : <Stat label="Risk" value={humanize(run.risk_assessment?.level) || '–'} note={run.risk_assessment ? `score ${run.risk_assessment.score}` : 'not assessed'} />}
            <Stat label="Screenshots" value={formatNumber(pictures)} note="as evidence" />
            <Stat label="Accessibility" value={typeof run.accessibility_score === 'number' ? run.accessibility_score.toFixed(0) : '–'} note={typeof run.accessibility_score === 'number' ? 'of 100' : 'not assessed'} />
            {recovery ? <Stat label="Page coverage" value={formatPercent(run.coverage?.metrics?.page_coverage_pct, 1)} note="of the pages found" /> : <Stat label="Average load time" value={formatDuration(run.metrics?.average_load_ms > 0 ? run.metrics.average_load_ms / 1000 : null)} note={run.metrics?.average_load_ms > 0 ? 'per page' : 'not measured'} />}
          </div>
        </section>
        <div className="board board-half">
          <ChartFrame title={data ? 'Defects by severity' : 'Findings by severity'} table={{ columns: ['Severity', 'Count'], rows: SEVERITY_ORDER.map(name => [SEVERITY[name].label, formatNumber(severities[name] || 0)]) }}>
            {problems.length ? <BarList label="By severity" rows={SEVERITY_ORDER.filter(name => name !== 'informational' || severities[name]).map(name => ({ key: name, label: <Severity value={name} />, value: severities[name] || 0, color: SEVERITY_COLOR[name] }))} /> : <p className="secondary">Nothing was reported.</p>}
          </ChartFrame>
          <ChartFrame title={data ? 'Scenario results' : 'Test results'} table={{ columns: ['Result', 'Count'], rows: order.map(name => [OUTCOME[name]?.label || humanize(name), formatNumber(outcomes[name])]) }}>
            {results.length ? <BarList label="By result" rows={order.map(name => ({ key: name, label: OUTCOME[name]?.label || humanize(name), value: outcomes[name], color: OUTCOME_COLOR[name] || 'var(--slate)' }))} /> : <p className="secondary">No {noun} was carried out.</p>}
          </ChartFrame>
        </div>
        <Comparison runId={run.run_id} status={run.status} />
        <Trend run={run} site={hostKey(run.request?.url)} />
        {run.coverage?.metrics && !run.coverage.error && <Panel title="Coverage" description={run.coverage.metrics.disclaimer}><CoverageMeters coverage={run.coverage} /></Panel>}
      </div>
      <Files run={run} />
    </div>
  )
}

/** The website as the server names it in its lists: the host in lower case. */
function hostKey(url) {
  try {
    return new URL(url).host.toLowerCase()
  } catch {
    return ''
  }
}

export default function Reports() {
  const choice = useChosenRun()
  return (
    <RunScopedPage title="Reports" description="The result of a test run, how it compares with earlier runs, and its files." choice={choice} empty={EMPTY}>
      {run => <Report key={run.run_id} run={run} />}
    </RunScopedPage>
  )
}
