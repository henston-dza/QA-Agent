import { useMemo, useState } from 'react'
import { artifactUrl } from '../artifacts'

const words = value => String(value || '').replace(/_/g, ' ')
const seconds = ms => (ms ? `${(ms / 1000).toFixed(1)} s` : '')

export function Tag({ value }) {
  return <span className={`tag tag-${value}`}>{words(value)}</span>
}

function Screenshot({ path, runId, alt }) {
  if (!path) return null
  const url = artifactUrl(path, runId)
  return <a href={url} target="_blank" rel="noreferrer" className="shot"><img src={url} alt={alt} loading="lazy" /></a>
}

function Table({ columns, rows, empty }) {
  if (!rows.length) return <p className="text-muted">{empty}</p>
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{columns.map(c => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
  )
}

export function SiteOverview({ data, coverage }) {
  const counts = data.scenario_counts
  const confirmed = data.defects.filter(d => d.classification === 'confirmed_defect').length
  const notTested = coverage?.not_tested || []
  const recovery = data.recovery
  return (
    <div className="stack">
      <section className="panel">
        <h2>Summary</h2>
        <p>{data.summary}</p>
        <dl className="fact-row">
          {[['Passed', counts.passed], ['Failed', counts.failed], ['Blocked by safety rules', counts.blocked], ['Inconclusive', counts.inconclusive], ['Not run', counts.not_run],
            ['Confirmed defects', confirmed], ['Suspected defects', data.defects.length - confirmed],
            ['Recoveries', recovery.success_rate_pct === null ? 'none needed' : `${recovery.recovered} of ${recovery.attempted} (${Math.round(recovery.success_rate_pct)}%)`],
          ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
        </dl>
      </section>
      <section className="panel">
        <h2>What was covered</h2>
        <p className="text-muted">{coverage?.metrics?.disclaimer}</p>
        <dl className="fact-row">
          <div><dt>Pages visited</dt><dd>{coverage?.metrics?.visited_pages} of {coverage?.metrics?.discovered_pages} found</dd></div>
          <div><dt>Controls exercised</dt><dd>{coverage?.metrics?.exercised_interactive_elements} of {coverage?.metrics?.observed_interactive_elements} found</dd></div>
          <div><dt>Links checked</dt><dd>{data.site.links_checked}</dd></div>
        </dl>
      </section>
      <section className="panel">
        <h2>What was not tested ({coverage?.not_tested_total ?? notTested.length})</h2>
        <Table columns={['Item', 'Reason']} empty="Everything that was discovered was tested."
          rows={notTested.map((entry, i) => <tr key={i}><td>{entry.item}</td><td>{entry.reason}</td></tr>)} />
      </section>
      {data.other_issues.length > 0 && (
        <section className="panel">
          <h2>Environment and third-party observations</h2>
          <p className="text-muted">These were seen during the run but are not defects of the tested website.</p>
          <Table columns={['Kind', 'Observation', 'Address']} empty="" rows={data.other_issues.map((o, i) => <tr key={i}><td>{words(o.class)}</td><td>{o.message}</td><td className="break">{o.url}</td></tr>)} />
        </section>
      )}
    </div>
  )
}

export function SiteMap({ data, runId }) {
  const [selected, setSelected] = useState(0)
  const { pages, capabilities, frameworks } = data.site
  const page = pages[selected]
  return (
    <div className="stack">
      <section className="panel">
        <h2>Capabilities</h2>
        {frameworks.length > 0 && <p className="text-muted">Built with {frameworks.join(', ')}.</p>}
        <Table columns={['Capability', 'Seen', 'Examples', 'Scenarios']} empty="No functionality was recognised."
          rows={Object.entries(capabilities).map(([name, entry]) => (
            <tr key={name}><td>{words(name)}</td><td>{entry.count}</td><td>{entry.examples.slice(0, 4).join(', ')}</td><td>{entry.scenario_ids.length || 'none'}</td></tr>
          ))} />
      </section>
      {page && (
        <section className="panel">
          <h2>Pages ({pages.length})</h2>
          <div className="split">
            <ul className="pick-list">
              {pages.map((p, i) => (
                <li key={`${p.url}-${i}`}>
                  <button type="button" className={i === selected ? 'active' : ''} aria-pressed={i === selected} onClick={() => setSelected(i)}>
                    <strong>{p.title || p.url}</strong><span className="text-muted">{words(p.type)}{p.requires_auth ? ', signed in' : ''}</span>
                  </button>
                </li>
              ))}
            </ul>
            <div>
              <p className="break"><a href={page.url} target="_blank" rel="noreferrer">{page.url}</a></p>
              <p className="text-muted">Recognised as {words(page.type)} ({Math.round(page.type_confidence * 100)}% confidence): {(page.type_evidence || []).join('; ') || 'no specific evidence'}</p>
              <Screenshot path={page.screenshot} runId={runId} alt={`Screenshot of ${page.title || page.url}`} />
              {page.forms.map((form, i) => <p key={i}><strong>{words(form.purpose)} form:</strong> {form.fields.join(', ')}{form.required.length > 0 && ` (required: ${form.required.join(', ')})`}</p>)}
              <Table columns={['Element', 'Role', 'Purpose', 'Risk']} empty="No interactive elements were found."
                rows={page.elements.map(e => <tr key={e.id}><td>{e.name}{e.required ? ' *' : ''}</td><td>{e.role}</td><td>{words(e.purpose)}</td><td>{e.risk}</td></tr>)} />
              {page.elements_omitted > 0 && <p className="text-muted">{page.elements_omitted} more elements are not listed.</p>}
            </div>
          </div>
        </section>
      )}
    </div>
  )
}

export function ScenarioList({ data, runId }) {
  const [outcome, setOutcome] = useState('')
  const [category, setCategory] = useState('')
  const categories = useMemo(() => [...new Set(data.scenarios.map(s => s.category))].sort(), [data])
  const shown = data.scenarios.filter(s => (!outcome || s.outcome === outcome) && (!category || s.category === category))
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Scenarios ({shown.length})</h2>
        <div className="filter-bar">
          <select className="filter-select" aria-label="Filter by outcome" value={outcome} onChange={e => setOutcome(e.target.value)}>
            <option value="">All outcomes</option>
            {Object.entries(data.scenario_counts).filter(([, n]) => n > 0).map(([name, n]) => <option key={name} value={name}>{words(name)} ({n})</option>)}
          </select>
          <select className="filter-select" aria-label="Filter by category" value={category} onChange={e => setCategory(e.target.value)}>
            <option value="">All categories</option>
            {categories.map(name => <option key={name} value={name}>{words(name)}</option>)}
          </select>
        </div>
      </div>
      {shown.map(s => (
        <details key={s.scenario_id} className="entry">
          <summary>
            <Tag value={s.outcome} />{s.recovered && <Tag value="recovered" />}
            <span className="entry-title">{s.name}</span>
            <span className="text-muted">{words(s.category)}, {s.polarity} {seconds(s.duration_ms)}</span>
          </summary>
          <p>{s.objective}</p>
          <p><strong>Result:</strong> {s.outcome_reason || 'Not executed'}</p>
          <p><strong>Expected:</strong> {s.expected_results.join('; ')}</p>
          <p><strong>Preconditions:</strong> {s.preconditions.join('; ')}</p>
          <p><strong>Risk:</strong> {s.risk.level}, {s.risk.reason}. <strong>Derived from:</strong> {s.source_evidence}</p>
          {s.step_results.length > 0 ? (
            <Table columns={['Step', 'Result', 'Observed', 'Duration']} empty="" rows={s.step_results.map((step, i) => (
              <tr key={i}><td>{step.name}{step.recovery ? ' (recovery)' : ''}</td><td><Tag value={step.status} /></td><td>{step.message}</td><td>{seconds(step.duration_ms)}</td></tr>
            ))} />
          ) : <ol>{s.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>}
          <Screenshot path={s.screenshot} runId={runId} alt={`Page when "${s.name}" ended`} />
        </details>
      ))}
      {shown.length === 0 && <p className="text-muted">No scenario matches the filter.</p>}
    </section>
  )
}

export function DefectList({ data, runId }) {
  if (!data.defects.length) return <section className="panel"><h2>Defects</h2><p>No defects were observed in what was tested. This does not prove that the website is free of defects.</p></section>
  return (
    <section className="panel">
      <h2>Defects ({data.defects.length})</h2>
      <p className="text-muted">A defect is confirmed when it was observed repeatedly or when the website itself reported the wrong result. Everything else is listed as suspected.</p>
      {data.defects.map(d => (
        <details key={d.defect_id} className="entry">
          <summary>
            <Tag value={d.classification} /><Tag value={d.severity} />
            <span className="entry-title">{d.title}</span>
            <span className="text-muted">{words(d.category)}</span>
          </summary>
          <p>{d.description}</p>
          <p className="break"><strong>Page:</strong> <a href={d.url} target="_blank" rel="noreferrer">{d.url}</a></p>
          {d.affected_urls.length > 1 && <p className="break"><strong>Also on:</strong> {d.affected_urls.filter(u => u !== d.url).join(', ')}</p>}
          <p><strong>Steps to reproduce</strong></p>
          <ol>{d.steps_to_reproduce.map((step, i) => <li key={i}>{step}</li>)}</ol>
          <p><strong>Expected:</strong> {d.expected}</p>
          <p><strong>Actual:</strong> {d.actual}</p>
          <p><strong>Why this verdict:</strong> {d.reason} Seen {d.observations}×, first at {new Date(d.timestamp).toLocaleString()}.</p>
          <p><strong>Evidence</strong></p>
          <ul>{d.evidence.map((e, i) => <li key={i} className="break">{e.type}: {e.detail}{e.source ? ` (${e.source})` : ''}</li>)}</ul>
          <Screenshot path={d.screenshot} runId={runId} alt={`Page when "${d.title}" was observed`} />
        </details>
      ))}
    </section>
  )
}

export function RecoveryList({ data }) {
  const { attempts, by_strategy: strategies } = data.recovery
  return (
    <div className="stack">
      <section className="panel">
        <h2>Recovery strategies</h2>
        <Table columns={['Strategy', 'Attempted', 'Reached the original objective']} empty="No recovery was attempted in this run."
          rows={Object.entries(strategies).map(([name, s]) => <tr key={name}><td>{words(name)}</td><td>{s.attempted}</td><td>{s.recovered}</td></tr>)} />
      </section>
      <section className="panel">
        <h2>Failed steps and what followed</h2>
        {attempts.length === 0 && <p className="text-muted">No step failed.</p>}
        {attempts.map((a, i) => (
          <details key={i} className="entry">
            <summary><Tag value={a.outcome} /><span className="entry-title">{a.scenario}</span><span className="text-muted">{a.strategy ? words(a.strategy) : 'no recovery'}</span></summary>
            <p><strong>What failed:</strong> {a.analysis.what_failed}</p>
            <p><strong>Why:</strong> {a.analysis.why}</p>
            <p><strong>Page since then:</strong> {a.analysis.change_summary}</p>
            <p><strong>Safe to retry:</strong> {a.analysis.safe_to_retry ? 'yes' : 'no'}. {a.analysis.retry_reason}</p>
            {a.detail && <p><strong>Decision:</strong> {a.detail}</p>}
          </details>
        ))}
      </section>
    </div>
  )
}
