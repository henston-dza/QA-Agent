import { useState } from 'react'
import { Link } from 'react-router'
import { Meter } from '../../charts'
import { humanize, pathOf, plural } from '../../lib/format'
import { RECOVERY, recoveryVerdict, STRATEGY, strategyLabel } from '../../lib/status'
import { EmptyState, Entry, FilterChips, Icon, KeyValue, Panel, RecoveryBadge, Table } from '../../ui'

const WHAT_HAPPENED = {
  element_missing: 'The control was not on the page',
  element_disabled: 'The control was disabled',
  element_invisible: 'The control was not visible',
  late_element: 'The control appeared late',
  obscured: 'Something covered the control',
  slow_response: 'The website answered late',
  no_effect: 'The action had no visible effect',
  navigation_error: 'The page could not be reached',
  server_error: 'The server answered with an error',
  precondition: 'The state for this step was not reached',
  unknown: 'The cause is not known',
}

/** From the failure to the outcome, in the four things the engine decides. */
function Chain({ entry }) {
  const verdict = recoveryVerdict(entry)
  const { analysis } = entry
  const steps = [
    { title: 'Failed step', text: analysis.what_failed, tone: 'fail' },
    { title: 'Runtime condition', text: WHAT_HAPPENED[analysis.failure_kind] || humanize(analysis.failure_kind), tone: 'neutral' },
    { title: 'Strategy', text: entry.strategy ? strategyLabel(entry.strategy) : analysis.safe_to_retry ? 'None was suitable' : 'None: repeating was not safe', tone: entry.strategy ? 'accent' : 'neutral' },
    { title: 'Outcome', text: RECOVERY[verdict].label, tone: RECOVERY[verdict].tone },
  ]
  return (
    <ol className="chain">
      {steps.map(step => <li key={step.title} className={`tone-${step.tone}`}><span className="chain-title">{step.title}</span><span className="chain-text">{step.text}</span></li>)}
    </ol>
  )
}

/** The engine records step ids; people know the steps by their names. */
const withStepNames = (text, steps = []) => steps.reduce((result, step) => result.replaceAll(`'${step.step_id}'`, `“${step.name}”`), text || '')

function RecoveryDetails({ entry, runId, steps }) {
  const { analysis } = entry
  const candidates = analysis.equivalent_elements || []
  const page = analysis.page_state || {}
  return (
    <>
      <Chain entry={entry} />
      <div className="split-detail">
        <KeyValue
          items={[
            ['Why it failed', analysis.why],
            ['Page since then', analysis.change_summary],
            ['Page state', humanize([page.settled ? 'settled' : 'still changing', page.loading && 'loading', page.dialogs?.length && `open: ${page.dialogs.join(', ')}`, page.alerts?.length && `messages: ${page.alerts.join(', ')}`].filter(Boolean).join('; '))],
            ['Safe to retry', <><Icon name={analysis.safe_to_retry ? 'check' : 'shield'} size={15} className="icon-text" /> {analysis.safe_to_retry ? 'Yes' : 'No'}. {analysis.retry_reason}</>],
            ['Decision', withStepNames(entry.detail, steps)],
          ]}
        />
        <div className="stack">
          <KeyValue items={[['Page', page.url && pathOf(page.url)], ['Scenario', <Link className="link" to={`/runs/${runId}?tab=scenarios&item=${entry.scenario_id}`}>{entry.scenario}</Link>]]} />
          {candidates.length > 0 && (
            <div>
              <h4>Alternative controls that were considered</h4>
              <ul className="evidence">{candidates.map(item => <li key={item.selector}><span>{item.name || item.role} <span className="muted num">{Math.round(item.score * 100)}% match</span></span><code className="wrap-anywhere">{item.selector}</code></li>)}</ul>
            </div>
          )}
          {analysis.equivalent_routes?.length > 0 && <div><h4>Other routes to the page</h4><ul className="list">{analysis.equivalent_routes.map((route, i) => <li key={i} className="wrap-anywhere">{typeof route === 'string' ? route : route.url || JSON.stringify(route)}</li>)}</ul></div>}
        </div>
      </div>
    </>
  )
}

