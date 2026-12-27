import { useState } from 'react'
import { humanize } from '../../lib/format'
import { SEVERITY, SEVERITY_ORDER } from '../../lib/status'
import { ClassificationBadge, EmptyState, Entry, FilterChips, SearchInput, Select, Severity } from '../../ui'
import FindingDetail from './FindingDetail'

const level = finding => String(finding.severity || '').toLowerCase()

/** Findings of an exploratory run. They were observed once, so they are never called confirmed. */
export default function FindingsList({ findings, runId, selected = '' }) {
  const [severity, setSeverity] = useState('all')
  const [module, setModule] = useState('')
  const [order, setOrder] = useState('severity')
  const [text, setText] = useState('')
  const modules = [...new Set(findings.map(finding => finding.module))].filter(Boolean).sort()
  const needle = text.trim().toLowerCase()
  const matching = findings.filter(finding => (!module || finding.module === module) && (!needle || `${finding.id} ${finding.title} ${finding.actual} ${finding.module}`.toLowerCase().includes(needle)))
  const shown = matching
    .filter(finding => severity === 'all' || level(finding) === severity)
    .sort((a, b) => (order === 'severity' ? SEVERITY_ORDER.indexOf(level(a)) - SEVERITY_ORDER.indexOf(level(b)) : String(a[order] || '').localeCompare(String(b[order] || ''))))

  if (!findings.length) return <EmptyState icon="check-circle" title="No findings">This run reported nothing. That does not prove that the website is free of defects.</EmptyState>
  return (
    <>
      <div className="toolbar">
        <FilterChips
          label="Severity"
          value={severity}
          onChange={setSeverity}
          options={[['all', 'All', matching.length], ...SEVERITY_ORDER.filter(name => findings.some(finding => level(finding) === name)).map(name => [name, SEVERITY[name].label, matching.filter(finding => level(finding) === name).length])]}
        />
        <span className="toolbar-end">
          <Select aria-label="Area" value={module} onChange={event => setModule(event.target.value)} options={[['', 'All areas'], ...modules.map(name => [name, humanize(name)])]} />
          <Select aria-label="Order" value={order} onChange={event => setOrder(event.target.value)} options={[['severity', 'By severity'], ['module', 'By area'], ['title', 'By title']]} />
          <SearchInput label="Search findings" value={text} onChange={setText} />
        </span>
      </div>
      <div className="entries">
        {shown.map((finding, i) => (
          <Entry
            key={`${finding.id}-${i}`}
            id={`finding-${finding.id}`}
            selected={selected === finding.id}
            title={finding.title}
            meta={<><span>{humanize(finding.module)}</span><code>{finding.id}</code>{finding.priority && <span>{finding.priority}</span>}</>}
            side={<Severity value={finding.severity} />}
            badges={<ClassificationBadge value="" />}
          >
            <FindingDetail finding={finding} runId={runId} />
          </Entry>
        ))}
      </div>
      {!shown.length && <EmptyState compact icon="filter" title="No finding matches">Change the filter or the search text.</EmptyState>}
    </>
  )
}
