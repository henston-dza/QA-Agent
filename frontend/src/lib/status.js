/**
 * What the states of the backend mean to a person. Every state has a word, an icon and a tone,
 * so colour never carries the meaning alone. Unknown values are shown as they are.
 */
import { humanize } from './format'

export const RUN_STATUS = {
  queued: { label: 'Queued', icon: 'clock', tone: 'neutral' },
  running: { label: 'Running', icon: 'pulse', tone: 'accent' },
  completed: { label: 'Completed', icon: 'check-circle', tone: 'pass' },
  blocked: { label: 'Blocked', icon: 'shield', tone: 'warn', hint: 'Nothing could be tested: the website was not available, or safety rules did not allow it.' },
  failed: { label: 'Failed', icon: 'x-circle', tone: 'fail', hint: 'The run got through, but no scenario passed.' },
  error: { label: 'Stopped', icon: 'alert', tone: 'fail', hint: 'The run ended early because of an error.' },
  cancelled: { label: 'Cancelled', icon: 'minus-circle', tone: 'neutral' },
}

export const OUTCOME = {
  passed: { label: 'Passed', icon: 'check-circle', tone: 'pass' },
  failed: { label: 'Failed', icon: 'x-circle', tone: 'fail' },
  blocked: { label: 'Blocked', icon: 'shield', tone: 'warn', hint: 'Not carried out because a safety rule applies.' },
  inconclusive: { label: 'Inconclusive', icon: 'question-circle', tone: 'neutral', hint: 'It ran, but the result does not allow a verdict.' },
  not_run: { label: 'Not run', icon: 'minus-circle', tone: 'neutral' },
  skipped: { label: 'Skipped', icon: 'minus-circle', tone: 'neutral' },
  pending: { label: 'Pending', icon: 'clock', tone: 'neutral' },
  running: { label: 'Running', icon: 'pulse', tone: 'accent' },
  error: { label: 'Error', icon: 'alert', tone: 'fail' },
  unsupported: { label: 'Unsupported', icon: 'minus-circle', tone: 'neutral' },
}

/** In the order in which they are drawn side by side. */
export const OUTCOME_ORDER = ['passed', 'inconclusive', 'blocked', 'failed', 'not_run']

export const SEVERITY = {
  critical: { label: 'Critical', level: 4, tone: 'fail' },
  high: { label: 'High', level: 3, tone: 'serious' },
  medium: { label: 'Medium', level: 2, tone: 'warn' },
  low: { label: 'Low', level: 1, tone: 'neutral' },
  informational: { label: 'Informational', level: 0, tone: 'neutral' },
}
export const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'informational']
export const severityOf = value => SEVERITY[String(value || '').toLowerCase()] || { label: humanize(value) || 'Unrated', level: 0, tone: 'neutral' }

/** How certain a finding is. Only ``confirmed_defect`` may be called a defect of the website. */
export const CLASSIFICATION = {
  confirmed_defect: { label: 'Confirmed defect', short: 'Confirmed', icon: 'bugs', tone: 'fail', hint: 'Observed again when it was repeated.' },
  suspected_defect: { label: 'Suspected defect', short: 'Suspected', icon: 'question-circle', tone: 'warn', hint: 'Evidence exists, but it was not confirmed. Check it before acting on it.' },
  unclassified: { label: 'Unverified finding', short: 'Unverified', icon: 'info', tone: 'neutral', hint: 'Reported by an exploratory run, which does not repeat observations to confirm them.' },
  inconclusive: { label: 'Inconclusive', short: 'Inconclusive', icon: 'minus-circle', tone: 'neutral', hint: 'The observation does not allow a verdict.' },
}
export const classificationOf = value => CLASSIFICATION[value || 'unclassified'] || { label: humanize(value), short: humanize(value), icon: 'info', tone: 'neutral' }

/** Observations that are not defects of the website. */
export const ISSUE_CLASS = {
  test_execution_failure: 'The agent could not act',
  environment_issue: 'Environment',
  policy_limitation: 'Safety rule',
  unsupported: 'Not supported',
  inconclusive: 'Inconclusive',
  third_party: 'Third party',
}

export const RECOVERY = {
  recovered: { label: 'Recovery successful', icon: 'check-circle', tone: 'pass' },
  did_not_help: { label: 'Recovery unsuccessful', icon: 'x-circle', tone: 'fail' },
  refused: { label: 'Refused for safety', icon: 'shield', tone: 'warn' },
  not_attempted: { label: 'Not attempted', icon: 'minus-circle', tone: 'neutral' },
}