/** What the engine did when a step failed. Success is only shown where the original objective was reached. */
export default function RecoveryView({ data, runId }) {
  const [verdict, setVerdict] = useState('all')
  const { recovery, scenarios } = data
  const stepsOf = id => scenarios.find(scenario => scenario.scenario_id === id)?.workflow_steps
  const entries = recovery.attempts.map(entry => ({ entry, verdict: recoveryVerdict(entry) }))
  const count = name => entries.filter(item => item.verdict === name).length
  const shown = entries.filter(item => verdict === 'all' || item.verdict === verdict)
  const strategies = Object.keys(STRATEGY).map(id => ({ id, ...STRATEGY[id], attempted: 0, recovered: 0, ...recovery.by_strategy[id] }))
  for (const [id, numbers] of Object.entries(recovery.by_strategy)) if (!STRATEGY[id]) strategies.push({ id, label: humanize(id), text: '', ...numbers })

  return (
    <div className="stack-loose">
      <div className="board board-recovery">
        <div className="region">
          <h3>Recovery in this run</h3>
          {recovery.attempted > 0
            ? <Meter label="Reached the original objective" value={recovery.success_rate_pct} note={`${recovery.recovered} of ${plural(recovery.attempted, 'attempt')}`} />
            : <p className="secondary">{entries.length ? 'No recovery was carried out.' : 'Every step worked at the first attempt.'}</p>}
          <ul className="verdicts">
            {Object.keys(RECOVERY).map(name => <li key={name}><RecoveryBadge verdict={name} /><strong className="num">{count(name)}</strong></li>)}
          </ul>
        </div>
        <Panel title="Recovery strategies" flush>
          <Table
            caption="Recovery strategies and their results"
            rowKey={row => row.id}
            rows={strategies}
            rowClass={row => (row.attempted ? '' : 'is-quiet')}
            columns={[
              { key: 'name', label: 'Strategy', render: row => <><strong>{row.label}</strong><span className="cell-note">{row.text}</span></> },
              { key: 'attempted', label: 'Attempted', align: 'right', render: row => row.attempted },
              { key: 'recovered', label: 'Successful', align: 'right', render: row => row.recovered },
            ]}
          />
        </Panel>
      </div>
      <Panel title="Failed steps and what followed" description="A step that failed is analysed first. It is only repeated when nothing can happen twice." flush>
        {entries.length > 0 && (
          <div className="toolbar">
            <FilterChips label="Outcome of the recovery" value={verdict} onChange={setVerdict} options={[['all', 'All', entries.length], ...Object.entries(RECOVERY).map(([name, state]) => [name, state.label, count(name)])]} />
          </div>
        )}
        <div className="entries">
          {shown.map(({ entry, verdict: state }, i) => (
            <Entry
              key={`${entry.scenario_id}-${entry.step_id}-${i}`}
              title={entry.analysis.what_failed}
              meta={<><span className="truncate">{entry.scenario}</span><span>{entry.strategy ? strategyLabel(entry.strategy) : WHAT_HAPPENED[entry.analysis.failure_kind] || humanize(entry.analysis.failure_kind)}</span></>}
              badges={<RecoveryBadge verdict={state} />}
            >
              <RecoveryDetails entry={entry} runId={runId} steps={stepsOf(entry.scenario_id)} />
            </Entry>
          ))}
        </div>
        {!entries.length && <EmptyState compact icon="check-circle" title="No step failed">There was nothing to recover from in this run.</EmptyState>}
        {entries.length > 0 && !shown.length && <EmptyState compact icon="filter" title="No entry with this outcome" />}
      </Panel>
    </div>
  )
}
