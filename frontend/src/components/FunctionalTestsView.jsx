import { useState } from 'react'

function artifactUrl(path, runId) {
  if (!path) return ''
  const normalized = String(path).replace(/\\/g, '/')
  const index = normalized.indexOf('artifacts/')
  if (index >= 0) return `/api/${normalized.slice(index)}`
  if (normalized.startsWith('/')) return normalized
  if (normalized.includes('/evidence/')) {
    const suffix = normalized.split('/evidence/')[1] ? `evidence/${normalized.split('/evidence/')[1]}` : 'evidence'
    return `/api/artifacts/${runId}/${suffix}`
  }
  return `/api/artifacts/${runId}/evidence/${normalized.split('/').pop()}`
}

export default function FunctionalTestsView({ testCases = [], runId }) {
  const [filterStatus, setFilterStatus] = useState('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedTest, setSelectedTest] = useState(null)
  const [expandedIds, setExpandedIds] = useState(new Set())

  const funcTests = testCases.filter(t => t.id && t.id.startsWith('FUNC-'))
  const displayTests = funcTests.length > 0 ? funcTests : testCases

  // Compute metrics with explicit denominator
  const total = displayTests.length
  const passed = displayTests.filter(t => t.status === 'passed').length
  const failed = displayTests.filter(t => t.status === 'failed').length
  const blocked = displayTests.filter(t => ['blocked', 'skipped'].includes(t.status)).length
  const errors = displayTests.filter(t => t.status === 'error').length
  const executed = passed + failed + errors
  const passRate = executed > 0 ? ((passed / executed) * 100).toFixed(1) : '0.0'
  const totalDurationS = (displayTests.reduce((acc, t) => acc + (t.duration_ms || 0), 0) / 1000).toFixed(2)

  // Filtering
  const filteredTests = displayTests.filter(t => {
    if (filterStatus === 'passed' && t.status !== 'passed') return false
    if (filterStatus === 'failed' && t.status !== 'failed') return false
    if (filterStatus === 'blocked' && !['blocked', 'skipped'].includes(t.status)) return false
    if (filterStatus === 'error' && t.status !== 'error') return false

    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase()
      const matchId = (t.id || '').toLowerCase().includes(q)
      const matchTitle = (t.title || '').toLowerCase().includes(q)
      const matchCat = (t.category || '').toLowerCase().includes(q)
      const matchActual = (t.actual || '').toLowerCase().includes(q)
      return matchId || matchTitle || matchCat || matchActual
    }
    return true
  })

  const toggleExpand = (id) => {
    setExpandedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const getStatusBadgeClass = (status) => {
    if (status === 'passed') return 'badge-Low'
    if (status === 'failed') return 'badge-Critical'
    if (status === 'blocked' || status === 'skipped') return 'badge-Medium'
    if (status === 'error') return 'badge-High'
    return 'badge-Informational'
  }

  return (
    <div className="functional-tests-container">
      {/* Metric Stat Cards */}
      <div className="stat-grid" style={{ marginBottom: '1.5rem' }}>
        <div className="stat-card">
          <div className="value">{total}</div>
          <div className="label">Total Tests</div>
        </div>
        <div className="stat-card">
          <div className="value" style={{ color: 'var(--success)' }}>{passed}</div>
          <div className="label">Passed</div>
        </div>
        <div className="stat-card">
          <div className="value" style={{ color: failed > 0 ? 'var(--danger)' : 'var(--text-secondary)' }}>
            {failed}
          </div>
          <div className="label">Failed</div>
        </div>
        <div className="stat-card">
          <div className="value" style={{ color: blocked > 0 ? 'var(--warning)' : 'var(--text-secondary)' }}>
            {blocked}
          </div>
          <div className="label">Blocked</div>
        </div>
        <div className="stat-card">
          <div className="value" style={{ color: errors > 0 ? '#a855f7' : 'var(--text-secondary)' }}>
            {errors}
          </div>
          <div className="label">Errors</div>
        </div>
        <div className="stat-card">
          <div className="value" style={{ color: Number(passRate) >= 80 ? 'var(--success)' : 'var(--warning)' }}>
            {passRate}%
          </div>
          <div className="label">Pass Rate ({passed}/{executed} executed)</div>
        </div>
        <div className="stat-card">
          <div className="value">{totalDurationS}s</div>
          <div className="label">Execution Duration</div>
        </div>
      </div>

      {/* Toolbar: Filters and CSV Downloads */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '1rem', marginBottom: '1rem' }}>
        <div style={{ display: 'flex', gap: '.5rem', alignItems: 'center' }}>
          {['all', 'passed', 'failed', 'blocked', 'error'].map(status => (
            <button
              key={status}
              className={`btn btn-sm ${filterStatus === status ? 'btn-primary' : 'btn-ghost'}`}
              onClick={() => setFilterStatus(status)}
              style={{ textTransform: 'capitalize' }}
            >
              {status}
            </button>
          ))}
          <input
            type="text"
            placeholder="Filter tests..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            style={{
              background: 'var(--bg-surface)',
              border: '1px solid var(--bg-border)',
              borderRadius: 'var(--radius-sm)',
              padding: '.35rem .75rem',
              color: 'var(--text-primary)',
              fontSize: '.85rem',
              marginLeft: '.5rem'
            }}
          />
        </div>
        <div style={{ display: 'flex', gap: '.5rem' }}>
          <a
            href={`/api/runs/${runId}/report/download?format=functional_csv`}
            download
            className="btn btn-sm btn-ghost"
            title="Download dedicated functional test results CSV"
          >
            📥 Functional CSV
          </a>
          <a
            href={`/api/runs/${runId}/report/download?format=test_cases_csv`}
            download
            className="btn btn-sm btn-ghost"
            title="Download all test cases CSV"
          >
            📥 All Tests CSV
          </a>
        </div>
      </div>

      {/* Tests Table */}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>Category</th>
              <th>Test Case</th>
              <th>Status</th>
              <th>Duration</th>
              <th>Assertions</th>
              <th>Actual Outcome / Reason</th>
              <th>Evidence</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {filteredTests.map((tc, idx) => {
              const isExpanded = expandedIds.has(tc.id)
              const assertions = tc.assertion_results || []
              const passedAssertions = assertions.filter(a => a.passed).length
              const hasFailure = tc.status === 'failed' || tc.status === 'error'

              return (
                <>
                  <tr key={`${tc.id}-${idx}`} style={{ cursor: 'pointer' }} onClick={() => toggleExpand(tc.id)}>
                    <td><code>{tc.id}</code></td>
                    <td>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '.25rem', alignItems: 'flex-start' }}>
                        <span style={{ background: 'var(--bg-elevated)', borderRadius: '.35rem', padding: '.15rem .5rem', fontSize: '.75rem', color: 'var(--text-secondary)' }}>
                          {tc.category}
                        </span>
                        <span style={{
                          background: tc.provenance === 'ai_generated' ? 'rgba(168, 85, 247, 0.15)' : tc.provenance === 'heuristic' ? 'rgba(59, 130, 246, 0.15)' : 'rgba(100, 116, 139, 0.15)',
                          color: tc.provenance === 'ai_generated' ? '#c084fc' : tc.provenance === 'heuristic' ? '#60a5fa' : '#94a3b8',
                          border: `1px solid ${tc.provenance === 'ai_generated' ? 'rgba(168, 85, 247, 0.3)' : tc.provenance === 'heuristic' ? 'rgba(59, 130, 246, 0.3)' : 'rgba(100, 116, 139, 0.3)'}`,
                          borderRadius: '.35rem',
                          padding: '.1rem .4rem',
                          fontSize: '.68rem',
                          fontWeight: 500
                        }}>
                          {tc.provenance === 'ai_generated' ? 'AI' : tc.provenance === 'heuristic' ? 'Heuristic' : 'Predefined'}
                        </span>
                      </div>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>{tc.title}</div>
                      {tc.description && (
                        <div style={{ fontSize: '.78rem', color: 'var(--text-secondary)', marginTop: '.15rem' }}>
                          {tc.description}
                        </div>
                      )}
                    </td>
                    <td>
                      <span className={`badge ${getStatusBadgeClass(tc.status)}`}>
                        {tc.status ? tc.status.toUpperCase() : 'PENDING'}
                      </span>
                    </td>
                    <td style={{ fontSize: '.85rem' }}>
                      {tc.duration_ms ? `${tc.duration_ms.toFixed(0)} ms` : '—'}
                    </td>
                    <td style={{ fontSize: '.85rem' }}>
                      {assertions.length > 0 ? (
                        <span style={{ color: passedAssertions === assertions.length ? 'var(--success)' : 'var(--danger)' }}>
                          {passedAssertions}/{assertions.length} passed
                        </span>
                      ) : '—'}
                    </td>
                    <td style={{ fontSize: '.85rem', maxWidth: '35ch' }}>
                      <div style={{ color: hasFailure ? 'var(--danger)' : 'var(--text-primary)' }}>
                        {tc.actual || tc.failure_reason || '—'}
                      </div>
                      {tc.failure_reason && tc.actual && tc.failure_reason !== tc.actual && (
                        <div style={{ fontSize: '.75rem', color: 'var(--danger)', marginTop: '.2rem' }}>
                          {tc.failure_reason}
                        </div>
                      )}
                      {tc.failure_diagnosis && (
                        <div style={{ fontSize: '.75rem', color: '#f43f5e', marginTop: '.25rem', background: 'rgba(244, 63, 94, 0.1)', padding: '.2rem .4rem', borderRadius: '.25rem', border: '1px solid rgba(244, 63, 94, 0.2)' }}>
                          🔍 <strong>Diagnosis:</strong> {tc.failure_diagnosis}
                        </div>
                      )}
                      {tc.cleanup_error && (
                        <div style={{ fontSize: '.75rem', color: 'var(--warning)', marginTop: '.25rem' }}>
                          ⚠️ <strong>Cleanup:</strong> {tc.cleanup_error}
                        </div>
                      )}
                    </td>
                    <td>
                      <div style={{ display: 'flex', gap: '.3rem', flexWrap: 'wrap' }}>
                        {(tc.evidence || []).map((ev, evIdx) => (
                          ev.path ? (
                            <a
                              key={evIdx}
                              href={artifactUrl(ev.path, runId)}
                              target="_blank"
                              rel="noreferrer"
                              onClick={(e) => e.stopPropagation()}
                              className="btn btn-sm btn-ghost"
                              style={{ padding: '.1rem .4rem', fontSize: '.7rem' }}
                            >
                              {ev.kind === 'trace' ? '🔍 Trace' : '📸 Image'}
                            </a>
                          ) : null
                        ))}
                        {(!tc.evidence || tc.evidence.length === 0) && <span style={{ color: 'var(--text-secondary)' }}>—</span>}
                      </div>
                    </td>
                    <td>
                      <button
                        className="btn btn-sm btn-ghost"
                        style={{ fontSize: '.75rem' }}
                        onClick={(e) => {
                          e.stopPropagation()
                          setSelectedTest(tc)
                        }}
                      >
                        Details
                      </button>
                    </td>
                  </tr>

                  {/* Expanded Row: Quick View */}
                  {isExpanded && (
                    <tr key={`${tc.id}-expanded`}>
                      <td colSpan={9} style={{ background: 'var(--bg-elevated)', padding: '1rem' }}>
                        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem', fontSize: '.85rem' }}>
                          <div>
                            <strong>Expected Behavior:</strong>
                            <p style={{ color: 'var(--text-secondary)', marginTop: '.25rem' }}>{tc.expected || '—'}</p>

                            {tc.preconditions && tc.preconditions.length > 0 && (
                              <div style={{ marginTop: '.75rem' }}>
                                <strong>Preconditions:</strong>
                                <ul style={{ paddingLeft: '1.25rem', marginTop: '.25rem', color: 'var(--text-secondary)' }}>
                                  {tc.preconditions.map((p, i) => <li key={i}>{p}</li>)}
                                </ul>
                              </div>
                            )}

                            {tc.steps && tc.steps.length > 0 && (
                              <div style={{ marginTop: '.75rem' }}>
                                <strong>Test Steps:</strong>
                                <ol style={{ paddingLeft: '1.25rem', marginTop: '.25rem', color: 'var(--text-secondary)' }}>
                                  {tc.steps.map((s, i) => <li key={i}>{s}</li>)}
                                </ol>
                              </div>
                            )}
                          </div>

                          <div>
                            <strong>Assertion Verification Breakdown ({assertions.length}):</strong>
                            {assertions.length > 0 ? (
                              <div style={{ marginTop: '.25rem', display: 'flex', flexDirection: 'column', gap: '.35rem' }}>
                                {assertions.map((a, i) => (
                                  <div
                                    key={i}
                                    style={{
                                      padding: '.4rem .6rem',
                                      borderRadius: '.35rem',
                                      background: a.passed ? 'rgba(34, 197, 94, 0.1)' : 'rgba(239, 68, 68, 0.1)',
                                      border: `1px solid ${a.passed ? 'var(--success)' : 'var(--danger)'}`,
                                      fontSize: '.8rem'
                                    }}
                                  >
                                    <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 600 }}>
                                      <span>{a.name || a.assertion_type}</span>
                                      <span style={{ color: a.passed ? 'var(--success)' : 'var(--danger)' }}>
                                        {a.passed ? '✓ PASSED' : '✗ FAILED'}
                                      </span>
                                    </div>
                                    <div style={{ color: 'var(--text-secondary)', marginTop: '.15rem' }}>
                                      {a.message || `Expected: ${String(a.expected)} | Actual: ${String(a.actual)}`}
                                    </div>
                                  </div>
                                ))}
                              </div>
                            ) : (
                              <p style={{ color: 'var(--text-secondary)', marginTop: '.25rem' }}>No assertions recorded.</p>
                            )}

                            {tc.console_errors && tc.console_errors.length > 0 && (
                              <div style={{ marginTop: '.75rem' }}>
                                <strong style={{ color: 'var(--warning)' }}>Console Errors ({tc.console_errors.length}):</strong>
                                <ul style={{ paddingLeft: '1.25rem', marginTop: '.25rem', color: 'var(--danger)', fontSize: '.75rem' }}>
                                  {tc.console_errors.slice(0, 5).map((err, i) => <li key={i}>{err}</li>)}
                                </ul>
                              </div>
                            )}
                          </div>
                        </div>

                        {tc.step_results && tc.step_results.length > 0 && (
                          <div style={{ marginTop: '1.25rem', paddingTop: '1rem', borderTop: '1px solid var(--bg-border)' }}>
                            <strong style={{ fontSize: '.88rem' }}>Step-by-Step State Verification ({tc.step_results.length} steps):</strong>
                            <div className="table-wrap" style={{ marginTop: '.5rem' }}>
                              <table style={{ fontSize: '.8rem', width: '100%' }}>
                                <thead>
                                  <tr>
                                    <th style={{ width: '3rem' }}>#</th>
                                    <th>Step Description</th>
                                    <th>Action</th>
                                    <th>Expected State</th>
                                    <th>Actual State</th>
                                    <th style={{ width: '5rem' }}>Status</th>
                                    <th style={{ width: '5rem' }}>Duration</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {tc.step_results.map((sr, sIdx) => (
                                    <tr key={sIdx}>
                                      <td><strong>{sr.step_number}</strong></td>
                                      <td>{sr.description}</td>
                                      <td><code>{sr.action}</code></td>
                                      <td style={{ color: 'var(--text-secondary)' }}>{sr.expected_state}</td>
                                      <td style={{ color: sr.status === 'passed' ? 'var(--text-primary)' : 'var(--danger)' }}>
                                        {sr.actual_state}
                                      </td>
                                      <td>
                                        <span className={`badge ${getStatusBadgeClass(sr.status)}`} style={{ fontSize: '.7rem', padding: '.15rem .45rem' }}>
                                          {sr.status ? sr.status.toUpperCase() : 'PASSED'}
                                        </span>
                                      </td>
                                      <td style={{ fontSize: '.75rem' }}>
                                        {sr.duration_ms ? `${sr.duration_ms.toFixed(0)} ms` : '—'}
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          </div>
                        )}
                      </td>
                    </tr>
                  )}
                </>
              )
            })}

            {filteredTests.length === 0 && (
              <tr>
                <td colSpan={9} className="text-muted" style={{ textAlign: 'center', padding: '2rem' }}>
                  No functional test cases matching filter.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {/* Detail Modal for Selected Test */}
      {selectedTest && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(0,0,0,0.7)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 1000,
            padding: '1.5rem',
          }}
          onClick={() => setSelectedTest(null)}
        >
          <div
            style={{
              background: 'var(--bg-surface)',
              border: '1px solid var(--bg-border)',
              borderRadius: 'var(--radius-lg)',
              maxWidth: '800px',
              width: '100%',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: '1.5rem',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '1rem' }}>
              <div>
                <h2>{selectedTest.title}</h2>
                <div style={{ display: 'flex', gap: '.5rem', alignItems: 'center', marginTop: '.25rem' }}>
                  <code>{selectedTest.id}</code>
                  <span className={`badge ${getStatusBadgeClass(selectedTest.status)}`}>
                    {selectedTest.status ? selectedTest.status.toUpperCase() : 'PENDING'}
                  </span>
                  <span style={{
                    background: selectedTest.provenance === 'ai_generated' ? 'rgba(168, 85, 247, 0.15)' : selectedTest.provenance === 'heuristic' ? 'rgba(59, 130, 246, 0.15)' : 'rgba(100, 116, 139, 0.15)',
                    color: selectedTest.provenance === 'ai_generated' ? '#c084fc' : selectedTest.provenance === 'heuristic' ? '#60a5fa' : '#94a3b8',
                    border: `1px solid ${selectedTest.provenance === 'ai_generated' ? 'rgba(168, 85, 247, 0.3)' : selectedTest.provenance === 'heuristic' ? 'rgba(59, 130, 246, 0.3)' : 'rgba(100, 116, 139, 0.3)'}`,
                    borderRadius: '.35rem',
                    padding: '.15rem .45rem',
                    fontSize: '.72rem',
                    fontWeight: 500
                  }}>
                    {selectedTest.provenance === 'ai_generated' ? 'AI Generated' : selectedTest.provenance === 'heuristic' ? 'Heuristic Discovered' : 'Predefined Baseline'}
                  </span>
                  <span style={{ fontSize: '.8rem', color: 'var(--text-secondary)' }}>
                    Duration: {selectedTest.duration_ms ? `${selectedTest.duration_ms.toFixed(0)} ms` : '—'}
                  </span>
                </div>
              </div>
              <button className="btn btn-ghost" onClick={() => setSelectedTest(null)}>✕</button>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem', fontSize: '.9rem' }}>
              <div>
                <strong>Description:</strong>
                <p style={{ color: 'var(--text-secondary)' }}>{selectedTest.description || '—'}</p>
              </div>

              {selectedTest.rationale && (
                <div style={{ background: 'rgba(168, 85, 247, 0.08)', padding: '.75rem 1rem', borderRadius: '.5rem', border: '1px solid rgba(168, 85, 247, 0.25)' }}>
                  <strong style={{ color: '#c084fc', display: 'flex', alignItems: 'center', gap: '.4rem' }}>
                    💡 Discovery Rationale:
                  </strong>
                  <p style={{ color: 'var(--text-primary)', marginTop: '.35rem', lineHeight: 1.5 }}>
                    {selectedTest.rationale}
                  </p>
                  {selectedTest.source_observation && (
                    <div style={{ marginTop: '.5rem', fontSize: '.8rem', color: '#a855f7' }}>
                      <strong>Source Observation:</strong> <code style={{ background: 'rgba(0,0,0,0.3)', padding: '.15rem .4rem', borderRadius: '.25rem' }}>{selectedTest.source_observation}</code>
                    </div>
                  )}
                </div>
              )}

              <div>
                <strong>Expected Behavior:</strong>
                <p style={{ color: 'var(--text-secondary)' }}>{selectedTest.expected || '—'}</p>
              </div>

              <div>
                <strong>Actual Result:</strong>
                <p style={{ color: selectedTest.status === 'failed' ? 'var(--danger)' : 'var(--text-primary)' }}>
                  {selectedTest.actual || '—'}
                </p>
                {selectedTest.failure_reason && (
                  <div style={{ color: 'var(--danger)', fontSize: '.85rem', marginTop: '.25rem' }}>
                    <strong>Failure Details:</strong> {selectedTest.failure_reason}
                  </div>
                )}
                {selectedTest.failure_diagnosis && (
                  <div style={{ color: '#f43f5e', fontSize: '.85rem', marginTop: '.35rem', background: 'rgba(244, 63, 94, 0.1)', padding: '.4rem .6rem', borderRadius: '.35rem', border: '1px solid rgba(244, 63, 94, 0.2)' }}>
                    <strong>🔍 Root Cause Diagnosis:</strong> {selectedTest.failure_diagnosis}
                  </div>
                )}
                {selectedTest.cleanup_error && (
                  <div style={{ color: 'var(--warning)', fontSize: '.85rem', marginTop: '.35rem' }}>
                    <strong>⚠️ Cleanup Warning:</strong> {selectedTest.cleanup_error}
                  </div>
                )}
              </div>

              {selectedTest.step_results && selectedTest.step_results.length > 0 && (
                <div>
                  <strong>Step-by-Step State Verification ({selectedTest.step_results.length} steps):</strong>
                  <div className="table-wrap" style={{ marginTop: '.5rem' }}>
                    <table style={{ fontSize: '.8rem', width: '100%' }}>
                      <thead>
                        <tr>
                          <th style={{ width: '3rem' }}>#</th>
                          <th>Step Description</th>
                          <th>Action</th>
                          <th>Expected State</th>
                          <th>Actual State</th>
                          <th style={{ width: '5rem' }}>Status</th>
                          <th style={{ width: '5rem' }}>Duration</th>
                        </tr>
                      </thead>
                      <tbody>
                        {selectedTest.step_results.map((sr, sIdx) => (
                          <tr key={sIdx}>
                            <td><strong>{sr.step_number}</strong></td>
                            <td>{sr.description}</td>
                            <td><code>{sr.action}</code></td>
                            <td style={{ color: 'var(--text-secondary)' }}>{sr.expected_state}</td>
                            <td style={{ color: sr.status === 'passed' ? 'var(--text-primary)' : 'var(--danger)' }}>
                              {sr.actual_state}
                            </td>
                            <td>
                              <span className={`badge ${getStatusBadgeClass(sr.status)}`} style={{ fontSize: '.7rem', padding: '.15rem .45rem' }}>
                                {sr.status ? sr.status.toUpperCase() : 'PASSED'}
                              </span>
                            </td>
                            <td style={{ fontSize: '.75rem' }}>
                              {sr.duration_ms ? `${sr.duration_ms.toFixed(0)} ms` : '—'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {selectedTest.assertion_results && selectedTest.assertion_results.length > 0 && (
                <div>
                  <strong>Assertion Results:</strong>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '.5rem', marginTop: '.5rem' }}>
                    {selectedTest.assertion_results.map((ar, i) => (
                      <div
                        key={i}
                        style={{
                          padding: '.6rem',
                          borderRadius: '.35rem',
                          background: 'var(--bg-elevated)',
                          borderLeft: `4px solid ${ar.passed ? 'var(--success)' : 'var(--danger)'}`
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 600 }}>
                          <span>{ar.name || ar.assertion_type}</span>
                          <span style={{ color: ar.passed ? 'var(--success)' : 'var(--danger)' }}>
                            {ar.passed ? 'PASSED' : 'FAILED'}
                          </span>
                        </div>
                        <div style={{ fontSize: '.8rem', color: 'var(--text-secondary)', marginTop: '.25rem' }}>
                          {ar.message}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Evidence Attachments */}
              {selectedTest.evidence && selectedTest.evidence.length > 0 && (
                <div>
                  <strong>Captured Evidence:</strong>
                  <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap', marginTop: '.5rem' }}>
                    {selectedTest.evidence.map((ev, i) => (
                      <div key={i} style={{ border: '1px solid var(--bg-border)', borderRadius: '.5rem', padding: '.75rem' }}>
                        <div><strong>{ev.kind.toUpperCase()}:</strong> {ev.detail}</div>
                        {ev.path && ev.kind === 'screenshot' && (
                          <img
                            src={artifactUrl(ev.path, runId)}
                            alt="evidence"
                            style={{ maxWidth: '300px', borderRadius: '.35rem', marginTop: '.5rem', cursor: 'zoom-in' }}
                            onClick={() => window.open(artifactUrl(ev.path, runId), '_blank')}
                          />
                        )}
                        {ev.path && ev.kind === 'trace' && (
                          <a
                            href={artifactUrl(ev.path, runId)}
                            download
                            className="btn btn-sm btn-primary"
                            style={{ marginTop: '.5rem', display: 'inline-block' }}
                          >
                            📥 Download Playwright Trace
                          </a>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