/** The verdict of one recovery entry, taken only from what the engine recorded. */
export function recoveryVerdict(entry) {
  if (entry.outcome === 'recovered' || entry.outcome === 'did_not_help') return entry.outcome
  return entry.analysis?.safe_to_retry === false ? 'refused' : 'not_attempted'
}

/** What stands beside the number of recoveries of a run. A failed step that was not repeated, for example for safety, did need one. */
export function recoveryNote({ attempted, attempts }) {
  if (attempted) return 'successful'
  return attempts.length ? 'none carried out' : 'none needed'
}

/** How the recovery of a workflow ended in runs of earlier versions, which stored one record for each workflow. */
const ORCHESTRATION = {
  in_progress: { label: 'No result', icon: 'question-circle', tone: 'neutral', text: 'The run ended before a result was stored.' },
  partial_success: { label: 'Partly successful', icon: 'minus-circle', tone: 'warn', text: 'Only a part of the workflow reached its goal.' },
  blocked: { label: 'Blocked', icon: 'shield', tone: 'warn', text: 'The workflow was stopped before it was finished.' },
  quarantined: { label: 'Quarantined', icon: 'shield', tone: 'warn', text: 'It is not certain what an action changed on the website, so it was not repeated.' },
  exhausted: { label: 'Limit reached', icon: 'clock', tone: 'warn', text: 'The permitted number of attempts was used up.' },
}

export function orchestrationVerdict({ status, strategy_history: attempts = [] }) {
  if (status === 'success') {
    return attempts.length
      ? { ...RECOVERY.recovered, text: 'The workflow reached its goal after it had been adapted.' }
      : { label: 'No recovery needed', icon: 'check-circle', tone: 'pass', text: 'Every step of the workflow worked as planned.' }
  }
  if (status === 'safe_failure') {
    return attempts.length
      ? { ...RECOVERY.did_not_help, text: 'The workflow was adapted, but did not reach its goal.' }
      : { ...RECOVERY.not_attempted, text: 'A step failed, and no strategy was suitable and safe.' }
  }
  return ORCHESTRATION[status] || { label: humanize(status) || 'No result', icon: 'question-circle', tone: 'neutral' }
}

/** What became of one attempt in these runs. */
export const ATTEMPT = {
  passed: { label: 'Successful', icon: 'check-circle', tone: 'pass' },
  success: { label: 'Successful', icon: 'check-circle', tone: 'pass' },
  failed: { label: 'Unsuccessful', icon: 'x-circle', tone: 'fail' },
  rejected: { label: 'Rejected', icon: 'shield', tone: 'warn', hint: 'Not carried out: it did not pass the checks before its use.' },
  adopted: { label: 'Applied', icon: 'check', tone: 'neutral', hint: 'The workflow was changed. No result was stored for this attempt alone.' },
}

export const STRATEGY = {
  dynamic_settling: { label: 'Dynamic settling', text: 'Wait until the page has finished changing, then look again.' },
  selector_substitution: { label: 'Alternative selector', text: 'Find the same control through another, verified locator.' },
  ephemeral_obstruction_mitigation: { label: 'Obstruction handling', text: 'Close an overlay that covers the control.' },
  alternative_navigation_path: { label: 'Navigation recovery', text: 'Reach the same page on another known route.' },
  alternative_step_fallback: { label: 'Equivalent step', text: 'Use another control with the same purpose.' },
}
export const strategyLabel = id => STRATEGY[id]?.label || humanize(id)

export const MODE = {
  autonomous: { label: 'Autonomous', icon: 'adaptive' },
  exploratory: { label: 'Exploratory', icon: 'discovery' },
}

/** The stages a run reports, in order. ``modes`` says where a stage does something of its own. */
export const STAGES = [
  { id: 'queued', label: 'Queued', text: 'Waiting for a free slot' },
  { id: 'preparing', label: 'Initialising', text: 'Safety checks and browser start' },
  { id: 'exploring', label: 'Exploring website', text: 'Pages, controls and capabilities' },
  { id: 'generating', label: 'Generating scenarios', text: 'Tests derived from what was found' },
  { id: 'executing', label: 'Executing workflows', text: 'Each step is carried out and checked' },
  { id: 'verifying', label: 'Confirming results', text: 'Second look at single observations' },
  { id: 'reporting', label: 'Generating report', text: 'Evidence, coverage and exports' },
]

/** What the engine does besides carrying out steps, as it reports it. */
export const ACTIVITY = {
  analysing: 'Analysing failure',
  recovering: 'Attempting recovery',
  repeating: 'Repeating to confirm',
}
