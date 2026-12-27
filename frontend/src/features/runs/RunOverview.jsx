import { Link } from 'react-router'
import { BarList, Meter, OUTCOME_COLOR, Pillars } from '../../charts'
import { formatDuration, formatMs, formatNumber, humanize, pathOf, plural } from '../../lib/format'
import { ISSUE_CLASS, OUTCOME, OUTCOME_ORDER, recoveryNote } from '../../lib/status'
import { Button, ClassificationBadge, KeyValue, Notice, Panel, Severity, Stat, Table } from '../../ui'
import { byImportance } from '../defects/DefectList'
import Comparison from './Comparison'

const TOP = 5
const average = values => (values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null)
/** The engine writes 0 when a browser did not deliver the measurement. */
const measured = (pages, name) => average(pages.map(page => page.metrics?.[name]).filter(value => typeof value === 'number' && value > 0))

function Outcomes({ items, noun }) {
  const counts = {}
  for (const item of items) counts[item.outcome] = (counts[item.outcome] || 0) + 1
  const order = [...OUTCOME_ORDER, ...Object.keys(counts).filter(name => !OUTCOME_ORDER.includes(name))]
  if (!items.length) return <p className="secondary">No {noun} was carried out.</p>
  return (
    <div className="live-outcomes">
      <Pillars items={items} size="lg" label={`${plural(items.length, noun)}: ${order.filter(name => counts[name]).map(name => `${counts[name]} ${(OUTCOME[name]?.label || humanize(name)).toLowerCase()}`).join(', ')}`} />
      <ul className="legend">
        {order.filter(name => counts[name]).map(name => <li key={name}><i style={{ background: OUTCOME_COLOR[name] || 'var(--slate)' }} aria-hidden="true" />{OUTCOME[name]?.label || humanize(name)} <strong className="num">{counts[name]}</strong></li>)}
      </ul>
    </div>
  )
}

export function CoverageMeters({ coverage, wide = false }) {
  const m = coverage.metrics || {}
  return (
    <div className={`meters ${wide ? 'meters-wide' : ''}`}>
      <Meter label="Pages" value={coverage.page_coverage_pct} note={`${formatNumber(m.visited_pages)} of ${formatNumber(m.discovered_pages)} found pages visited`} />
      <Meter label="Controls" value={coverage.element_coverage_pct} note={`${formatNumber(m.exercised_interactive_elements)} of ${formatNumber(m.observed_interactive_elements)} found controls used`} />
      <Meter label="Transitions" value={coverage.transition_coverage_pct} note={`${formatNumber(m.verified_transitions)} of ${formatNumber(m.discovered_transitions)} found transitions verified`} />
      <Meter label="Checks passed" value={coverage.assertion_pass_rate_pct} note={`${formatNumber(m.assertions_passed)} of ${formatNumber(m.assertions_executed)} checks`} />
    </div>
  )
}

function Problems({ title, entries, tab, onOpen, empty }) {
  return (
    <Panel title={title} flush actions={entries.length > TOP && <Button variant="ghost" size="sm" iconEnd="arrow-right" onClick={() => onOpen(tab)}>All {entries.length}</Button>}>
      {entries.length ? (
        <ul className="feed">
          {entries.slice(0, TOP).map(entry => (
            <li key={entry.id}>
              <Link className="feed-link" to={`?tab=${tab}&item=${encodeURIComponent(entry.id)}`}>
                <Severity value={entry.severity} labelled={false} />
                <span className="feed-main"><strong>{entry.title}</strong><span className="muted small truncate">{entry.note}</span></span>
                <ClassificationBadge value={entry.classification} />
              </Link>
            </li>
          ))}
        </ul>
      ) : <p className="secondary region-note">{empty}</p>}
    </Panel>
  )
}

const PHASES = { exploration_s: 'Exploring', sign_in_s: 'Signing in', generation_s: 'Generating', execution_s: 'Executing', verification_s: 'Confirming' }
const phasesOf = timings => Object.entries(PHASES).filter(([id]) => timings?.[id] > 0).map(([id, label]) => ({ key: id, label, value: timings[id] }))

/** The problems get two thirds of the width. Without any, all parts stand side by side and no large panel is left empty. */
function Highlights({ problems, children }) {
  const others = children.filter(Boolean)
  if (problems.props.entries.length) return <div className="columns-2-1">{problems}<div className="side-stack">{others}</div></div>
  return <div className={others.length > 1 ? 'columns-3' : 'columns-2'}>{problems}{others}</div>
}

