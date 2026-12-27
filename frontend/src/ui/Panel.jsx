import { useId } from 'react'

/** The one container of the design system. ``flush`` removes the padding for tables and lists. */
export default function Panel({ title, description, actions, children, footer, flush = false, className = '', as: Tag = 'section', level = 2, ...rest }) {
  const id = useId()
  const Heading = `h${level}`
  return (
    <Tag className={`panel ${flush ? 'panel-flush' : ''} ${className}`} aria-labelledby={title ? id : undefined} {...rest}>
      {(title || actions) && (
        <header className="panel-head">
          <div className="panel-titles">
            {title && <Heading id={id} className="panel-title">{title}</Heading>}
            {description && <p className="panel-description">{description}</p>}
          </div>
          {actions && <div className="panel-actions">{actions}</div>}
        </header>
      )}
      <div className="panel-body">{children}</div>
      {footer && <footer className="panel-foot">{footer}</footer>}
    </Tag>
  )
}

/** Facts as name and value, aligned like a data sheet. ``items`` are ``[name, value]``; empty values are left out. */
export function KeyValue({ items, className = '' }) {
  return (
    <dl className={`kv ${className}`}>
      {items.filter(([, value]) => value || value === 0).map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

/** One figure with its meaning. ``note`` says what the figure refers to. */
export function Stat({ label, value, note, tone = '', size = 'md' }) {
  return (
    <div className={`stat stat-${size} ${tone ? `tone-${tone}` : ''}`}>
      <span className="stat-label">{label}</span>
      <span className="stat-value">{value}</span>
      {note && <span className="stat-note">{note}</span>}
    </div>
  )
}
