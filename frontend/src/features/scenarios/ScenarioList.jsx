import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { formatMs, humanize, pathOf } from '../../lib/format'
import { OUTCOME, OUTCOME_ORDER } from '../../lib/status'
import { Badge, CopyButton, EmptyState, Entry, FilterChips, KeyValue, OutcomeBadge, PageLink, SearchInput, Select, Severity } from '../../ui'
import Screenshot from '../evidence/Screenshot'
import Workflow, { StepTrack } from './Workflow'

function ScenarioDetails({ scenario, defects, runId }) {
  return (
    <div className="split-detail">
      <div className="stack">
        <p className={`verdict verdict-${OUTCOME[scenario.outcome]?.tone || 'neutral'}`}>{scenario.outcome_reason || (scenario.outcome === 'passed' ? 'Every expectation was met.' : 'It was not carried out.')}</p>
        <div>
          <h4>Workflow</h4>
          <Workflow scenario={scenario} />
        </div>
      </div>
      <div className="stack">
        <KeyValue
          items={[
            ['Objective', scenario.objective],
            ['Kind of test', scenario.polarity === 'negative' ? 'Negative: wrong or unusual use must be handled' : 'Positive: correct use must work'],
            ['Expected', scenario.expected_results?.length > 1 ? <ul className="list">{scenario.expected_results.map(text => <li key={text}>{text}</li>)}</ul> : scenario.expected_results?.[0]],
            ['Preconditions', scenario.preconditions?.join('; ')],
            ['Page', <PageLink url={scenario.page_url}>{pathOf(scenario.page_url)}</PageLink>],
            ['Derived from', scenario.source_evidence],
            ['Risk', `${humanize(scenario.risk?.level)}: ${scenario.risk?.reason || ''}`],
            ['Repeated to confirm', scenario.reproduced === null || scenario.reproduced === undefined ? null : scenario.reproduced ? 'Yes, with the same result' : 'Yes, with another result'],
            ['Execution', scenario.execution_id && <span className="row"><code className="truncate">{scenario.execution_id}</code><CopyButton text={scenario.execution_id} label="Copy execution ID" /></span>],
          ]}
        />
        {defects.length > 0 && (
          <div>
            <h4>Defects found here</h4>
            <ul className="link-list">
              {defects.map(defect => (
                <li key={defect.defect_id}><Link to={`/runs/${runId}?tab=defects&item=${defect.defect_id}`}><Severity value={defect.severity} labelled={false} /><span>{defect.title}</span></Link></li>
              ))}
            </ul>
          </div>
        )}
        <Screenshot path={scenario.screenshot} runId={runId} alt={`Page when "${scenario.name}" ended`} />
      </div>
    </div>
  )
}

export default function ScenarioList({ data, runId, selected = '', initialOutcome = 'all' }) {
  const [outcome, setOutcome] = useState(initialOutcome)
  const [category, setCategory] = useState('')
  const [text, setText] = useState('')
  const categories = useMemo(() => [...new Set(data.scenarios.map(scenario => scenario.category))].sort(), [data])
  const needle = text.trim().toLowerCase()
  const matching = data.scenarios.filter(scenario => (!category || scenario.category === category) && (!needle || `${scenario.name} ${scenario.page_url} ${scenario.objective} ${scenario.scenario_id}`.toLowerCase().includes(needle)))
  const shown = matching.filter(scenario => outcome === 'all' || scenario.outcome === outcome || (outcome === 'recovered' && scenario.recovered))
  const count = name => matching.filter(scenario => scenario.outcome === name).length
  const recovered = matching.filter(scenario => scenario.recovered).length

  return (
    <>
      <div className="toolbar">
        <FilterChips
          label="Outcome"
          value={outcome}
          onChange={setOutcome}
          options={[
            ['all', 'All', matching.length],
            ...OUTCOME_ORDER.filter(name => data.scenario_counts?.[name]).map(name => [name, OUTCOME[name].label, count(name)]),
            ...(data.scenarios.some(scenario => scenario.recovered) ? [['recovered', 'Recovered', recovered]] : []),
          ]}
        />
        <span className="toolbar-end">
          <Select aria-label="Category" value={category} onChange={event => setCategory(event.target.value)} options={[['', 'All categories'], ...categories.map(name => [name, humanize(name)])]} />
          <SearchInput label="Search scenarios" value={text} onChange={setText} />
        </span>
      </div>
      <div className="entries">
        {shown.map(scenario => (
          <Entry
            key={scenario.scenario_id}
            id={`scenario-${scenario.scenario_id}`}
            selected={selected === scenario.scenario_id}
            title={scenario.name}
            meta={<><span>{humanize(scenario.category)}</span><span className="truncate">{pathOf(scenario.page_url)}</span>{scenario.duration_ms > 0 && <span className="num">{formatMs(scenario.duration_ms)}</span>}</>}
            side={<StepTrack scenario={scenario} />}
            badges={<span className="entry-badges">{scenario.recovered && <Badge tone="accent" icon="adaptive">Recovered</Badge>}<OutcomeBadge outcome={scenario.outcome} /></span>}
          >
            <ScenarioDetails scenario={scenario} defects={data.defects.filter(defect => defect.scenario_id === scenario.scenario_id || scenario.defect_ids?.includes(defect.defect_id))} runId={runId} />
          </Entry>
        ))}
      </div>
      {!shown.length && (data.scenarios.length ? <EmptyState compact icon="filter" title="No scenario matches">Change the filter or the search text.</EmptyState> : <EmptyState compact icon="scenarios" title="No scenarios">Nothing was found on the website from which a test could be derived.</EmptyState>)}
    </>
  )
}
