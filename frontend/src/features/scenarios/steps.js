/**
 * Bring the plan of a scenario and what really happened together.
 *
 * The plan (``workflow_steps``) holds dependencies and alternatives; ``step_results`` holds what was
 * carried out, including steps that a recovery added; ``recovery_attempts`` names steps that failed first.
 */
export function workflowOf(scenario) {
  const results = scenario.step_results || []
  const attempts = scenario.recovery_attempts || []
  const planned = scenario.workflow_steps?.length
    ? scenario.workflow_steps
    : results.filter(step => !step.recovery).map(step => ({ step_id: step.step_id, name: step.name, action: step.action, depends_on: step.depends_on || [], alternatives: [], expects: [] }))
  const resultOf = new Map(results.map(step => [step.step_id, step]))
  const attemptOf = new Map(attempts.map(entry => [entry.step_id, entry]))
  const alternativeTo = new Map(planned.flatMap(step => (step.alternatives || []).map(id => [id, step.step_id])))
  const plannedIds = new Set(planned.map(step => step.step_id))
  const added = results.filter(step => !plannedIds.has(step.step_id))

  const steps = []
  for (const step of planned) {
    const result = resultOf.get(step.step_id)
    for (const extra of added) {
      if ((result?.depends_on || []).includes(extra.step_id)) steps.push({ ...extra, state: extra.status, result: extra, addedByRecovery: true, depends_on: extra.depends_on || [] })
    }
    const attempt = attemptOf.get(step.step_id)
    let state = result?.status
    if (!state) state = attempt ? 'failed' : alternativeTo.has(step.step_id) && results.length ? 'not_needed' : 'not_run'
    steps.push({ ...step, state, result, attempt, alternativeTo: alternativeTo.get(step.step_id) })
  }
  const shown = new Set(steps.map(step => step.step_id))
  for (const extra of added) if (!shown.has(extra.step_id)) steps.push({ ...extra, state: extra.status, result: extra, addedByRecovery: true, depends_on: extra.depends_on || [] })

  const numbers = new Map(steps.map((step, index) => [step.step_id, index + 1]))
  return steps.map((step, index) => {
    const needs = (step.depends_on || []).map(id => numbers.get(id)).filter(Boolean)
    const previous = steps.slice(0, index).findLast(other => !other.alternativeTo)
    return {
      ...step,
      number: index + 1,
      replaces: step.alternativeTo ? numbers.get(step.alternativeTo) : null,
      // Only worth saying when it is not simply the step before.
      after: step.alternativeTo || (needs.length === 1 && previous && needs[0] === numbers.get(previous.step_id)) || (!needs.length && index === 0) ? [] : needs,
    }
  })
}

const CONDITIONS = {
  destination_reached: 'the right address',
  page_ok: 'a page without errors',
  no_page_errors: 'no script errors',
  form_rejected: 'the form refuses the input',
  form_accepted: 'the form accepts the input',
  error_communicated: 'an understandable error',
  input_holds: 'the field keeps the value',
  signed_in: 'a signed-in session',
  sign_in_rejected: 'a refused sign-in',
  results_for: 'matching results',
  no_match_handled: 'a clear answer without results',
  items_reordered: 'a new order',
  dialog_open: 'the dialog in the right state',
  state_changed: 'a visible change',
  control_state: 'the control in the right state',
}

export function conditionLabel(name) {
  return CONDITIONS[name] || String(name || '').replace(/_/g, ' ')
}
