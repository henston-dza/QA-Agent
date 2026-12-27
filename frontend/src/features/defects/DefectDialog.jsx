import { formatDate, humanize, plural } from '../../lib/format'
import { Button, ClassificationBadge, Dialog, EmptyState, ErrorState, KeyValue, LoadingBlock, Severity, Tag } from '../../ui'
import { siteTestOf, useRun } from '../runs/useRun'
import DefectDetail from './DefectDetail'
import FindingDetail from './FindingDetail'

/** One entry of the defect list with the evidence that its run recorded. ``entry`` adds what is known across runs. */
export default function DefectDialog({ runId, defectId, entry, onClose }) {
  const run = useRun(runId, { enabled: Boolean(runId) })
  const data = run.data && siteTestOf(run.data)
  const defect = data?.defects.find(item => item.defect_id === defectId)
  const finding = defect ? null : run.data?.findings?.find(item => item.id === defectId)
  const record = defect || finding
  const scenario = defect && data.scenarios.find(item => item.scenario_id === defect.scenario_id)

  return (
    <Dialog
      open={Boolean(runId)}
      onClose={onClose}
      size="lg"
      title={record?.title || entry?.title || 'Defect'}
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" iconEnd="arrow-right" to={`/runs/${runId}?tab=${defect ? 'defects' : 'findings'}&item=${encodeURIComponent(defectId)}`}>Open in test run</Button>
        </>
      }
    >
      <div className="stack">
        {(record || entry) && (
          <p className="defect-facts">
            <ClassificationBadge value={defect?.classification || entry?.classification || ''} />
            <Severity value={record?.severity || entry?.severity} />
            <Tag>{humanize(defect?.category || finding?.module || entry?.category)}</Tag>
            {entry && <span className="muted small">{entry.occurrences > 1 ? `Seen in ${plural(entry.occurrences, 'run')}, first on ${formatDate(entry.first_seen)}` : `Seen in one run, on ${formatDate(entry.last_seen)}`}</span>}
          </p>
        )}
        {run.error ? <ErrorState compact error={run.error} onRetry={run.reload} title="The evidence could not be loaded" />
          : !run.data ? <LoadingBlock label="Loading the evidence" lines={7} />
          : defect ? <DefectDetail defect={defect} runId={runId} scenarioName={scenario?.name} />
          : finding ? <FindingDetail finding={finding} runId={runId} explain />
          : <EmptyState compact icon="bugs" title="The run does not contain this defect any more">Its record may have been replaced.</EmptyState>}
        {entry && !entry.in_latest_run && run.data && <KeyValue className="kv-plain" items={[['Current state', 'Not observed in the latest run of this website. That is a sign of a fix, not a proof.']]} />}
      </div>
    </Dialog>
  )
}
