import { useState } from 'react'
import { post } from '../../api/client'
import { OUTCOME_COLOR, outcomeText, Pillars } from '../../charts'
import { PageHeader } from '../../layout/PageContext'
import { formatClock, formatNumber, formatTimer, humanize, nameOf, pathOf, plural } from '../../lib/format'
import { ACTIVITY, OUTCOME, OUTCOME_ORDER, recoveryVerdict, STAGES, strategyLabel } from '../../lib/status'
import { Button, EmptyState, Icon, ModeBadge, Notice, OutcomeBadge, PageLink, Panel, RecoveryBadge, RunStatus, Stat, Tag, useConfirm, useToast } from '../../ui'
import { runPath } from '../runs/useRun'
import Lifecycle from './Lifecycle'

/** Scenario, step and page the engine is working on. */
function Now({ progress }) {
  const { current_scenario: scenario, current_step: step, current_page: page, activity, stage, message } = progress
  const label = STAGES.find(entry => entry.id === stage)
  // The page has a line of its own below.
  const task = page ? message?.replace(`: ${page}`, '') : message
  return (
    <div className="now">
      <p className="now-stage">
        <span className="live-dot" aria-hidden="true" />
        {scenario ? `Scenario ${scenario.number} of ${progress.scenarios_total}` : label?.label}
        {scenario?.category && <Tag>{humanize(scenario.category)}</Tag>}
        {activity && <span className="now-activity"><Icon name="adaptive" size={14} /> {ACTIVITY[activity]}</span>}
      </p>
      <p className="now-title">{scenario?.name || task}</p>
      <ul className="now-facts">
        {step && (
          <li>
            <span className="step-track" aria-hidden="true">{Array.from({ length: Math.min(step.total, 24) }, (_, i) => <i key={i} className={i + 1 < step.number ? 'is-passed' : i + 1 === step.number ? 'is-current' : 'is-not_run'} />)}</span>
            <span>Step {step.number} of {step.total}: {step.name}</span>
          </li>
        )}
        {page && <li><Icon name="page" size={15} /><PageLink url={page} className="truncate">{pathOf(page)}</PageLink></li>}
        {!step && !page && !scenario && label && <li className="muted">{label.text}</li>}
      </ul>
    </div>
  )
}

function Outcomes({ progress }) {
  const { scenarios = [], outcomes = {}, current_scenario: current } = progress
  if (!scenarios.length) return null
  const open = scenarios.length - Object.values(outcomes).reduce((sum, count) => sum + count, 0)
  return (
    <div className="live-outcomes">
      <Pillars items={scenarios} current={current?.id} size="lg" label={`${plural(scenarios.length, 'scenario')}: ${outcomeText(outcomes) || 'none finished yet'}`} />
      <ul className="legend">
        {[...OUTCOME_ORDER, 'skipped', 'error'].filter(name => outcomes[name]).map(name => (
          <li key={name}><i style={{ background: OUTCOME_COLOR[name] || 'var(--slate)' }} aria-hidden="true" />{OUTCOME[name].label} <strong className="num">{outcomes[name]}</strong></li>
        ))}
        {open > 0 && <li><i className="is-open" aria-hidden="true" />To do <strong className="num">{open}</strong></li>}
      </ul>
    </div>
  )
}

function Ledger({ progress }) {
  const autonomous = progress.workflow_mode === 'autonomous'
  return (
    <div className="ledger">
      <Stat label="Time" value={formatTimer(progress.elapsed_s)} />
      <Stat label="Pages explored" value={formatNumber(progress.pages_explored)} />
      <Stat label={autonomous ? 'Scenarios' : 'Tests'} value={progress.scenarios_total ? `${formatNumber(progress.scenarios_done)} / ${formatNumber(progress.scenarios_total)}` : '–'} />
      {autonomous && <Stat label="Capabilities" value={formatNumber(Object.keys(progress.capabilities || {}).length)} />}
      {/* Whether a failure is a defect is decided when it has been repeated, so nothing is called confirmed yet. */}
      <Stat label={autonomous ? 'Possible defects' : 'Findings'} value={formatNumber(progress.defects)} tone={progress.defects ? 'warn' : ''} />
      {autonomous && <Stat label="Recoveries" value={formatNumber(progress.recoveries)} />}
      <Stat label="Evidence files" value={formatNumber(progress.evidence)} />
    </div>
  )
}

function RecoveryLog({ entries }) {
  if (!entries.length) return <EmptyState compact icon="adaptive" title="No step has failed so far">When one does, its analysis and the outcome of the recovery appear here.</EmptyState>
  return (
    <ul className="feed">
      {[...entries].reverse().map((entry, i) => (
        <li key={`${entry.time}-${i}`}>
          <div className="row-between">
            <strong className="wrap-anywhere">{entry.what_failed}</strong>
            <RecoveryBadge verdict={recoveryVerdict(entry)} />
          </div>
          <p className="secondary small">{entry.why}</p>
          <p className="muted small">{[entry.strategy && strategyLabel(entry.strategy), entry.scenario].filter(Boolean).join(' · ')}</p>
        </li>
      ))}
    </ul>
  )
}

