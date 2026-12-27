import { useState, useMemo } from 'react'

const SEV_ORDER = { Critical: 0, High: 1, Medium: 2, Low: 3, Informational: 4 }
const MODULES = ['all', 'accessibility', 'security', 'performance', 'functional', 'visual', 'api', 'network', 'browser', 'navigation', 'load', 'other']
const SEVERITIES = ['all', 'Critical', 'High', 'Medium', 'Low', 'Informational']

export default function FindingsTable({ findings = [] }) {
  const stableFindings = useMemo(() => findings.map((f, idx) => ({ ...f, _uid: `${f.id}-${idx}` })), [findings])
  
  const [query, setQuery] = useState('')
  const [severityFilter, setSeverityFilter] = useState('all')
  const [moduleFilter, setModuleFilter] = useState('all')
  const [expanded, setExpanded] = useState(null)
  const [sortDir, setSortDir] = useState('asc') // severity sort

  const filtered = useMemo(() => {
    return stableFindings
      .filter(f => {
        const q = query.toLowerCase()
        const matchesQ = !q || f.title.toLowerCase().includes(q) || f.id.toLowerCase().includes(q) || (f.actual && f.actual.toLowerCase().includes(q))
        const matchesSev = severityFilter === 'all' || f.severity === severityFilter
        const matchesMod = moduleFilter === 'all' || f.module === moduleFilter
        return matchesQ && matchesSev && matchesMod
      })
      .sort((a, b) => {
        const diff = (SEV_ORDER[a.severity] ?? 5) - (SEV_ORDER[b.severity] ?? 5)
        return sortDir === 'asc' ? diff : -diff
      })
  }, [stableFindings, query, severityFilter, moduleFilter, sortDir])

  const counts = useMemo(() => {
    const c = {}
    for (const f of stableFindings) c[f.severity] = (c[f.severity] || 0) + 1
    return c
  }, [stableFindings])

  if (!findings.length) return (
    <div className="empty-state">
      <div className="icon">✅</div>
      <p>No automated findings recorded for this run.</p>
    </div>
  )

  return (
    <div>
      {/* Severity summary chips */}
      <div style={{ display: 'flex', gap: '.5rem', marginBottom: '1rem', flexWrap: 'wrap' }}>
        {['Critical', 'High', 'Medium', 'Low', 'Informational'].map(sev => (
          counts[sev] ? (
            <button
              key={sev}
              className={`badge badge-${sev}`}
              style={{ cursor: 'pointer', border: severityFilter === sev ? '2px solid currentColor' : '2px solid transparent', background: 'none', padding: '.3rem .75rem', fontWeight: 700 }}
              onClick={() => setSeverityFilter(f => f === sev ? 'all' : sev)}
            >
              {counts[sev]} {sev}
            </button>
          ) : null
        ))}
      </div>

      {/* Filter bar */}
      <div className="filter-bar">
        <input
          className="search-input"
          type="search"
          placeholder="🔍 Search findings…"
          aria-label="Search findings"
          value={query}
          onChange={e => setQuery(e.target.value)}
          id="findings-search"
        />
        <select className="filter-select" value={severityFilter} onChange={e => setSeverityFilter(e.target.value)} id="severity-filter">
          {SEVERITIES.map(s => <option key={s} value={s}>{s === 'all' ? 'All Severities' : s}</option>)}
        </select>
        <select className="filter-select" value={moduleFilter} onChange={e => setModuleFilter(e.target.value)} id="module-filter">
          {MODULES.map(m => <option key={m} value={m}>{m === 'all' ? 'All Modules' : m}</option>)}
        </select>
        <button className="btn btn-ghost" style={{ marginLeft: 'auto' }} onClick={() => setSortDir(d => d === 'asc' ? 'desc' : 'asc')}>
          Severity {sortDir === 'asc' ? '↑' : '↓'}
        </button>
        <span className="text-muted">{filtered.length} of {findings.length}</span>
      </div>

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>Severity</th>
              <th>Module</th>
              <th>Title</th>
              <th>Priority</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {filtered.flatMap((f, i) => [
              <tr key={f._uid} style={{ cursor: 'pointer' }} onClick={() => setExpanded(e => e === f._uid ? null : f._uid)}>
                <td><code>{f.id}</code></td>
                <td><span className={`badge badge-${f.severity}`}>{f.severity}</span></td>
                <td><span style={{ background: 'var(--bg-elevated)', borderRadius: '.35rem', padding: '.15rem .5rem', fontSize: '.8rem', color: 'var(--text-secondary)' }}>{f.module}</span></td>
                <td style={{ color: 'var(--text-primary)', fontWeight: 500, maxWidth: '30ch' }}>{f.title}</td>
                <td><span style={{ color: f.priority === 'P1' ? 'var(--danger)' : 'var(--warning)', fontWeight: 600 }}>{f.priority}</span></td>
                <td style={{ color: 'var(--accent-hover)' }}>{expanded === f._uid ? '▲' : '▼'}</td>
              </tr>,
              ...(expanded === f._uid ? [
              <tr key={`${f._uid}-expanded`}>
                    <td colSpan={6} style={{ padding: 0 }}>
                      <div style={{ padding: '1.25rem 1.5rem', background: 'var(--bg-elevated)', borderTop: '1px solid var(--bg-border)' }}>
                        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1.25rem', marginBottom: '1rem' }}>
                          <div>
                            <div style={{ fontSize: '.75rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '.06em', marginBottom: '.35rem' }}>Expected</div>
                            <div style={{ fontSize: '.9rem', color: 'var(--success)' }}>{f.expected}</div>
                          </div>
                          <div>
                            <div style={{ fontSize: '.75rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '.06em', marginBottom: '.35rem' }}>Actual</div>
                            <div style={{ fontSize: '.9rem', color: 'var(--danger)' }}>{f.actual}</div>
                          </div>
                          <div>
                            <div style={{ fontSize: '.75rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '.06em', marginBottom: '.35rem' }}>Root Cause</div>
                            <div style={{ fontSize: '.9rem', color: 'var(--text-secondary)' }}>{f.suggested_root_cause}</div>
                          </div>
                          <div>
                            <div style={{ fontSize: '.75rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '.06em', marginBottom: '.35rem' }}>Suggested Fix</div>
                            <div style={{ fontSize: '.9rem', color: 'var(--text-secondary)' }}>{f.suggested_fix}</div>
                          </div>
                        </div>
                        {f.steps_to_reproduce?.length > 0 && (
                          <div>
                            <div style={{ fontSize: '.75rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '.06em', marginBottom: '.35rem' }}>Steps to Reproduce</div>
                            <ol style={{ paddingLeft: '1.25rem', color: 'var(--text-secondary)', fontSize: '.9rem' }}>
                              {f.steps_to_reproduce.map((s, i) => <li key={i} style={{ marginBottom: '.2rem' }}>{s}</li>)}
                            </ol>
                          </div>
                        )}
                      </div>
                    </td>
                  </tr>
                ] : [])
            ])}
          </tbody>
        </table>
      </div>
    </div>
  )
}
