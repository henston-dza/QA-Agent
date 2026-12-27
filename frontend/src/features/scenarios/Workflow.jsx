import { formatMs, plural } from '../../lib/format'
import { recoveryVerdict, strategyLabel } from '../../lib/status'
import { Icon, Tag } from '../../ui'
import { conditionLabel, workflowOf } from './steps'

const STATES = {
  passed: { icon: 'check', label: 'Passed' },
  failed: { icon: 'close', label: 'Failed' },
  blocked: { icon: 'lock', label: 'Blocked' },
  skipped: { icon: 'minus-circle', label: 'Skipped' },
  not_run: { icon: null, label: 'Not carried out' },
  not_needed: { icon: null, label: 'Not needed' },
}

function Checks({ step }) {
  const checks = step.result?.checks || []
  if (checks.length) {
    return (
      <ul className="checks">
        {checks.map((check, i) => (
          <li key={i} className={check.passed ? 'is-passed' : 'is-failed'}>
            <Icon name={check.passed ? 'check' : 'close'} size={13} />
            <span><span className="sr-only">{check.passed ? 'Met: ' : 'Not met: '}</span>{check.evidence || conditionLabel(check.condition)}</span>
          </li>
        ))}
      </ul>
    )
  }
  if (step.result?.message) return <p className="flow-note">{step.result.message}</p>
  if (!step.result && step.expects?.length) return <p className="flow-note">Expects: {step.expects.map(conditionLabel).join(', ')}</p>
  return null
}

/**
 * The steps of a scenario as they depend on each other. Steps follow the rail; an alternative branches
 * off from the step it can replace, and steps that a recovery added are marked as such.
 */
export default function Workflow({ scenario }) {
  const steps = workflowOf(scenario)
  if (!steps.length) return <ol className="list">{(scenario.steps || []).map((step, i) => <li key={i}>{step}</li>)}</ol>
  return (
    <ol className="flow" aria-label={`Workflow with ${plural(steps.length, 'step')}`}>
      {steps.map(step => {
        const state = STATES[step.state] || STATES.not_run
        const verdict = step.attempt && recoveryVerdict(step.attempt)
        const recovered = verdict === 'recovered'
        return (
          <li key={step.step_id} className={`flow-step is-${step.state} ${step.alternativeTo ? 'is-branch' : ''}`}>
            <span className="flow-mark" aria-hidden="true">{state.icon ? <Icon name={state.icon} size={12} /> : <i />}</span>
            <div className="flow-body">
              <p className="flow-head">
                <span className="flow-name"><span className="muted num">{step.number}</span> {step.name || step.action}</span>
                <span className="flow-side">
                  <span className="sr-only">{state.label}</span>
                  {step.state === 'not_needed' && <span aria-hidden="true">Not needed</span>}
                  {step.result?.duration_ms !== undefined && <span className="num">{formatMs(step.result.duration_ms)}</span>}
                </span>
              </p>
              {(step.replaces || step.addedByRecovery || step.after.length > 0 || step.result?.located_by) && (
                <p className="flow-tags">
                  {step.replaces && <Tag icon="adaptive">Alternative to step {step.replaces}</Tag>}
                  {step.addedByRecovery && <Tag icon="adaptive">Added by recovery</Tag>}
                  {step.after.length > 0 && <Tag>After {step.after.length > 1 ? 'steps' : 'step'} {step.after.join(' and ')}</Tag>}
                  {step.result?.located_by && <span className="muted">Found by {step.result.located_by}</span>}
                </p>
              )}
              <Checks step={step} />
              {step.attempt && (
                <p className={`flow-recovery ${recovered ? 'is-recovered' : ''}`}>
                  <Icon name={recovered ? 'adaptive' : 'info'} size={14} />
                  <span>
                    First attempt failed: {step.attempt.analysis.why} {recovered ? `Recovered with ${strategyLabel(step.attempt.strategy).toLowerCase()}.` : verdict === 'did_not_help' ? `${strategyLabel(step.attempt.strategy)} did not help.` : 'No recovery was carried out.'}
                  </span>
                </p>
              )}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

/** The same workflow as a row of small marks, to compare scenarios at a glance. */
export function StepTrack({ scenario }) {
  const steps = workflowOf(scenario).filter(step => step.state !== 'not_needed')
  if (!steps.length) return null
  const done = steps.filter(step => step.state === 'passed').length
  return (
    <span className="step-track" role="img" aria-label={`${done} of ${plural(steps.length, 'step')} passed`}>
      {steps.map(step => <i key={step.step_id} className={`is-${step.state}`} />)}
    </span>
  )
}
