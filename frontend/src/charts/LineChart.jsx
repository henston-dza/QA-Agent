import Readout from './Readout'
import { labelStep, niceTicks } from './scale'
import { usePosition } from './usePointer'
import { useWidth } from '../lib/useWidth'

const TOP = 14
const BOTTOM = 24

/**
 * One measure over time. ``data``: ``[{ key, label, tick, value }]``; ``value: null`` leaves a gap, it is not drawn as zero.
 */
export default function LineChart({ data, format, height = 200, label, name, color = 'var(--accent-mark)' }) {
  const [ref, width] = useWidth()
  const known = data.filter(point => point.value !== null)
  const ticks = niceTicks(Math.max(...known.map(point => point.value), 0), 3)
  const top = ticks[ticks.length - 1]
  const left = 14 + Math.max(...ticks.map(tick => String(format(tick)).length)) * 6.6
  const right = 18
  const plot = width - left - right
  const base = height - BOTTOM
  const x = i => left + (data.length === 1 ? plot / 2 : (i * plot) / (data.length - 1))
  const y = value => base - (value / top) * (base - TOP)
  const every = labelStep(data.length, plot, 66)
  const { index, handlers } = usePosition(data.length, position => {
    const nearest = Math.round(((position - left) / plot) * (data.length - 1))
    return Number.isFinite(nearest) ? nearest : 0
  })

  // Consecutive known points form one stretch of the line.
  const stretches = []
  data.forEach((point, i) => {
    if (point.value === null) return
    if (i && data[i - 1].value !== null) stretches[stretches.length - 1].push(i)
    else stretches.push([i])
  })
  const last = data.findLastIndex(point => point.value !== null)
  const line = indices => indices.map((i, n) => `${n ? 'L' : 'M'}${x(i).toFixed(1)} ${y(data[i].value).toFixed(1)}`).join('')

  return (
    <div className="chart" ref={ref} role="group" aria-label={`${label}. Use the arrow keys to read the values.`} tabIndex={0} {...handlers}>
      <svg width={width} height={height} aria-hidden="true">
        {ticks.map(tick => (
          <g key={tick}>
            <line x1={left} x2={width - right} y1={y(tick)} y2={y(tick)} className={tick ? 'grid-line' : 'base-line'} />
            <text x={left - 9} y={y(tick) + 4} textAnchor="end" className="tick">{format(tick)}</text>
          </g>
        ))}
        {stretches.map(indices => (
          <g key={indices[0]}>
            {indices.length > 1 && <path d={`${line(indices)}L${x(indices[indices.length - 1])} ${base}L${x(indices[0])} ${base}z`} fill={color} opacity="0.1" />}
            {indices.length > 1 ? <path d={line(indices)} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" /> : <circle cx={x(indices[0])} cy={y(data[indices[0]].value)} r="3" fill={color} />}
          </g>
        ))}
        {data.map((point, i) => i % every === 0 && <text key={point.key} x={x(i)} y={height - 6} textAnchor="middle" className="tick">{point.tick}</text>)}
        {index === null && last >= 0 && <circle cx={x(last)} cy={y(data[last].value)} r="4.5" fill={color} className="ringed" />}
        {index !== null && (
          <g>
            <line x1={x(index)} x2={x(index)} y1={TOP - 6} y2={base} className="cross-line" />
            {data[index].value !== null && <circle cx={x(index)} cy={y(data[index].value)} r="4.5" fill={color} className="ringed" />}
          </g>
        )}
      </svg>
      {index !== null && <Readout title={data[index].label} x={x(index)} width={width} rows={[{ label: data[index].value === null ? 'No value' : name, color: data[index].value === null ? undefined : color, value: data[index].value === null ? '–' : format(data[index].value) }]} />}
    </div>
  )
}
