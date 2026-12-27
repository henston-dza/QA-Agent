import { useState } from 'react'
import { BarList } from '../../charts'
import { formatNumber, humanize, pathOf, plural } from '../../lib/format'
import { Badge, EmptyState, Icon, OutcomeBadge, Pagination, Panel, Select, Table, Tag } from '../../ui'
import { CoverageMeters } from '../runs/RunOverview'

const PRIORITY = { high: 'fail', medium: 'warn', low: 'neutral' }
const PAGE = 15
const GAPS = 10
/** The heading of the list says this once for all gaps. */
const REPEATED = /not assumed defective/i

const TRANSITIONS = [
  { id: 'verified', label: 'Verified', color: 'var(--pass)', tone: 'pass', icon: 'check-circle' },
  { id: 'failed', label: 'Failed', color: 'var(--fail)', tone: 'fail', icon: 'x-circle' },
  { id: 'blocked', label: 'Blocked', color: 'var(--warn)', tone: 'warn', icon: 'shield' },
  { id: 'inconclusive', label: 'Inconclusive', color: 'var(--slate)', tone: 'neutral', icon: 'question-circle' },
  { id: 'unexpected', label: 'Unexpected', color: 'var(--serious)', tone: 'serious', icon: 'alert' },
  { id: 'untested', label: 'Untested', color: 'var(--line-strong)', tone: 'neutral', icon: 'minus-circle' },
]
const transition = id => TRANSITIONS.find(state => state.id === id) || { label: humanize(id), tone: 'neutral' }

const provenance = value => <Tag>{{ ai_generated: 'Model', heuristic: 'Rule', predefined: 'Standard' }[value] || humanize(value)}</Tag>

const SIGN_IN = { anonymous: 'not signed in', authenticated: 'signed in' }

/** Recorded states have technical names: address, sign-in state, fingerprint. Show what a person can use. */
function State({ id }) {
  const [url, ...rest] = String(id).split('::')
  const facts = Object.fromEntries(rest.map(entry => entry.split('=')))
  const note = [SIGN_IN[facts.auth], facts.fp && `state ${facts.fp}`].filter(Boolean).join(', ')
  return <span className="wrap-anywhere" title={url}>{pathOf(url)}{note && <span className="cell-note">{note}</span>}</span>
}

function Transitions({ edges }) {
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)
  const kinds = [...new Set(edges.map(edge => edge.status))].filter(Boolean)
  const shown = edges.filter(edge => !status || edge.status === status)
  return (
    <Panel title="Transitions" description="Every observed way from one state of the application to another." flush actions={<Select aria-label="State of the transition" value={status} onChange={event => { setStatus(event.target.value); setOffset(0) }} options={[['', 'All states'], ...kinds.map(kind => [kind, transition(kind).label])]} />}>
      <Table
        caption="Transitions between states"
        rows={shown.slice(offset, offset + PAGE)}
        rowKey={(row, i) => `${row.id}-${i}`}
        columns={[
          { key: 'source', label: 'From', render: row => <State id={row.source} /> },
          { key: 'target', label: 'To', render: row => <State id={row.target} /> },
          { key: 'trigger', label: 'Trigger', render: row => <span className="wrap-anywhere">{humanize(row.trigger_action)}{(row.trigger_label || row.trigger_element) && <span className="cell-note">{pathOf(row.trigger_label || row.trigger_element)}</span>}</span> },
          { key: 'status', label: 'State', render: row => <Badge tone={transition(row.status).tone} icon={transition(row.status).icon}>{transition(row.status).label}</Badge> },
        ]}
      />
      <Pagination offset={offset} limit={PAGE} total={shown.length} onChange={setOffset} noun="transitions" />
    </Panel>
  )
}

