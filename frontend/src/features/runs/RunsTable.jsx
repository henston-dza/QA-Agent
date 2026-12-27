import { Link } from 'react-router'
import { OutcomeBar, outcomeText } from '../../charts'
import { formatDateTime, formatDuration, formatRelative, nameOf } from '../../lib/format'
import { IconButton, ModeBadge, RunStatus, Table, Tooltip } from '../../ui'

/** ``tests`` counts test cases by their status; blocked and skipped ones were not carried out. */
export function testCounts(tests = {}) {
  const counts = { passed: tests.passed || 0, failed: (tests.failed || 0) + (tests.error || 0), blocked: (tests.blocked || 0) + (tests.skipped || 0), inconclusive: tests.inconclusive || 0, not_run: (tests.not_run || 0) + (tests.pending || 0) }
  return Object.fromEntries(Object.entries(counts).filter(([, count]) => count))
}

function Defects({ run }) {
  if (run.confirmed_defects !== null && run.confirmed_defects !== undefined) {
    const suspected = run.suspected_defects || 0
    if (!run.confirmed_defects && !suspected) return <span className="muted">None</span>
    return <span className="num nowrap">{run.confirmed_defects > 0 && <strong className="text-fail">{run.confirmed_defects} confirmed</strong>}{suspected > 0 && (run.confirmed_defects ? <span className="cell-note">{suspected} suspected</span> : `${suspected} suspected`)}</span>
  }
  if (!run.findings_count) return <span className="muted">None</span>
  return <span className="num nowrap">{run.findings_count} <span className="muted">{run.findings_count === 1 ? 'finding' : 'findings'}</span></span>
}

/** Stored runs. The whole row opens the run. */
export default function RunsTable({ runs, sort, onSort, onOpenReport, onDelete, caption = 'Test runs', compact = false }) {
  const columns = [
    {
      key: 'website', label: 'Website', sort: 'application_name', className: 'cell-main',
      render: run => <><Link className="row-link" to={`/runs/${run.run_id}`}>{nameOf(run)}</Link><span className="cell-note truncate">{run.site}{run.environment && run.environment !== 'QA' ? ` · ${run.environment}` : ''}{!compact && <> · <code>{run.run_id}</code></>}</span></>,
    },
    { key: 'status', label: 'Status', sort: 'status', render: run => <RunStatus status={run.status} hint={false} /> },
    ...(compact ? [] : [{ key: 'mode', label: 'Mode', render: run => <ModeBadge mode={run.workflow_mode || 'exploratory'} /> }]),
    {
      key: 'tests', label: 'Scenarios',
      render: run => {
        const counts = testCounts(run.tests)
        return outcomeText(counts) ? <span className="cell-outcomes"><OutcomeBar counts={counts} width={72} /><span className="num muted">{Object.values(counts).reduce((sum, count) => sum + count, 0)}</span></span> : <span className="muted">None</span>
      },
    },
    { key: 'defects', label: 'Defects', sort: 'findings_count', render: run => <Defects run={run} /> },
    ...(compact ? [] : [{ key: 'pages', label: 'Pages', sort: 'pages_count', align: 'right', from: 1060, render: run => run.pages_count }]),
    { key: 'duration', label: 'Duration', sort: 'duration_s', align: 'right', className: 'nowrap', render: run => formatDuration(run.duration_s) },
    { key: 'started', label: 'Started', sort: 'started_at', align: 'right', render: run => <Tooltip label={formatDateTime(run.started_at || run.created_at)}><span className="nowrap">{formatRelative(run.started_at || run.created_at)}</span></Tooltip> },
    ...(onDelete ? [{
      key: 'actions', label: 'Actions', hideLabel: true, align: 'right', className: 'cell-actions',
      render: run => (
        <span className="row above-row row-actions">
          <IconButton size="sm" icon="external" label={`Open the report of ${run.application_name || run.run_id}`} onClick={() => onOpenReport(run.run_id)} />
          <IconButton size="sm" icon="trash" label={`Delete the run of ${run.application_name || run.run_id}`} onClick={() => onDelete(run)} />
        </span>
      ),
    }] : []),
  ]
  return <Table caption={caption} columns={onSort ? columns : columns.map(({ sort: _, ...column }) => column)} rows={runs} rowKey={run => run.run_id} sort={sort} onSort={onSort} records={compact ? 640 : 970} />
}
