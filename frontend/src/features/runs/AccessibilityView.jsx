import { Meter } from '../../charts'
import { pathOf } from '../../lib/format'
import { EmptyState, Icon, Notice, Panel, Severity, Table } from '../../ui'

/** Bands of the automated score. They are not a certificate: machines can only check a part of WCAG. */
function band(score) {
  if (score >= 95) return { label: 'AAA range', text: 'Almost no barrier was found that a machine can recognise.' }
  if (score >= 80) return { label: 'AA range', text: 'Few barriers were found that a machine can recognise.' }
  if (score >= 60) return { label: 'A range', text: 'Several barriers were found that keep people from using parts of the website.' }
  return { label: 'Needs work', text: 'Many barriers were found that keep people from using the website.' }
}

function Score({ run }) {
  const { accessibility_score: score, test_cases: cases = [] } = run
  if (typeof score !== 'number') {
    const blocked = cases.find(test => test.category?.toLowerCase() === 'accessibility' && test.status !== 'passed')
    return (
      <>
        <p className="lead">This run has no accessibility score.</p>
        <p className="secondary small panel-note">{blocked?.actual || 'It ended before the pages were assessed.'}</p>
      </>
    )
  }
  const { label, text } = band(score)
  return (
    <>
      <p className="figure-xl num">{score.toFixed(0)}<span className="muted"> of 100</span></p>
      <Meter label="Automated checks" value={score} format={() => label} />
      <p className="secondary">{text}</p>
    </>
  )
}

export default function AccessibilityView({ run }) {
  const { accessibility_score: score, findings = [], pages = [] } = run
  const assessed = typeof score === 'number'
  const problems = findings.filter(finding => finding.module === 'accessibility')
  const mentions = word => findings.some(finding => finding.title.toLowerCase().includes(word))
  // The last two are read from the findings, so without an assessment their absence means nothing.
  const none = word => (mentions(word) ? false : assessed ? true : null)
  const checks = [
    ['Navigation can be recognised', pages.some(page => page.nav_links?.length), 'Found on at least one page', 'No navigation area was found'],
    ['Language is declared', pages.length > 0 && pages.every(page => page.language), 'On all pages', 'Missing on some pages'],
    ['Images have a text alternative', none('alternative text'), 'No missing text was found', 'Missing on some images'],
    ['Form fields have a label', none('label'), 'No unlabelled field was found', 'Missing on some fields'],
  ]
  return (
    <div className="stack-loose">
      <div className="board board-half">
        <div className="region">
          <h2 className="region-title">Accessibility</h2>
          <Score run={run} />
        </div>
        <div className="region">
          <h2 className="region-title">Basic checks</h2>
          {pages.length ? (
            <ul className="checks checks-lg">
              {checks.map(([name, met, good, bad]) => (
                <li key={name} className={met === null ? '' : met ? 'is-passed' : 'is-failed'}>
                  <Icon name={met === null ? 'minus-circle' : met ? 'check' : 'close'} size={15} />
                  <span><strong>{name}</strong><span className="cell-note">{met === null ? 'Not assessed in this run' : met ? good : bad}</span></span>
                </li>
              ))}
            </ul>
          ) : <p className="secondary">No page was reached.</p>}
        </div>
      </div>
      <Notice title="A screening, not a certificate">Automated checks cover about 30 to 40% of the WCAG criteria. Conformance also needs people who test with a keyboard and a screen reader.</Notice>
      <Panel title={`Barriers found (${problems.length})`} flush>
        {problems.length ? (
          <Table
            caption="Accessibility findings"
            rows={problems}
            rowKey={(row, i) => `${row.id}-${i}`}
            columns={[
              { key: 'title', label: 'Barrier', render: row => <><strong>{row.title}</strong><span className="cell-note wrap-anywhere">{row.actual}</span></> },
              { key: 'fix', label: 'Suggested fix', render: row => row.suggested_fix },
              { key: 'severity', label: 'Severity', render: row => <Severity value={row.severity} /> },
            ]}
          />
        ) : <EmptyState compact icon={assessed ? 'check-circle' : 'minus-circle'} title={assessed ? 'No barrier found by the automated checks' : 'Not assessed in this run'} />}
      </Panel>
      {pages.length > 0 && (
        <Panel title={`${assessed ? 'Pages assessed' : 'Pages visited'} (${pages.length})`} flush>
          <Table
            caption={assessed ? 'Pages that were assessed' : 'Pages that were visited'}
            rows={pages}
            rowKey={(row, i) => `${row.url}-${i}`}
            columns={[
              { key: 'page', label: 'Page', render: row => <><strong>{row.title || 'Without a title'}</strong><span className="cell-note wrap-anywhere">{pathOf(row.url)}</span></> },
              { key: 'language', label: 'Language', render: row => row.language || 'Not declared' },
              { key: 'status', label: 'Answer', render: row => (row.status ? `HTTP ${row.status}` : 'None') },
            ]}
          />
        </Panel>
      )}
    </div>
  )
}
