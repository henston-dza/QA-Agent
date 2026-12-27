/** The values at one position. Announced to screen readers while moving with the arrow keys. */
export default function Readout({ title, rows, x, width }) {
  const right = x > width / 2
  return (
    <div className="readout" role="status" style={right ? { right: width - x + 14 } : { left: x + 14 }}>
      <p className="readout-title">{title}</p>
      {rows.map(row => (
        <p key={row.label} className="readout-row">
          {row.color && <i style={{ background: row.color }} aria-hidden="true" />}
          <strong className="num">{row.value}</strong>
          <span>{row.label}</span>
        </p>
      ))}
    </div>
  )
}