function Gaps({ gaps }) {
  const [offset, setOffset] = useState(0)
  return (
    <Panel title={`Coverage gaps (${gaps.length})`} description="Ranked by effect on visitors, forms and observed errors. Untested interactions are not assumed to be defective." flush>
      {gaps.length ? (
        <>
          <Table
            caption="Coverage gaps by priority"
            rows={gaps.slice(offset, offset + GAPS)}
            rowKey={(row, i) => `${row.id}-${i}`}
            columns={[
              { key: 'target', label: 'Target', render: row => <><strong className="wrap-anywhere" title={row.target}>{pathOf(row.target)}</strong><span className="cell-note">{humanize(row.category)} · {row.id}</span></> },
              { key: 'reasons', label: 'Why it matters', className: 'cell-wide', render: row => <ul className="list">{(row.reasons || []).filter(reason => !REPEATED.test(reason)).map((reason, i) => <li key={i}>{reason}</li>)}</ul> },
              { key: 'priority', label: 'Priority', render: row => <Badge tone={PRIORITY[row.priority]} icon={{ high: 'arrow-up', medium: 'minus-circle', low: 'arrow-down' }[row.priority]}>{humanize(row.priority)}</Badge> },
              { key: 'score', label: 'Score', align: 'right', render: row => row.score },
            ]}
          />
          {gaps.length > GAPS && <Pagination offset={offset} limit={GAPS} total={gaps.length} onChange={setOffset} noun="gaps" />}
        </>
      ) : <EmptyState compact icon="check-circle" title="No important gap found" />}
    </Panel>
  )
}

/** What an exploratory run exercised, and which gaps matter most. */
export default function CoverageView({ coverage }) {
  if (!coverage || coverage.error || !coverage.metrics) return <EmptyState icon="target" title="No coverage recorded">Coverage is measured after the website has been explored and tested.</EmptyState>
  const { metrics, gaps = [], edges = [], recommended_tests: recommended = [], incremental_gains: gains = [] } = coverage
  const credited = gains.filter(gain => gain.credit_awarded)
  const rows = TRANSITIONS.map(({ id, label, color }) => ({ key: id, label, value: metrics[`${id}_transitions`] || 0, color })).filter(row => row.value || !['unexpected', 'inconclusive'].includes(row.key))
  return (
    <div className="stack-loose">
      <div className="columns-2">
        <Panel title="Coverage" description={metrics.disclaimer}><CoverageMeters coverage={coverage} /></Panel>
        <Panel title="States of the transitions" description={`${formatNumber(metrics.discovered_transitions)} discovered, ${formatNumber(metrics.attempted_transitions)} attempted`}>
          <BarList rows={rows} label="Transitions by state" />
        </Panel>
      </div>
      <Gaps gaps={gaps} />
      {recommended.length > 0 && (
        <Panel title={`Recommended tests (${recommended.length})`} description="Proposals that would close a gap. They passed the safety check, but were not carried out." flush>
          <Table
            caption="Recommended tests"
            rows={recommended}
            rowKey={(row, i) => `${row.id}-${i}`}
            columns={[
              { key: 'title', label: 'Test', render: row => <><strong>{row.title}</strong><span className="cell-note">{row.rationale || row.description}</span></> },
              { key: 'expected', label: 'Expected', render: row => row.expected },
              { key: 'priority', label: 'Priority', render: row => humanize(row.priority) },
              { key: 'origin', label: 'Origin', render: row => provenance(row.provenance) },
            ]}
          />
        </Panel>
      )}
      <Panel title="Which tests added coverage" description={`${plural(credited.length, 'test')} of ${formatNumber(gains.length)} reached something new.`} flush>
        {credited.length ? (
          <Table
            caption="Tests that added coverage"
            rows={credited}
            rowKey={(row, i) => `${row.test_id}-${i}`}
            columns={[
              { key: 'test', label: 'Test', render: row => <><strong>{row.title || row.test_id}</strong><span className="cell-note">{row.credit_summary}</span></> },
              { key: 'status', label: 'Outcome', render: row => <OutcomeBadge outcome={row.status} /> },
              { key: 'transitions', label: 'New transitions', align: 'right', render: row => (row.newly_verified_transitions || []).length },
              { key: 'elements', label: 'New controls', align: 'right', render: row => (row.newly_exercised_elements || []).length },
              { key: 'origin', label: 'Origin', render: row => provenance(row.provenance) },
            ]}
          />
        ) : <p className="secondary region-note"><Icon name="info" size={15} /> No single test was credited with new coverage.</p>}
      </Panel>
      {edges.length > 0 && <Transitions edges={edges} />}
    </div>
  )
}
