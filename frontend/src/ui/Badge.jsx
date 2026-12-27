import Icon from './Icon'
import Tooltip from './Tooltip'
import { humanize } from '../lib/format'
import { classificationOf, MODE, OUTCOME, RECOVERY, RUN_STATUS, severityOf } from '../lib/status'

/** A state: icon in the state's colour, word in the text colour. */
export function Badge({ tone = 'neutral', icon, children, hint, strong = false }) {
  const badge = (
    <span className={`badge tone-${tone} ${strong ? 'badge-strong' : ''}`} tabIndex={hint ? 0 : undefined}>
      {icon && <Icon name={icon} size={14} />}
      {children}
    </span>
  )
  return hint ? <Tooltip label={hint}>{badge}</Tooltip> : badge
}

const known = (map, value) => map[value] || { label: humanize(value) || 'Unknown', icon: 'question-circle', tone: 'neutral' }

export function RunStatus({ status, hint = true }) {
  const state = known(RUN_STATUS, status)
  return <Badge tone={state.tone} icon={state.icon} hint={hint ? state.hint : undefined}>{state.label}</Badge>
}

export function OutcomeBadge({ outcome, hint = false }) {
  const state = known(OUTCOME, outcome)
  return <Badge tone={state.tone} icon={state.icon} hint={hint ? state.hint : undefined}>{state.label}</Badge>
}

/** Confirmed defects are filled, everything less certain is outlined. */
export function ClassificationBadge({ value, hint = false }) {
  const state = classificationOf(value)
  return <Badge tone={state.tone} icon={state.icon} hint={hint ? state.hint : undefined} strong={value === 'confirmed_defect'}>{state.label}</Badge>
}

export function RecoveryBadge({ verdict }) {
  const state = known(RECOVERY, verdict)
  return <Badge tone={state.tone} icon={state.icon}>{state.label}</Badge>
}

export function ModeBadge({ mode }) {
  const state = MODE[mode] || { label: humanize(mode), icon: 'page' }
  return <span className="mode"><Icon name={state.icon} size={14} />{state.label}</span>
}

/** Four small pillars; the number of filled ones is the severity, so the order is visible without colour. */
export function Severity({ value, labelled = true }) {
  const state = severityOf(value)
  return (
    <span className={`severity tone-${state.tone}`}>
      <span className="severity-bars" aria-hidden="true">{[1, 2, 3, 4].map(step => <i key={step} className={step <= state.level ? 'is-on' : ''} />)}</span>
      {labelled ? state.label : <span className="sr-only">{state.label}</span>}
    </span>
  )
}

export function Tag({ children, icon, mono = false }) {
  return <span className={`tag ${mono ? 'mono' : ''}`}>{icon && <Icon name={icon} size={13} />}{children}</span>
}
