import { Button } from './Button'
import Icon from './Icon'
import { Mark } from '../brand/Logo'

export function Skeleton({ width = '100%', height = 14, className = '' }) {
  return <span className={`skeleton ${className}`} style={{ width, height }} aria-hidden="true" />
}

/** Placeholder in the shape of what is loading. */
export function LoadingBlock({ label = 'Loading', lines = 4, height }) {
  return (
    <div className="loading" role="status">
      <span className="sr-only">{label}</span>
      {height ? <Skeleton height={height} /> : Array.from({ length: lines }, (_, i) => <Skeleton key={i} width={`${94 - ((i * 17) % 38)}%`} />)}
    </div>
  )
}

export function EmptyState({ icon, title, children, action, compact = false }) {
  return (
    <div className={`empty ${compact ? 'empty-compact' : ''}`}>
      <span className="empty-mark" aria-hidden="true">{icon ? <Icon name={icon} size={22} /> : <Mark size={30} mono />}</span>
      <p className="empty-title">{title}</p>
      {children && <div className="empty-text">{children}</div>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  )
}

export function ErrorState({ error, onRetry, title = 'This could not be loaded', compact = false }) {
  return (
    <div className={`empty empty-error ${compact ? 'empty-compact' : ''}`} role="alert">
      <span className="empty-mark" aria-hidden="true"><Icon name="alert" size={22} /></span>
      <p className="empty-title">{title}</p>
      <div className="empty-text">{error?.message || String(error)}</div>
      {onRetry && <div className="empty-action"><Button icon="refresh" onClick={onRetry}>Try again</Button></div>}
    </div>
  )
}

/** A message inside a page: what happened, why it matters, what to do. */
export function Notice({ tone = 'info', title, children, action }) {
  return (
    <div className={`notice notice-${tone}`} role={tone === 'fail' ? 'alert' : undefined}>
      <Icon name={{ info: 'info', warn: 'alert', fail: 'x-circle', pass: 'check-circle', safe: 'shield' }[tone]} size={18} />
      <div className="notice-text">
        {title && <p className="notice-title">{title}</p>}
        {children && <div>{children}</div>}
      </div>
      {action}
    </div>
  )
}
