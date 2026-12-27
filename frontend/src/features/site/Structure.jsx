import { useMemo, useState } from 'react'
import { humanize, pathOf, plural } from '../../lib/format'
import { EmptyState, Icon, Segmented, Table } from '../../ui'

const NODE = { width: 196, height: 52, gapX: 76, gapY: 14, pad: 14, bend: 34 }

/** Pages by distance from the start page, and the links between them. */
function layoutOf(edges, pages) {
  const known = new Map(pages.map(page => [page.url, page]))
  const urls = [...new Set([...pages.map(page => page.url), ...edges.flat()])]
  const links = [...new Map(edges.map(edge => [edge.join('\n'), edge])).values()]
  const next = new Map(urls.map(url => [url, []]))
  const incoming = new Map(urls.map(url => [url, 0]))
  for (const [from, to] of links) {
    next.get(from).push(to)
    incoming.set(to, incoming.get(to) + 1)
  }
  const depth = new Map()
  const queue = pages.length ? [pages[0].url] : urls.filter(url => !incoming.get(url))
  if (!queue.length && urls.length) queue.push(urls[0])
  queue.forEach(url => depth.set(url, 0))
  for (let i = 0; i < queue.length; i += 1) {
    for (const url of next.get(queue[i])) {
      if (depth.has(url)) continue
      depth.set(url, depth.get(queue[i]) + 1)
      queue.push(url)
    }
  }
  const deepest = Math.max(0, ...depth.values())
  for (const url of urls) if (!depth.has(url)) depth.set(url, known.get(url)?.depth ?? deepest + 1)

  const columns = []
  for (const url of urls) (columns[depth.get(url)] ||= []).push(url)
  const filled = columns.filter(Boolean)
  const tallest = Math.max(1, ...filled.map(column => column.length))
  const height = tallest * (NODE.height + NODE.gapY) - NODE.gapY + 2 * NODE.pad
  const nodes = new Map()
  filled.forEach((column, x) => {
    const top = (height - (column.length * (NODE.height + NODE.gapY) - NODE.gapY)) / 2
    column.forEach((url, y) => nodes.set(url, { url, page: known.get(url), x: NODE.pad + x * (NODE.width + NODE.gapX), y: top + y * (NODE.height + NODE.gapY), column: x }))
  })
  // Links between pages of the last column bend to its right.
  const last = filled.length - 1
  const bends = links.some(([from, to]) => nodes.get(from).column === last && nodes.get(to).column === last)
  return { nodes: [...nodes.values()], find: nodes, links, width: filled.length * (NODE.width + NODE.gapX) - NODE.gapX + 2 * NODE.pad + (bends ? NODE.bend : 0), height }
}

function curve(a, b) {
  const right = b.column > a.column
  const x1 = a.x + (right ? NODE.width : b.column === a.column ? NODE.width : 0)
  const x2 = b.x + (right ? 0 : NODE.width)
  const y1 = a.y + NODE.height / 2
  const y2 = b.y + NODE.height / 2
  const bend = right ? (x2 - x1) / 2 : NODE.bend
  const c2 = right ? x2 - bend : x2 + bend
  const c1 = right ? x1 + bend : b.column === a.column ? x1 + bend : x1 - bend
  return `M${x1} ${y1}C${c1} ${y1} ${c2} ${y2} ${x2} ${y2}`
}

