function pageLabel(rawUrl) {
  try {
    const url = new URL(rawUrl)
    return `${url.host}${url.pathname === '/' ? '' : url.pathname}${url.search}` || rawUrl
  } catch {
    return rawUrl
  }
}

export default function FlowGraph({ edges = [] }) {
  const normalizedEdges = edges
    .filter(edge => Array.isArray(edge) && edge.length >= 2 && edge[0] && edge[1])
    .map(([from, to]) => [String(from), String(to)])
  const urls = [...new Set(normalizedEdges.flat())]

  if (!urls.length) {
    return <div className="empty-state"><p>No navigation transitions were recorded for this run.</p></div>
  }

  const seen = new Set()
  const uniqueEdges = normalizedEdges.filter(([from, to]) => {
    const key = `${from}\u0000${to}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })

  const children = Object.fromEntries(urls.map(url => [url, []]))
  const incoming = Object.fromEntries(urls.map(url => [url, 0]))
  uniqueEdges.forEach(([from, to]) => {
    children[from].push(to)
    incoming[to] += 1
  })

  // A breadth-first layout puts each discovered depth on its own row. For an
  // all-cycle graph, choose the first page as a root so no node is stranded.
  const levels = []
  const queue = urls.filter(url => incoming[url] === 0).map(url => [url, 0])
  if (!queue.length) queue.push([urls[0], 0])
  const assigned = new Set()
  while (queue.length) {
    const [url, depth] = queue.shift()
    if (assigned.has(url)) continue
    assigned.add(url)
    ;(levels[depth] ||= []).push(url)
    children[url].forEach(child => queue.push([child, depth + 1]))
  }
  urls.filter(url => !assigned.has(url)).forEach(url => {
    ;(levels[levels.length] ||= []).push(url)
  })

  const maxNodes = Math.max(...levels.map(level => level.length), 1)
  const width = Math.max(760, maxNodes * 270)
  const height = Math.max(260, levels.length * 130 + 80)
  const positions = {}
  levels.forEach((level, depth) => level.forEach((url, index) => {
    const spacing = width / (level.length + 1)
    positions[url] = { x: spacing * (index + 1), y: 70 + depth * 130 }
  }))

  return <div style={{ overflowX: 'auto' }}>
    <svg width={width} height={height} role="img" aria-label={`Navigation graph with ${urls.length} pages and ${uniqueEdges.length} transitions`}>
      <defs>
        <marker id="flow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
          <path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" />
        </marker>
      </defs>
      {uniqueEdges.map(([from, to], index) => {
        const a = positions[from]
        const b = positions[to]
        const isSameNode = from === to
        if (isSameNode) {
          return <path key={`${from}-${to}-${index}`} d={`M ${a.x + 55} ${a.y - 12} C ${a.x + 100} ${a.y - 70}, ${a.x - 100} ${a.y - 70}, ${a.x - 55} ${a.y - 12}`} fill="none" stroke="var(--accent-hover)" strokeWidth="2" markerEnd="url(#flow-arrow)" />
        }
        return <line key={`${from}-${to}-${index}`} x1={a.x} y1={a.y + 25} x2={b.x} y2={b.y - 30} stroke="var(--accent-hover)" strokeWidth="2" opacity=".75" markerEnd="url(#flow-arrow)" />
      })}
      {urls.map(url => {
        const { x, y } = positions[url]
        const label = pageLabel(url)
        return <g key={url}>
          <rect x={x - 112} y={y - 25} width="224" height="50" rx="9" fill="var(--bg-elevated)" stroke="var(--bg-border)" />
          <title>{url}</title>
          <text x={x} y={y + 5} textAnchor="middle" fill="var(--text-primary)" fontSize="12">{label.length > 30 ? `${label.slice(0, 29)}…` : label}</text>
        </g>
      })}
    </svg>
  </div>
}
