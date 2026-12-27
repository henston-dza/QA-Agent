import { formatNumber } from '../lib/format'
import Readout from './Readout'
import { labelStep, niceTicks } from './scale'
import { usePosition } from './usePointer'
import { useWidth } from '../lib/useWidth'

const TOP = 8
const BOTTOM = 24
const GAP = 2

/** Rounded at the end that shows the value, square where it stands on something. */
function column(x, y, width, height, round) {
  const r = Math.min(round ? 3 : 0, width / 2, height)
  return `M${x} ${y + height}V${y + r}a${r} ${r} 0 0 1 ${r} ${-r}h${width - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}V${y + height}z`
}

/**
 * Amounts over time, divided into parts.
 * ``data``: ``[{ key, label, tick, values: { [series]: number } }]``, ``series``: ``[{ key, label, color }]`` from bottom to top.
 * ``nothing`` names an empty column when a person reads its value.
 */
export default function StackedColumns({ data, series, height = 220, label, nothing = 'No runs' }) {
  const [ref, width] = useWidth()
  const totals = data.map(entry => series.reduce((sum, item) => sum + (entry.values[item.key] || 0), 0))
  const ticks = niceTicks(Math.max(...totals, 0), 4, true)
  const top = ticks[ticks.length - 1]
  const left = 12 + String(formatNumber(top)).length * 7
  const plot = width - left
  const base = height - BOTTOM
  const slot = plot / Math.max(1, data.length)
  const bar = Math.max(2, Math.min(24, slot > 8 ? slot * 0.62 : slot - 1))
  const scale = value => (value / top) * (base - TOP)
  const every = labelStep(data.length, plot, 62)
  const { index, handlers } = usePosition(data.length, x => (x < left ? null : Math.floor((x - left) / slot)))

  return (
    <div className="chart" ref={ref} role="group" aria-label={`${label}. Use the arrow keys to read the values.`} tabIndex={0} {...handlers}>
      <svg width={width} height={height} aria-hidden="true">
        {ticks.map(tick => (
          <g key={tick}>
            <line x1={left} x2={width} y1={base - scale(tick)} y2={base - scale(tick)} className={tick ? 'grid-line' : 'base-line'} />
            <text x={left - 9} y={base - scale(tick) + 4} textAnchor="end" className="tick">{formatNumber(tick)}</text>
          </g>
        ))}
        {data.map((entry, i) => {
          const x = left + i * slot + (slot - bar) / 2
          let y = base
          const visible = series.filter(item => entry.values[item.key] > 0)
          return (
            <g key={entry.key} className={`column ${index !== null && index !== i ? 'is-dimmed' : ''}`}>
              {visible.map((item, n) => {
                const size = Math.max(1.5, scale(entry.values[item.key]) - (n ? GAP : 0))
                y -= size + (n ? GAP : 0)
                return <path key={item.key} d={column(x, y, bar, size, n === visible.length - 1)} fill={item.color} />
              })}
              {i % every === 0 && <text x={left + i * slot + slot / 2} y={height - 6} textAnchor="middle" className="tick">{entry.tick}</text>}
            </g>
          )
        })}
      </svg>
      {index !== null && (
        <Readout
          title={data[index].label}
          x={left + index * slot + slot / 2}
          width={width}
          rows={totals[index] ? [...series].reverse().filter(item => data[index].values[item.key]).map(item => ({ label: item.label, color: item.color, value: formatNumber(data[index].values[item.key]) })) : [{ label: nothing, value: 0 }]}
        />
      )}
    </div>
  )
}
