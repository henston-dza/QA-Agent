import { useWidth } from '../lib/useWidth'
import { IconButton } from './Button'
import { Select } from './Field'
import Icon from './Icon'

/** With less room than this the columns stand closer together. */
const TIGHT = 1060

/** Sorting where there are no column headings to press. */
function SortChoice({ columns, sort, onSort }) {
  const rising = sort.order === 'asc'
  return (
    <div className="table-sort">
      <label><span>Sort by</span><Select value={sort.key} onChange={event => onSort({ key: event.target.value, order: 'desc' })} options={columns.filter(column => column.sort).map(column => [column.sort, column.label])} /></label>
      <IconButton label={rising ? 'Reverse the order, now rising' : 'Reverse the order, now falling'} icon={rising ? 'arrow-up' : 'arrow-down'} variant="secondary" onClick={() => onSort({ ...sort, order: rising ? 'desc' : 'asc' })} />
    </div>
  )
}

/**
 * ``columns``: ``[{ key, label, render(row), align?, sort?, className?, hideLabel?, from? }]``.
 * With less room than ``records`` pixels each row becomes a small record in which every value stands under its column name.
 * ``from`` leaves a less important column out of a table that has less room than that.
 */
export function Table({ columns: every, rows, rowKey, caption, sort, onSort, rowClass, className = '', records = 640 }) {
  const [ref, room] = useWidth()
  const asRecords = room < records
  const columns = asRecords ? every : every.filter(column => !column.from || room >= column.from)
  return (
    <div className={`table-wrap ${room < TIGHT ? 'is-tight' : ''} ${className}`} ref={ref}>
      {asRecords && onSort && <SortChoice columns={every} sort={sort} onSort={onSort} />}
      <table className={`table ${asRecords ? 'table-records' : ''}`}>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map(column => {
              const active = sort?.key === column.sort
              return (
                <th key={column.key} scope="col" className={column.align === 'right' ? 'is-right' : ''} aria-sort={column.sort && active ? (sort.order === 'asc' ? 'ascending' : 'descending') : undefined}>
                  {column.sort ? (
                    <button type="button" className={`th-sort ${active ? 'is-active' : ''}`} onClick={() => onSort({ key: column.sort, order: active && sort.order === 'desc' ? 'asc' : 'desc' })}>
                      {column.label}
                      <Icon name={active ? (sort.order === 'asc' ? 'arrow-up' : 'arrow-down') : 'sort'} size={13} />
                    </button>
                  ) : column.hideLabel ? <span className="sr-only">{column.label}</span> : column.label}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={rowKey ? rowKey(row, index) : index} className={rowClass?.(row) || ''}>
              {columns.map(column => (
                <td key={column.key} data-label={column.hideLabel ? undefined : column.label} className={`${column.align === 'right' ? 'is-right num' : ''} ${column.className || ''}`}>{column.render(row, index)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function Pagination({ offset, limit, total, onChange, noun = 'entries' }) {
  if (total <= limit && offset === 0) return <p className="pagination muted num">{total.toLocaleString()} {noun}</p>
  const last = Math.min(offset + limit, total)
  return (
    <nav className="pagination" aria-label="Pages">
      <span className="muted num">{total ? `${(offset + 1).toLocaleString()}–${last.toLocaleString()} of ${total.toLocaleString()} ${noun}` : `No ${noun}`}</span>
      <span className="row">
        <IconButton label="Previous page" icon="chevron-left" variant="secondary" size="sm" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))} />
        <IconButton label="Next page" icon="chevron-right" variant="secondary" size="sm" disabled={last >= total} onClick={() => onChange(offset + limit)} />
      </span>
    </nav>
  )
}
