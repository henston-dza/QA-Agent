import { useMemo, useState } from 'react'
import { humanize, pathOf } from '../../lib/format'
import { EmptyState, FilterChips, Pagination, SearchInput, Select, Table } from '../../ui'
import { GROUPS, RISK, countGroups, elementsOf } from './elements'
import { RiskBadge } from './PageExplorer'

const PAGE = 25

/** All interactive elements of the website in one searchable table. */
export default function ElementExplorer({ site }) {
  const [group, setGroup] = useState('all')
  const [risk, setRisk] = useState('')
  const [text, setText] = useState('')
  const [offset, setOffset] = useState(0)
  const all = useMemo(() => elementsOf(site), [site])
  const change = setter => value => { setter(value); setOffset(0) }
  const needle = text.trim().toLowerCase()
  const matching = all.filter(element => (!risk || element.risk === risk) && (!needle || `${element.name} ${element.role} ${element.purpose} ${element.page.title} ${element.page.url}`.toLowerCase().includes(needle)))
  const counts = countGroups(matching)
  const shown = matching.filter(element => group === 'all' || element.group === group)
  const omitted = site.pages.reduce((sum, page) => sum + (page.elements_omitted || 0), 0)
  const total = countGroups(all)
  if (!all.length) return <EmptyState icon="button" title="No interactive elements">The explored pages contain nothing a visitor could use.</EmptyState>
  return (
    <>
      <div className="toolbar">
        <FilterChips label="Kind of element" value={group} onChange={change(setGroup)} options={[['all', 'All', matching.length], ...GROUPS.filter(entry => total[entry.id]).map(entry => [entry.id, entry.label, counts[entry.id]])]} />
        <span className="toolbar-end">
          <Select aria-label="Risk" value={risk} onChange={event => change(setRisk)(event.target.value)} options={[['', 'Any risk'], ...Object.entries(RISK).filter(([id]) => all.some(element => element.risk === id)).map(([id, state]) => [id, state.label])]} />
          <SearchInput label="Search elements" value={text} onChange={change(setText)} />
        </span>
      </div>
      {shown.length ? (
        <>
          <Table
            caption="Interactive elements"
            rows={shown.slice(offset, offset + PAGE)}
            rowKey={row => row.key}
            columns={[
              { key: 'name', label: 'Element', render: row => <><strong>{row.name || 'Without a name'}</strong>{row.required && <span className="muted"> required</span>}{row.disabled && <span className="muted"> disabled</span>}</> },
              { key: 'role', label: 'Kind', render: row => humanize(row.role) || '–' },
              { key: 'purpose', label: 'Purpose', render: row => humanize(row.purpose) },
              { key: 'page', label: 'Page', render: row => <span className="cell-page"><span className="truncate">{row.page.title || pathOf(row.page.url)}</span><span className="cell-note truncate">{pathOf(row.page.url)}</span></span> },
              { key: 'risk', label: 'Risk', render: row => <RiskBadge risk={row.risk} /> },
            ]}
          />
          <Pagination offset={offset} limit={PAGE} total={shown.length} onChange={setOffset} noun="elements" />
          {omitted > 0 && <p className="muted small region-note">{omitted} more elements were counted but not stored one by one.</p>}
        </>
      ) : <EmptyState compact icon="filter" title="No element matches">Change the filter or the search text.</EmptyState>}
    </>
  )
}