const SIGN_IN = {
  succeeded: 'Signed in with the test account.',
  failed: 'Signing in with the test account did not work, so only public pages were tested.',
  no_form_found: 'No usable sign-in form was found, so only public pages were tested.',
  not_possible: 'Signing in was not possible in this browser session, so only public pages were tested.',
}

function Notes({ notes }) {
  if (!notes?.length) return null
  return <Panel title="Notes of the run"><ul className="list">{notes.map((note, i) => <li key={i} className="wrap-anywhere">{note}</li>)}</ul></Panel>
}

/** Result of an autonomous run. */
export function SiteOverview({ run, data, onOpen }) {
  const { coverage } = run
  const confirmed = data.defects.filter(defect => defect.classification === 'confirmed_defect').length
  const suspected = data.defects.length - confirmed
  const { recovery, site } = data
  const open = coverage?.not_tested || []
  const total = coverage?.not_tested_total ?? open.length
  const phases = phasesOf(data.timings)
  const defects = [...data.defects].sort(byImportance).map(defect => ({ ...defect, id: defect.defect_id, note: `${humanize(defect.category)}, ${pathOf(defect.url)}` }))
  return (
    <div className="stack-loose">
      <section className="board board-result" aria-labelledby="result-title">
        <div className="region">
          <h2 id="result-title" className="region-title">Result</h2>
          <p className="lead">{data.summary}</p>
          <Outcomes items={data.scenarios.map(scenario => ({ id: scenario.scenario_id, name: scenario.name, outcome: scenario.outcome }))} noun="scenario" />
          {SIGN_IN[data.sign_in] && <p className="secondary small">{SIGN_IN[data.sign_in]}</p>}
        </div>
        <div className="region ledger">
          <Stat label="Confirmed defects" value={confirmed} tone={confirmed ? 'fail' : ''} />
          <Stat label="Suspected defects" value={suspected} tone={suspected ? 'warn' : ''} />
          <Stat label="Pages" value={formatNumber(site.pages.length)} />
          <Stat label="Capabilities" value={formatNumber(Object.keys(site.capabilities).length)} />
          <Stat label="Recoveries" value={recovery.attempted ? `${recovery.recovered} / ${recovery.attempted}` : '0'} note={recoveryNote(recovery)} />
          <Stat label="Accessibility" value={typeof run.accessibility_score === 'number' ? run.accessibility_score.toFixed(0) : '–'} note="of 100, automated checks" />
        </div>
      </section>

      <Highlights problems={<Problems title="Most important defects" entries={defects} tab="defects" onOpen={onOpen} empty="No defect was observed in what was tested." />}>
        {[
          <Comparison key="comparison" runId={run.run_id} status={run.status} />,
          phases.length > 0 && <Panel key="phases" title="Where the time went"><BarList rows={phases} format={formatDuration} label="Duration of the phases" /></Panel>,
        ]}
      </Highlights>

      <Panel title="What was covered" description={coverage?.metrics?.disclaimer}>
        {coverage?.metrics && <CoverageMeters coverage={coverage} wide />}
        <p className="secondary small panel-note">
          {plural(site.links_checked, 'link')} checked, {site.links_broken ? `${site.links_broken} broken` : 'none broken'}. {humanize(site.stop_reason)}. {total === 0 && 'No page, capability or scenario was left out.'}
        </p>
      </Panel>

      {total > 0 && (
        <Panel title={`What was not tested (${total})`} description="A passed run says nothing about these items." flush>
          <Table
            caption="Items that were not tested"
            rows={open}
            columns={[
              { key: 'item', label: 'Item', className: 'wrap-anywhere', render: row => pathOf(row.item) },
              { key: 'reason', label: 'Reason', render: row => humanize(row.reason) },
            ]}
          />
          {total > open.length && <p className="muted small region-note">{plural(total - open.length, 'more item')} not listed.</p>}
        </Panel>
      )}

      {data.other_issues.length > 0 && (
        <Panel title="Environment and third-party observations" description="Seen during the run, but not defects of the tested website." flush>
          <Table
            caption="Observations that are not defects of the website"
            rows={data.other_issues}
            columns={[
              { key: 'class', label: 'Kind', render: row => ISSUE_CLASS[row.class] || humanize(row.class) },
              { key: 'message', label: 'Observation', className: 'wrap-anywhere', render: row => row.message },
              { key: 'url', label: 'Address', className: 'wrap-anywhere', render: row => row.url },
            ]}
          />
        </Panel>
      )}
      <Notes notes={run.notes} />
    </div>
  )
}

