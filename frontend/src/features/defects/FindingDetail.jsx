import { pathOf } from '../../lib/format'
import { CLASSIFICATION } from '../../lib/status'
import { KeyValue, PageLink } from '../../ui'
import FindingEvidence from '../evidence/FindingEvidence'

/** One finding of an exploratory run. ``explain`` adds what "unverified" means, for pages that mix both kinds. */
export default function FindingDetail({ finding, runId, explain = false }) {
  return (
    <>
      {explain && <p className="verdict verdict-neutral">{CLASSIFICATION.unclassified.hint}</p>}
      <div className="compare">
        <div><h4>Expected</h4><p className="wrap-anywhere">{finding.expected || '–'}</p></div>
        <div><h4>Observed</h4><p className="wrap-anywhere">{finding.actual || '–'}</p></div>
      </div>
      <KeyValue
        items={[
          ['Page', finding.url && <PageLink url={finding.url}>{pathOf(finding.url)}</PageLink>],
          ['Possible cause', finding.suggested_root_cause],
          ['Suggested fix', finding.suggested_fix],
        ]}
      />
      {finding.steps_to_reproduce?.length > 0 && <div><h4>Steps to reproduce</h4><ol className="list">{finding.steps_to_reproduce.map((step, n) => <li key={n}>{step}</li>)}</ol></div>}
      {finding.evidence?.length > 0 && <FindingEvidence evidence={finding.evidence} runId={runId} title={finding.title} />}
    </>
  )
}
