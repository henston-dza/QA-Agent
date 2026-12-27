import { useState } from 'react'
import { humanize, pathOf } from '../../lib/format'
import { CLASSIFICATION, SEVERITY_ORDER } from '../../lib/status'
import { ClassificationBadge, EmptyState, Entry, FilterChips, SearchInput, Severity } from '../../ui'
import DefectDetail from './DefectDetail'

const certainty = { confirmed_defect: 0, suspected_defect: 1 }
export const byImportance = (a, b) => (certainty[a.classification] ?? 2) - (certainty[b.classification] ?? 2) || SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity)

/** Defects of one run. Confirmed ones come first and look different from suspected ones. */
export default function DefectList({ data, runId, selected = '' }) {
  const [kind, setKind] = useState('all')
  const [text, setText] = useState('')
  const names = new Map(data.scenarios.map(scenario => [scenario.scenario_id, scenario.name]))
  const needle = text.trim().toLowerCase()
  const matching = data.defects.filter(defect => !needle || `${defect.title} ${defect.url} ${defect.category} ${defect.actual}`.toLowerCase().includes(needle))
  const shown = matching.filter(defect => kind === 'all' || defect.classification === kind).sort(byImportance)

  if (!data.defects.length) {
    return <EmptyState icon="check-circle" title="No defects observed">Nothing went wrong in what was tested. That does not prove that the website is free of defects: see what was not tested in the overview.</EmptyState>
  }
  return (
    <>
      <div className="toolbar">
        <FilterChips
          label="Certainty"
          value={kind}
          onChange={setKind}
          options={[['all', 'All', matching.length], ...['confirmed_defect', 'suspected_defect'].map(name => [name, CLASSIFICATION[name].short, matching.filter(defect => defect.classification === name).length])]}
        />
        <span className="toolbar-end"><SearchInput label="Search defects" value={text} onChange={setText} /></span>
      </div>
      <div className="entries">
        {shown.map(defect => (
          <Entry
            key={defect.defect_id}
            id={`defect-${defect.defect_id}`}
            selected={selected === defect.defect_id}
            title={defect.title}
            meta={<><span>{humanize(defect.category)}</span><span className="truncate">{pathOf(defect.url)}</span></>}
            side={<Severity value={defect.severity} />}
            badges={<ClassificationBadge value={defect.classification} />}
          >
            <DefectDetail defect={defect} runId={runId} scenarioName={names.get(defect.scenario_id)} />
          </Entry>
        ))}
      </div>
      {!shown.length && <EmptyState compact icon="filter" title="No defect matches">Change the filter or the search text.</EmptyState>}
    </>
  )
}