function FinishedScenarios({ progress }) {
  const finished = (progress.scenarios || []).filter(scenario => scenario.outcome && !['pending', 'not_run'].includes(scenario.outcome))
  if (!finished.length) return <EmptyState compact icon="scenarios" title="No result yet">{progress.workflow_mode === 'autonomous' ? 'Scenarios are derived after the website has been explored.' : 'Tests start after the website has been explored.'}</EmptyState>
  return (
    <ul className="feed feed-lines">
      {[...finished].reverse().map(scenario => (
        <li key={scenario.id}>
          <span className="feed-main"><span className="truncate" title={scenario.name}>{scenario.name}</span><span className="muted small">{humanize(scenario.category)}</span></span>
          <OutcomeBadge outcome={scenario.outcome} />
        </li>
      ))}
    </ul>
  )
}

/** A run while it happens. Everything here was reported by the engine; nothing is estimated. */
export default function LiveRun({ runId, progress, error }) {
  const confirm = useConfirm()
  const toast = useToast()
  const [asked, setAsked] = useState(false)
  const autonomous = progress.workflow_mode === 'autonomous'
  const stopping = asked || progress.cancel_requested
  const capabilities = Object.entries(progress.capabilities || {})
  const stage = STAGES.find(entry => entry.id === progress.stage)

  async function cancel() {
    const agreed = await confirm({
      title: 'Stop this test?',
      body: progress.status === 'queued' ? 'It is still waiting for a free slot, so nothing has been tested yet.' : 'The current browser action is finished first, then the run ends. Results collected until then are kept.',
      action: 'Stop test',
      dismiss: 'Keep running',
      danger: true,
    })
    if (!agreed) return
    setAsked(true)
    try {
      await post(`${runPath(runId)}/cancel`)
    } catch (problem) {
      if (problem.status === 409) return // it has just finished by itself
      setAsked(false)
      toast.error(problem.message)
    }
  }

  return (
    <>
      <PageHeader
        title={nameOf(progress)}
        parents={[['Test Runs', '/runs']]}
        meta={<><RunStatus status={progress.status} /><ModeBadge mode={progress.workflow_mode} /><PageLink url={progress.url} className="truncate">{progress.url}</PageLink><code className="muted">{runId}</code></>}
        actions={<Button icon="stop" onClick={cancel} disabled={stopping} loading={stopping}>{stopping ? 'Stopping' : 'Stop test'}</Button>}
      />
      <p className="sr-only" role="status">{stage ? `${stage.label}.` : ''} {progress.defects ? `${plural(progress.defects, autonomous ? 'possible defect' : 'finding')} so far.` : ''}</p>
      {error && <Notice tone="warn" title="The connection to the server is interrupted">{error.message} The run continues on the server; this page tries again by itself.</Notice>}
      {stopping && <Notice title="Stopping after the current action">A browser action is never cut off halfway, because nobody could tell whether it took effect.</Notice>}

      <section className="board board-live" aria-labelledby="live-title">
        <div className="region live-main">
          <h2 id="live-title" className="sr-only">{progress.status === 'queued' ? 'Waiting for a free slot' : 'Test in progress'}</h2>
          <Lifecycle progress={progress} />
          <Now progress={progress} />
          <Outcomes progress={progress} />
        </div>
        <div className="region live-side"><Ledger progress={progress} /></div>
      </section>

      <div className={autonomous ? 'columns-3' : 'columns-2'}>
        <Panel title={autonomous ? 'Finished scenarios' : 'Finished tests'} flush className="panel-scroll"><FinishedScenarios progress={progress} /></Panel>
        {autonomous && <Panel title="Recovery" flush className="panel-scroll"><RecoveryLog entries={progress.recovery_log || []} /></Panel>}
        <Panel title="Activity" flush className="panel-scroll">
          {progress.events?.length ? (
            <ol className="log">
              {[...progress.events].reverse().map((event, i) => <li key={`${event.time}-${i}`}><time className="num">{formatClock(event.time)}</time><span className="wrap-anywhere">{event.message}</span></li>)}
            </ol>
          ) : <EmptyState compact icon="pulse" title="Nothing has happened yet">What the engine does is listed here, the latest entry first.</EmptyState>}
        </Panel>
      </div>

      {capabilities.length > 0 && (
        <Panel title="Capabilities discovered" description="What the website can do, with the number of places where it was seen.">
          <p className="tags">{capabilities.map(([name, count]) => <Tag key={name}>{humanize(name)} <strong className="num">{count}</strong></Tag>)}</p>
        </Panel>
      )}
    </>
  )
}