/** Result of an exploratory run, or of an autonomous run of an older version. */
export function CheckOverview({ run, onOpen }) {
  const { pages = [], findings = [], test_cases: cases = [], metrics = {}, coverage, risk_assessment: risk } = run
  const severe = findings.filter(finding => ['critical', 'high'].includes(String(finding.severity).toLowerCase())).length
  const passed = cases.filter(test => test.status === 'passed').length
  const lcp = measured(pages, 'lcp_ms')
  const tti = measured(pages, 'tti_ms')
  const entries = [...findings]
    .sort((a, b) => byImportance({ severity: String(a.severity).toLowerCase() }, { severity: String(b.severity).toLowerCase() }))
    .map(finding => ({ id: finding.id, title: finding.title, severity: finding.severity, classification: '', note: `${humanize(finding.module)}: ${finding.actual}` }))
  return (
    <div className="stack-loose">
      <section className="board board-result" aria-labelledby="result-title">
        <div className="region">
          <h2 id="result-title" className="region-title">Result</h2>
          <p className="lead">
            {pages.length ? `${plural(pages.length, 'page')} visited, ${passed} of ${plural(cases.length, 'test')} passed, ${plural(findings.length, 'finding')} reported.` : 'No page could be tested.'}
          </p>
          <Outcomes items={cases.map((test, i) => ({ id: `${test.id}-${i}`, name: test.title, outcome: test.status }))} noun="test" />
          {run.workflow_mode !== 'autonomous' && findings.length > 0 && <p className="secondary small">Exploratory runs observe each finding once. Check a finding before you treat it as a defect.</p>}
        </div>
        <div className="region ledger">
          <Stat label="Findings" value={formatNumber(findings.length)} />
          <Stat label="Critical or high" value={formatNumber(severe)} tone={severe ? 'fail' : ''} />
          <Stat label="Tests passed" value={`${passed} / ${cases.length}`} />
          <Stat label="Pages" value={formatNumber(pages.length)} />
          <Stat label="Accessibility" value={typeof run.accessibility_score === 'number' ? run.accessibility_score.toFixed(0) : '–'} note={typeof run.accessibility_score === 'number' ? 'of 100, automated checks' : 'not assessed'} />
          {(typeof risk?.score === 'number' || risk?.level) && <Stat label="Risk" value={risk.level || '–'} note={typeof risk.score === 'number' ? `score ${risk.score}` : ''} />}
        </div>
      </section>
      <Highlights problems={<Problems title="Most important findings" entries={entries} tab="findings" onOpen={onOpen} empty="Nothing was reported." />}>
        {[
          <Comparison key="comparison" runId={run.run_id} status={run.status} />,
          metrics.average_load_ms > 0 && (
            <Panel key="speed" title="Page speed" description="Averages of the visited pages">
              <KeyValue items={[['Loaded after', formatMs(metrics.average_load_ms)], ['Largest content', lcp !== null && formatMs(lcp)], ['Interactive after', tti !== null && formatMs(tti)]]} />
            </Panel>
          ),
        ]}
      </Highlights>
      {coverage?.metrics && !coverage.error && (
        <Panel title="What was covered" description={coverage.metrics.disclaimer} actions={<Button variant="ghost" size="sm" iconEnd="arrow-right" onClick={() => onOpen('coverage')}>Gaps and details</Button>}>
          <CoverageMeters coverage={coverage} wide />
        </Panel>
      )}
      <Notes notes={run.notes} />
    </div>
  )
}

/** Runs that ended before anything could be tested. */
export function UnfinishedNotice({ run }) {
  const reason = (run.notes || []).join(' ')
  if (run.status === 'cancelled') return <Notice title="This run was cancelled">{reason || 'The results cover what had been done until then.'}</Notice>
  if (run.status === 'error') return <Notice tone="fail" title="This run stopped because of an error">{reason}</Notice>
  if (run.status === 'blocked') return <Notice tone="warn" title="Nothing could be tested">{reason || 'The website was not available, or safety rules did not allow the test.'}</Notice>
  return null
}
