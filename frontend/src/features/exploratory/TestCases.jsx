import { useMemo, useState } from 'react'
import { formatDuration, formatMs, humanize, plural } from '../../lib/format'
import { Badge, EmptyState, Entry, FilterChips, Icon, KeyValue, OutcomeBadge, SearchInput, Segmented, Select, Tag } from '../../ui'
import FindingEvidence from '../evidence/FindingEvidence'

const ORIGIN = { ai_generated: 'Written by the configured model', heuristic: 'Derived by rules', predefined: 'Standard check' }
const GROUP = { passed: 'passed', failed: 'failed', blocked: 'blocked', skipped: 'blocked', error: 'error' }

function Steps({ steps }) {
  return (
    <ol className="flow">
      {steps.map((step, i) => {
        const state = step.status === 'error' ? 'failed' : step.status || 'not_run'
        return (
          <li key={i} className={`flow-step is-${state}`}>
            <span className="flow-mark" aria-hidden="true">{state === 'passed' ? <Icon name="check" size={12} /> : state === 'failed' ? <Icon name="close" size={12} /> : <i />}</span>
            <div className="flow-body">
              <p className="flow-head"><span className="flow-name"><span className="muted num">{step.step_number ?? i + 1}</span> {step.description || step.action}</span><span className="flow-side"><span className="sr-only">{humanize(state)}</span>{step.duration_ms > 0 && <span className="num">{formatMs(step.duration_ms)}</span>}</span></p>
              {(step.expected_state || step.actual_state) && <p className="flow-note">{step.expected_state && <>Expected: {step.expected_state}</>}{step.actual_state && <><br />Observed: {step.actual_state}</>}</p>}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

function CaseDetails({ test, runId }) {
  const assertions = test.assertion_results || []
  const steps = test.step_results || []
  return (
    <div className="split-detail">
      <div className="stack">
        {(test.failure_reason || test.failure_diagnosis || test.actual) && <p className={`verdict verdict-${test.status === 'passed' ? 'pass' : test.status === 'failed' || test.status === 'error' ? 'fail' : 'warn'}`}>{[...new Set([test.failure_reason, test.failure_diagnosis, test.actual].filter(Boolean))].join(' ')}</p>}
        <div>
          <h4>Steps</h4>
          {steps.length ? <Steps steps={steps} /> : <ol className="list">{(test.steps || []).map((step, i) => <li key={i}>{step}</li>)}</ol>}
        </div>
        {assertions.length > 0 && (
          <div>
            <h4>Checks</h4>
            <ul className="checks">
              {assertions.map((check, i) => (
                <li key={i} className={check.passed ? 'is-passed' : 'is-failed'}>
                  <Icon name={check.passed ? 'check' : 'close'} size={13} />
                  <span><span className="sr-only">{check.passed ? 'Met: ' : 'Not met: '}</span><strong>{humanize(check.name || check.assertion_type)}</strong> {check.message || `Expected ${String(check.expected)}, observed ${String(check.actual)}`}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {test.console_errors?.length > 0 && <div><h4>Browser console</h4><pre className="code">{test.console_errors.join('\n')}</pre></div>}
      </div>
      <div className="stack">
        <KeyValue
          items={[
            ['Purpose', test.description],
            ['Expected', test.expected],
            ['Preconditions', test.preconditions?.join('; ')],
            ['Why this test', test.rationale],
            ['Derived from', test.source_observation],
            ['Origin', ORIGIN[test.provenance]],
            ['Clean-up', test.cleanup_error && `Failed: ${test.cleanup_error}`],
          ]}
        />
        {test.evidence?.length > 0 && <FindingEvidence evidence={test.evidence} runId={runId} title={test.title} />}
      </div>
    </div>
  )
}

/** Test cases of an exploratory run. */
export default function TestCases({ cases, runId, selected = '' }) {
  const functional = useMemo(() => cases.filter(test => test.id?.startsWith('FUNC-')), [cases])
  const [scope, setScope] = useState('all')
  const [status, setStatus] = useState('all')
  const [category, setCategory] = useState('')
  const [text, setText] = useState('')
  const list = scope === 'functional' ? functional : cases
  const needle = text.trim().toLowerCase()
  const matching = list.filter(test => (!category || test.category === category) && (!needle || `${test.id} ${test.title} ${test.category} ${test.actual}`.toLowerCase().includes(needle)))
  const shown = matching.filter(test => status === 'all' || GROUP[test.status] === status)
  const count = name => matching.filter(test => GROUP[test.status] === name).length
  const executed = count('passed') + count('failed') + count('error')
  const duration = matching.reduce((sum, test) => sum + (test.duration_ms || 0), 0)

  if (!cases.length) return <EmptyState icon="scenarios" title="No test cases">The run ended before tests were planned.</EmptyState>
  return (
    <>
      <div className="toolbar">
        <FilterChips
          label="Outcome"
          value={status}
          onChange={setStatus}
          options={[['all', 'All', matching.length], ['passed', 'Passed', count('passed')], ['failed', 'Failed', count('failed')], ['blocked', 'Blocked or skipped', count('blocked')], ['error', 'Errors', count('error')]]}
        />
        <span className="toolbar-end">
          {functional.length > 0 && functional.length < cases.length && <Segmented label="Tests" value={scope} onChange={setScope} options={[['all', 'All tests'], ['functional', 'Functional']]} />}
          <Select aria-label="Category" value={category} onChange={event => setCategory(event.target.value)} options={[['', 'All categories'], ...[...new Set(cases.map(test => test.category))].filter(Boolean).sort().map(name => [name, humanize(name)])]} />
          <SearchInput label="Search tests" value={text} onChange={setText} />
        </span>
      </div>
      <p className="region-note secondary small num">{executed ? `${count('passed')} of ${plural(executed, 'executed test')} passed (${Math.round((count('passed') / executed) * 100)}%).` : 'None of these tests was executed.'} {duration > 0 && `Together they took ${formatDuration(duration / 1000)}.`}</p>
      <div className="entries">
        {shown.map((test, i) => (
          <Entry
            key={`${test.id}-${i}`}
            id={`test-${test.id}`}
            selected={selected === test.id}
            title={test.title}
            meta={<><code>{test.id}</code><span>{humanize(test.category)}</span>{test.duration_ms > 0 && <span className="num">{formatMs(test.duration_ms)}</span>}</>}
            side={test.assertion_results?.length ? <Tag>{test.assertion_results.filter(check => check.passed).length} of {plural(test.assertion_results.length, 'check')}</Tag> : null}
            badges={<span className="entry-badges">{test.cleanup_error && <Badge tone="warn" icon="alert">Clean-up failed</Badge>}<OutcomeBadge outcome={test.status} /></span>}
          >
            <CaseDetails test={test} runId={runId} />
          </Entry>
        ))}
      </div>
      {!shown.length && <EmptyState compact icon="filter" title="No test matches">Change the filter or the search text.</EmptyState>}
    </>
  )
}
