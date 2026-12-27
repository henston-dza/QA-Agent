import { Link } from 'react-router'
import { useApi } from '../../api/useApi'
import { formatDateTime, formatNumber } from '../../lib/format'
import { ErrorState, Icon, LoadingBlock, Panel, Severity } from '../../ui'
import { runPath } from './useRun'

const SHOWN = 5
const GOT_THROUGH = ['completed', 'failed'] // the runs the server compares

function Group({ title, note, entries, icon, tone }) {
  return (
    <div className={`change tone-${entries.length ? tone : 'neutral'}`}>
      <p className="change-head"><Icon name={icon} size={16} /><strong className="num">{formatNumber(entries.length)}</strong> {title}</p>
      {note && <p className="muted small">{note}</p>}
      {entries.length > 0 && (
        <ul>
          {entries.slice(0, SHOWN).map((entry, i) => <li key={`${entry.title}-${i}`}><Severity value={entry.severity} labelled={false} /><span>{entry.title}</span></li>)}
          {entries.length > SHOWN && <li className="muted">and {entries.length - SHOWN} more</li>}
        </ul>
      )}
    </div>
  )
}

/** What changed since the previous run of the same website in the same mode. */
export default function Comparison({ runId, status }) {
  const { data, error, loading, reload } = useApi(`${runPath(runId)}/comparison`)
  const previous = data?.previous
  return (
    <Panel
      title="Since the previous run"
      description={previous ? <>Compared with <Link className="link" to={`/runs/${previous.run_id}`}>the run of {formatDateTime(previous.finished_at)}</Link> on the same website.</> : undefined}
    >
      {loading && <LoadingBlock label="Comparing with the previous run" lines={3} />}
      {error && <ErrorState compact error={error} onRetry={reload} />}
      {data && !previous && <p className="secondary">{GOT_THROUGH.includes(status) ? 'There is no earlier run of this website in the same mode to compare with.' : 'This run did not get through. It is not compared, because what it does not mention may still be there.'}</p>}
      {previous && (
        <div className="changes">
          <Group title="new" icon="arrow-up" tone="fail" entries={data.new} />
          <Group title="still present" icon="minus-circle" tone="warn" entries={data.persisting} />
          <Group title="no longer observed" icon="arrow-down" tone="pass" entries={data.gone} note={data.gone.length ? 'Not seen this time. That is a sign of a fix, not a proof.' : ''} />
        </div>
      )}
    </Panel>
  )
}
