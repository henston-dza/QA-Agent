import { Link } from 'react-router'
import { formatDateTime, humanize, pathOf } from '../../lib/format'
import { classificationOf } from '../../lib/status'
import { KeyValue, PageLink } from '../../ui'
import Screenshot from '../evidence/Screenshot'

/** Everything that is known about one defect, with the evidence first and the verdict explained. */
export default function DefectDetail({ defect, runId, scenarioName }) {
  const state = classificationOf(defect.classification)
  const others = (defect.affected_urls || []).filter(url => url !== defect.url)
  return (
    <div className="split-detail">
      <div className="stack">
        <p className={`verdict verdict-${state.tone}`}>{state.hint} {defect.reason}</p>
        {defect.description && <p>{defect.description}</p>}
        <div className="compare">
          <div><h4>Expected</h4><p>{defect.expected}</p></div>
          <div><h4>Observed</h4><p>{defect.actual}</p></div>
        </div>
        {defect.steps_to_reproduce?.length > 0 && <div><h4>Steps to reproduce</h4><ol className="list">{defect.steps_to_reproduce.map((step, i) => <li key={i}>{step}</li>)}</ol></div>}
        {defect.evidence?.length > 0 && (
          <div>
            <h4>Evidence</h4>
            <ul className="evidence">
              {defect.evidence.map((entry, i) => <li key={i}><span className="muted">{humanize(entry.type)}</span><code className="wrap-anywhere">{entry.detail}</code></li>)}
            </ul>
          </div>
        )}
      </div>
      <div className="stack">
        <KeyValue
          items={[
            ['Page', <PageLink url={defect.url}>{pathOf(defect.url)}</PageLink>],
            ['Also on', others.length ? others.map(pathOf).join(', ') : null],
            ['Scenario', defect.scenario_id && <Link className="link" to={`/runs/${runId}?tab=scenarios&item=${defect.scenario_id}`}>{scenarioName || defect.scenario_id}</Link>],
            ['Observed', defect.observations ? `${defect.observations} ${defect.observations === 1 ? 'time' : 'times'}` : null],
            ['First seen', formatDateTime(defect.timestamp)],
            ['Confidence', typeof defect.confidence === 'number' ? `${Math.round(defect.confidence * 100)}%` : null],
          ]}
        />
        <Screenshot path={defect.screenshot} runId={runId} alt={`Page when "${defect.title}" was observed`} />
      </div>
    </div>
  )
}
