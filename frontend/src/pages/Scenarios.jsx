import { OUTCOME_COLOR, Pillars } from '../charts'
import TestCases from '../features/exploratory/TestCases'
import { RunScopedPage, useChosenRun } from '../features/runs/RunPicker'
import { siteTestOf } from '../features/runs/useRun'
import ScenarioList from '../features/scenarios/ScenarioList'
import { humanize, plural } from '../lib/format'
import { OUTCOME, OUTCOME_ORDER } from '../lib/status'
import { Panel } from '../ui'

const EMPTY = { icon: 'scenarios', title: 'No scenarios yet', text: 'HINSHO derives scenarios from what it finds on a website. Start a test to see them here.' }

function ByCategory({ scenarios }) {
  const groups = new Map()
  for (const scenario of scenarios) groups.set(scenario.category, [...(groups.get(scenario.category) || []), scenario])
  const rows = [...groups].sort((a, b) => b[1].length - a[1].length)
  const used = OUTCOME_ORDER.filter(name => scenarios.some(scenario => scenario.outcome === name))
  return (
    <Panel title="Scenarios by category" description={`${plural(scenarios.length, 'scenario')} in ${plural(rows.length, 'category', 'categories')}. Each pillar is one scenario.`}>
      <ul className="legend">{used.map(name => <li key={name}><i style={{ background: OUTCOME_COLOR[name] }} aria-hidden="true" />{OUTCOME[name].label}</li>)}</ul>
      <ul className="category-list">
        {rows.map(([name, entries]) => (
          <li key={name}>
            <span className="category-name">{humanize(name)}</span>
            <Pillars items={entries.map(entry => ({ id: entry.scenario_id, name: entry.name, outcome: entry.outcome }))} label={`${humanize(name)}: ${used.map(outcome => [entries.filter(entry => entry.outcome === outcome).length, outcome]).filter(([count]) => count).map(([count, outcome]) => `${count} ${OUTCOME[outcome].label.toLowerCase()}`).join(', ')}`} />
            <span className="num muted">{entries.length}</span>
          </li>
        ))}
      </ul>
    </Panel>
  )
}

export default function Scenarios() {
  const choice = useChosenRun()
  const item = choice.params.get('item') || ''
  return (
    <RunScopedPage title="Test Scenarios" description="What was tested, why, how each workflow went and what it showed." choice={choice} empty={EMPTY}>
      {run => {
        const data = siteTestOf(run)
        if (!data) return <Panel title="Test cases" flush><TestCases key={run.run_id} cases={run.test_cases || []} runId={run.run_id} selected={item} /></Panel>
        return (
          <div className="stack-loose" key={run.run_id}>
            {data.scenarios.length > 0 && <ByCategory scenarios={data.scenarios} />}
            <Panel title="Scenarios" flush><ScenarioList data={data} runId={run.run_id} selected={item} /></Panel>
          </div>
        )
      }}
    </RunScopedPage>
  )
}
