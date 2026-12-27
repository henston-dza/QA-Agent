import { Link } from 'react-router'
import { formatNumber } from '../lib/format'
import { OUTCOME, OUTCOME_ORDER } from '../lib/status'
import { Tooltip } from '../ui'

export const OUTCOME_COLOR = { passed: 'var(--pass)', failed: 'var(--fail)', blocked: 'var(--warn)', inconclusive: 'var(--slate)', not_run: 'var(--line-strong)', skipped: 'var(--line-strong)', error: 'var(--fail)' }

/** Ranked or ordered amounts on one baseline. ``rows``: ``[{ key, label, value, color?, note?, to? }]``. */
export function BarList({ rows, format = formatNumber, label }) {
  const max = Math.max(...rows.map(row => row.value), 1)
  return (
    <ul className="bar-list" aria-label={label}>
      {rows.map(row => {
        const content = (
          <>
            <span className="bar-name">{row.label}</span>
            <span className="bar-track" aria-hidden="true">{row.value > 0 && <i style={{ width: `${(row.value / max) * 100}%`, background: row.color || 'var(--accent-mark)' }} />}</span>
            <span className="bar-value num">{format(row.value)}</span>
            {row.note && <span className="bar-note">{row.note}</span>}
          </>
        )
        return <li key={row.key}>{row.to ? <Link to={row.to}>{content}</Link> : <div>{content}</div>}</li>
      })}
    </ul>
  )
}

export function outcomeText(counts) {
  return OUTCOME_ORDER.filter(key => counts?.[key]).map(key => `${counts[key]} ${OUTCOME[key].label.toLowerCase()}`).join(', ')
}

/** How the scenarios of a run ended, as one thin bar. The text beside it carries the numbers. */
export function OutcomeBar({ counts, width }) {
  const parts = OUTCOME_ORDER.filter(key => counts?.[key])
  if (!parts.length) return <span className="muted">–</span>
  return (
    <Tooltip label={outcomeText(counts)}>
      <span className="segments" role="img" aria-label={outcomeText(counts)} style={{ width }}>
        {parts.map(key => <i key={key} style={{ flexGrow: counts[key], background: OUTCOME_COLOR[key] }} />)}
      </span>
    </Tooltip>
  )
}

/**
 * One pillar per scenario: the signature of a run. ``items``: ``[{ id, name, outcome }]``.
 * ``current`` marks the scenario that is running; planned ones are outlined.
 */
export function Pillars({ items, current, label, size = 'md' }) {
  return (
    <div className={`pillars pillars-${size}`} role="img" aria-label={label}>
      {items.map(item => (
        <Tooltip key={item.id} label={`${item.name}: ${item.id === current ? 'running' : (OUTCOME[item.outcome]?.label || 'Planned').toLowerCase()}`}>
          <i className={`pillar ${item.id === current ? 'is-current' : ''} ${item.outcome && item.outcome !== 'not_run' ? `is-${item.outcome}` : ''}`} />
        </Tooltip>
      ))}
    </div>
  )
}

const percent = value => `${Number(value).toLocaleString(undefined, { maximumFractionDigits: 1 })}%`

/** One share of a whole, or a score of at most 100. */
export function Meter({ label, value, note, format = percent }) {
  const known = value !== null && value !== undefined
  return (
    <div className="meter">
      <div className="meter-head">
        <span>{label}</span>
        <strong className="num">{known ? format(value) : '–'}</strong>
      </div>
      <div className="meter-track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={known ? Math.round(value) : 0} aria-valuetext={known ? format(value) : 'Not measured'}>
        {known && <div className="meter-fill" style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />}
      </div>
      {note && <span className="muted xsmall">{note}</span>}
    </div>
  )
}
