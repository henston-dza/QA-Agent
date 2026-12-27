import { useState } from 'react'
import { IconButton, Panel } from '../ui'

/**
 * A chart with its title and a table that holds the same numbers.
 * ``table``: ``{ columns: ['Day', 'Runs'], rows: [['1 Dec', 4]] }``.
 */
export default function ChartFrame({ title, description, legend, table, children, actions, busy = false, className = '' }) {
  const [asTable, setAsTable] = useState(false)
  return (
    <Panel
      title={title}
      description={description}
      className={`chart-panel ${className}`}
      aria-busy={busy || undefined}
      actions={
        <>
          {actions}
          <IconButton label={asTable ? 'Show as chart' : 'Show as table'} icon={asTable ? 'overview' : 'table'} size="sm" aria-pressed={asTable} onClick={() => setAsTable(value => !value)} />
        </>
      }
    >
      {asTable ? (
        <div className="chart-table">
          <table className="table">
            <caption className="sr-only">{title}</caption>
            <thead><tr>{table.columns.map((name, i) => <th key={name} scope="col" className={i ? 'is-right' : ''}>{name}</th>)}</tr></thead>
            <tbody>{table.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j} className={j ? 'is-right num' : ''}>{cell}</td>)}</tr>)}</tbody>
          </table>
        </div>
      ) : (
        <>
          {legend && <Legend items={legend} />}
          {children}
        </>
      )}
    </Panel>
  )
}

/** ``items``: ``[{ label, color, value? }]`` */
export function Legend({ items }) {
  return (
    <ul className="legend">
      {items.map(item => (
        <li key={item.label}>
          <i style={{ background: item.color }} aria-hidden="true" />
          {item.label}
          {item.value !== undefined && <strong className="num">{item.value}</strong>}
        </li>
      ))}
    </ul>
  )
}