function Map_({ edges, pages, selected, onSelect }) {
  const layout = useMemo(() => layoutOf(edges, pages), [edges, pages])
  const active = selected && layout.find.has(selected) ? selected : ''
  const touches = ([from, to]) => from === active || to === active
  const neighbours = new Set(active ? layout.links.filter(touches).flat() : [])
  const links = [...layout.links].sort((a, b) => touches(a) - touches(b))
  return (
    <div className="site-map" tabIndex={-1}>
      <div style={{ width: layout.width, height: layout.height }}>
        <svg width={layout.width} height={layout.height} aria-hidden="true">
          <defs>
            {['map-arrow', 'map-arrow-active'].map(id => <marker key={id} id={id} className={id} viewBox="0 0 8 8" refX="7.5" refY="4" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 .5 7.5 4 0 7.5z" /></marker>)}
          </defs>
          {links.map(edge => {
            const lit = active && touches(edge)
            return <path key={edge.join('\n')} d={curve(layout.find.get(edge[0]), layout.find.get(edge[1]))} className={`map-link ${lit ? 'is-active' : active ? 'is-dimmed' : ''}`} markerEnd={`url(#map-arrow${lit ? '-active' : ''})`} />
          })}
        </svg>
        {layout.nodes.map(node => (
          <button
            key={node.url}
            type="button"
            className={`map-node ${node.page ? '' : 'is-unvisited'} ${active && !neighbours.has(node.url) && node.url !== active ? 'is-dimmed' : ''}`}
            style={{ left: node.x, top: node.y, width: NODE.width, height: NODE.height }}
            aria-pressed={node.url === active}
            title={node.url}
            onClick={() => onSelect(node.url === active ? '' : node.url)}
          >
            <strong className="truncate">{node.page?.title || pathOf(node.url)}</strong>
            <span className="truncate">{node.page ? pathOf(node.url) : 'Linked, not visited'}</span>
          </button>
        ))}
      </div>
    </div>
  )
}

/** How the pages of a website are connected: as a map, and as a list with the way to each page. */
export default function Structure({ edges = [], pages = [] }) {
  const [view, setView] = useState('map')
  const [selected, setSelected] = useState('')
  const pairs = useMemo(() => edges.filter(edge => Array.isArray(edge) && edge[0] && edge[1] && edge[0] !== edge[1]).map(([from, to]) => [String(from), String(to)]), [edges])
  if (!pairs.length && pages.length < 2) return <EmptyState icon="globe" title="No connections recorded">The run visited a single page, or it did not follow any link.</EmptyState>

  const titles = new Map(pages.map(page => [page.url, page.title]))
  const name = url => titles.get(url) || pathOf(url)
  // Pages can share a title. In a sentence only the address tells them apart.
  const count = title => pages.filter(page => page.title === title).length
  const list = urls => urls.map(url => (titles.get(url) && count(titles.get(url)) > 1 ? `${name(url)} (${pathOf(url)})` : name(url))).join(', ')
  const out = selected ? [...new Set(pairs.filter(([from]) => from === selected).map(([, to]) => to))] : []
  const into = selected ? [...new Set(pairs.filter(([, to]) => to === selected).map(([from]) => from))] : []
  const rows = [...new Map(pairs.map(edge => [edge.join('\n'), edge])).values()]

  return (
    <>
      <div className="toolbar">
        <Segmented label="View" value={view} onChange={setView} options={[['map', 'Map', 'globe'], ['list', 'List', 'list']]} />
        <span className="muted small toolbar-end">{plural(rows.length, 'connection')} between {plural(new Set(rows.flat()).size, 'page')}. {view === 'map' && 'Select a page to see where it leads.'}</span>
      </div>
      {view === 'map' ? (
        <>
          <Map_ edges={pairs} pages={pages} selected={selected} onSelect={setSelected} />
          {selected && (
            <div className="map-detail" role="status">
              <p><strong>{name(selected)}</strong> <span className="muted wrap-anywhere">{pathOf(selected)}</span></p>
              <p><Icon name="arrow-right" size={14} /> Leads to {out.length ? list(out) : 'no other page'}</p>
              <p><Icon name="link" size={14} /> Reached from {into.length ? list(into) : 'no other page'}</p>
            </div>
          )}
        </>
      ) : (
        <Table
          caption="Links between pages"
          rows={rows}
          rowKey={row => row.join('\n')}
          columns={[
            { key: 'from', label: 'From', render: row => <><strong>{name(row[0])}</strong><span className="cell-note wrap-anywhere">{pathOf(row[0])}</span></> },
            { key: 'to', label: 'To', render: row => <><strong>{name(row[1])}</strong><span className="cell-note wrap-anywhere">{pathOf(row[1])}</span></> },
          ]}
        />
      )}
    </>
  )
}

/** The way from the start page to ``page``, taken from how the engine really got there. */
export function pathTo(page, pages) {
  const byUrl = new Map(pages.map(entry => [entry.url, entry]))
  const path = [page]
  while (path[0].reached_via && byUrl.has(path[0].reached_via) && path.length < 12) {
    const parent = byUrl.get(path[0].reached_via)
    if (path.includes(parent)) break
    path.unshift(parent)
  }
  return path
}

export const typeLabel = type => (type && type !== 'unknown' ? humanize(type) : 'Not classified')
