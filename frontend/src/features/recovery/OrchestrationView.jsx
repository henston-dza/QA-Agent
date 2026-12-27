import { useApi } from '../../api/useApi'
import { formatMs, formatPercent, humanize } from '../../lib/format'
import { ATTEMPT, orchestrationVerdict, strategyLabel } from '../../lib/status'
import { Badge, EmptyState, ErrorState, KeyValue, LoadingBlock, Notice, Panel, Table } from '../../ui'

const StateBadge = ({ state }) => <Badge tone={state.tone} icon={state.icon} hint={state.hint}>{state.label}</Badge>

/** The name for people, and the technical one under which exports and the API list it. */
function Strategy({ id, note }) {
  return (
    <>
      <strong>{strategyLabel(id)}</strong> <code className="muted">{id}</code>
      {note && <span className="cell-note">{note}</span>}
    </>
  )
}

/** Recovery of autonomous runs of earlier versions, which stored strategies and revisions of a workflow. */
export default function OrchestrationView({ run }) {
  const id = encodeURIComponent(run.execution_id || run.run_id)
  const orchestrations = useApi(`/api/workflows/executions/${id}/orchestration`)
  const revisions = useApi(`/api/workflows/executions/${id}/revisions`)
  if (orchestrations.loading || revisions.loading) return <LoadingBlock label="Loading recovery information" lines={6} />
  for (const request of [orchestrations, revisions]) if (request.error) return <ErrorState error={request.error} onRetry={request.reload} />
  const latest = orchestrations.data?.at(-1)
  if (!latest) {
    return (
      <EmptyState icon="adaptive" title="No adaptive execution in this run">
        {run.workflow_mode === 'autonomous' ? 'No recovery information was stored for it.' : 'Exploratory runs carry out fixed checks. Start an autonomous test to let HINSHO analyse failed steps and recover where it is safe.'}
      </EmptyState>
    )
  }
  const state = orchestrationVerdict(latest)
  const { deviation = {}, strategy_history: attempts = [], candidate_rankings: candidates = [], remaining_budget: used = {} } = latest
  return (
    <div className="stack-loose">
      <Panel title="Recovery in this run" description={state.text} actions={<StateBadge state={state} />}>
        <KeyValue
          items={[
            ['Failed step', deviation.step_id && <code>{deviation.step_id}</code>],
            ['What was observed', deviation.explanation],
            ['Last strategy', latest.current_strategy && latest.current_strategy !== 'none' && strategyLabel(latest.current_strategy)],
            ['Applied revisions', latest.selected_revisions?.length ?? 0],
            ['Actions carried out', used.actions_attempted],
            ['Duration', used.duration_ms > 0 && formatMs(used.duration_ms)],
            ['Record', <code>{latest.orchestration_id}</code>],
          ]}
        />
        {latest.quarantine_reason && <Notice tone={latest.status === 'quarantined' ? 'safe' : 'info'} title={latest.status === 'quarantined' ? 'Stopped for safety' : 'Why it ended'}>{latest.quarantine_reason}</Notice>}
      </Panel>
      {attempts.length > 0 && (
        <Panel title="Attempts" description="In the order in which they were made." flush>
          <Table
            caption="Attempts to recover"
            rows={attempts}
            columns={[
              { key: 'number', label: 'Attempt', className: 'cell-named', render: row => <span className="num">{row.attempt_number}</span> },
              { key: 'strategy', label: 'Strategy', render: row => <Strategy id={row.strategy_id} note={row.error_message} /> },
              { key: 'duration', label: 'Duration', align: 'right', render: row => (row.duration_ms > 0 ? formatMs(row.duration_ms) : '–') },
              { key: 'result', label: 'Result', render: row => <StateBadge state={ATTEMPT[row.execution_outcome] || { label: humanize(row.execution_outcome) || 'Not recorded', icon: 'question-circle', tone: 'neutral' }} /> },
            ]}
          />
        </Panel>
      )}
      {candidates.length > 0 && (
        <Panel title="Candidate strategies" description="How the strategies were rated for the failed step." flush>
          <Table
            caption="Candidate strategies in the order of their score"
            rows={candidates}
            columns={[
              { key: 'rank', label: 'Rank', className: 'cell-named', render: row => <span className="num">{row.is_eligible ? row.rank : '–'}</span> },
              { key: 'strategy', label: 'Strategy', render: row => <Strategy id={row.strategy_id} note={row.is_eligible ? row.rationale : `Not eligible: ${row.ineligibility_reason}`} /> },
              { key: 'score', label: 'Score', align: 'right', render: row => (row.score >= 0 ? row.score.toFixed(2) : '–') },
              { key: 'benefit', label: 'Expected benefit', align: 'right', render: row => formatPercent(row.expected_benefit * 100) },
              { key: 'confidence', label: 'Confidence', align: 'right', render: row => formatPercent(row.confidence * 100) },
              { key: 'cost', label: 'Actions', align: 'right', render: row => row.estimated_cost },
              { key: 'risk', label: 'Risk', render: row => humanize(row.risk_level) },
            ]}
          />
        </Panel>
      )}
      {revisions.data?.length > 0 && (
        <Panel title="Workflow revisions" description="Changed versions of the workflow, with the steps that were replaced." flush>
          <Table
            caption="Revisions of the workflow"
            rows={revisions.data}
            rowKey={row => row.revision_id}
            columns={[
              { key: 'id', label: 'Revision', render: row => <code>{row.revision_id}</code> },
              { key: 'strategy', label: 'Strategy', render: row => <Strategy id={row.strategy_applied} note={row.rationale} /> },
              { key: 'steps', label: 'Changed steps', render: row => row.modified_step_ids?.join(', ') || 'None' },
              { key: 'status', label: 'Validation', render: row => <Badge tone={row.validation_status === 'valid' ? 'pass' : 'fail'} icon={row.validation_status === 'valid' ? 'check-circle' : 'x-circle'}>{humanize(row.validation_status)}</Badge> },
            ]}
          />
        </Panel>
      )}
    </div>
  )
}
