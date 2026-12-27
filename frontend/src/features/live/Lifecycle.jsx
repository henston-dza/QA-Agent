import { formatDuration, plural } from '../../lib/format'
import { ACTIVITY, STAGES } from '../../lib/status'

/** The engine measures stages to a tenth of a second. */
const spentText = seconds => (seconds < 0.1 ? 'under 0.1 s' : seconds < 1 ? `${seconds.toFixed(1)} s` : formatDuration(seconds))

function noteOf(stage, progress) {
  if (stage === 'executing') return ACTIVITY[progress.activity] || (progress.scenarios_total ? `${progress.scenarios_done} of ${progress.scenarios_total}` : 'Starting')
  if (stage === 'exploring' && progress.pages_explored) return plural(progress.pages_explored, 'page')
  return 'In progress'
}

/**
 * The stages of a run, drawn from the times the engine recorded. A bar only fills up where the engine
 * knows the whole amount, which is the case for scenarios; otherwise it just shows that work goes on.
 */
export default function Lifecycle({ progress }) {
  const spent = new Map()
  for (const entry of progress.stages || []) spent.set(entry.stage, (spent.get(entry.stage) || 0) + entry.duration_s)
  const current = STAGES.findIndex(stage => stage.id === progress.stage)
  const shown = STAGES.filter(stage => stage.id !== 'queued' || progress.stage === 'queued' || spent.get('queued') >= 1)

  return (
    <ol className="lifecycle" aria-label="Stages of the run">
      {shown.map(stage => {
        const index = STAGES.indexOf(stage)
        const state = index === current ? 'current' : index > current ? 'ahead' : spent.has(stage.id) ? 'done' : 'skipped'
        const share = state === 'current' && stage.id === 'executing' && progress.scenarios_total ? progress.scenarios_done / progress.scenarios_total : null
        return (
          <li key={stage.id} className={`is-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
            <span className={`lifecycle-bar ${share === null ? '' : 'is-measured'}`} aria-hidden="true"><i style={share === null ? undefined : { width: `${share * 100}%` }} /></span>
            <span className="lifecycle-name">{stage.label}</span>
            <span className="lifecycle-note num">
              {state === 'current' ? noteOf(stage.id, progress) : state === 'done' ? spentText(spent.get(stage.id)) : state === 'skipped' ? 'Not needed' : <span className="sr-only">Not started</span>}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
