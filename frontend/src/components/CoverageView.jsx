import React from 'react'

export default function CoverageView({ coverage, runId }) {
  if (!coverage || coverage.error || Object.keys(coverage).length === 0) {
    return (
      <div className="empty-state" style={{ padding: '3rem 1rem', textAlign: 'center' }}>
        <div style={{ fontSize: '2.5rem', marginBottom: '1rem' }}>📊</div>
        <h3>No Coverage Data Recorded</h3>
        <p className="text-muted" style={{ maxWidth: '480px', margin: '0 auto' }}>
          Coverage intelligence is generated after application exploration and functional testing.
        </p>
      </div>
    )
  }

  const metrics = coverage.metrics || {}
  const gaps = coverage.gaps || []
  const edges = coverage.edges || []
  const recommendedTests = coverage.recommended_tests || []
  const nodes = coverage.nodes || []
  const incrementalGains = coverage.incremental_gains || []

  const pageCovPct = typeof coverage.page_coverage_pct === 'number' ? coverage.page_coverage_pct : 0
  const elementCovPct = typeof coverage.element_coverage_pct === 'number' ? coverage.element_coverage_pct : 0
  const transitionCovPct = typeof coverage.transition_coverage_pct === 'number' ? coverage.transition_coverage_pct : 0
  const assertionPassRatePct = typeof coverage.assertion_pass_rate_pct === 'number' ? coverage.assertion_pass_rate_pct : 0

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      {/* Header & Disclaimer */}
      <div>
        <h2 style={{ fontSize: '1.25rem', fontWeight: 700, margin: '0 0 .35rem 0', color: 'var(--text-primary)' }}>
          Application Coverage Intelligence
        </h2>
        <div style={{
          background: 'rgba(56, 189, 248, 0.08)',
          border: '1px solid rgba(56, 189, 248, 0.25)',
          borderRadius: 'var(--radius-md)',
          padding: '.85rem 1rem',
          fontSize: '.85rem',
          color: 'var(--text-secondary)',
          lineHeight: 1.5
        }}>
          <strong style={{ color: '#38bdf8' }}>ℹ️ Coverage Notice: </strong>
          {metrics.disclaimer || 'DOM-element and transition coverage reflect observable interface states exercised during testing, but do not guarantee complete business-logic or branch coverage.'}
        </div>
      </div>

      {/* Primary Metrics Grid */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '1rem' }}>
        <div className="card" style={{ borderLeft: '4px solid #38bdf8' }}>
          <div style={{ fontSize: '1.8rem', fontWeight: 800, color: '#38bdf8' }}>{pageCovPct}%</div>
          <div style={{ fontSize: '.75rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginTop: '.25rem' }}>
            Page Coverage
          </div>
          <div style={{ fontSize: '.8rem', color: 'var(--text-secondary)', marginTop: '.35rem' }}>
            {metrics.visited_pages || 0} of {metrics.discovered_pages || 0} routes visited
          </div>
        </div>

        <div className="card" style={{ borderLeft: '4px solid #c084fc' }}>
          <div style={{ fontSize: '1.8rem', fontWeight: 800, color: '#c084fc' }}>{elementCovPct}%</div>
          <div style={{ fontSize: '.75rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginTop: '.25rem' }}>
            Interactive Element Coverage
          </div>
          <div style={{ fontSize: '.8rem', color: 'var(--text-secondary)', marginTop: '.35rem' }}>
            {metrics.exercised_interactive_elements || 0} of {metrics.observed_interactive_elements || 0} controls exercised
          </div>
        </div>

        <div className="card" style={{ borderLeft: '4px solid #22c55e' }}>
          <div style={{ fontSize: '1.8rem', fontWeight: 800, color: '#22c55e' }}>{transitionCovPct}%</div>
          <div style={{ fontSize: '.75rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginTop: '.25rem' }}>
            Transition Coverage
          </div>
          <div style={{ fontSize: '.8rem', color: 'var(--text-secondary)', marginTop: '.35rem' }}>
            {metrics.verified_transitions || 0} of {metrics.discovered_transitions || 0} transitions verified
          </div>
        </div>

        <div className="card" style={{ borderLeft: '4px solid #f59e0b' }}>
          <div style={{ fontSize: '1.8rem', fontWeight: 800, color: '#f59e0b' }}>{assertionPassRatePct}%</div>
          <div style={{ fontSize: '.75rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginTop: '.25rem' }}>
            Assertion Pass Rate
          </div>
          <div style={{ fontSize: '.8rem', color: 'var(--text-secondary)', marginTop: '.35rem' }}>
            {metrics.assertions_passed || 0} of {metrics.assertions_executed || 0} assertions passed
          </div>
        </div>
      </div>

      {/* Mutually Exclusive Transition State Partition */}
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '.5rem' }}>
          <span style={{ fontSize: '.85rem', fontWeight: 600, color: 'var(--text-primary)' }}>
            Transition State Partition ({metrics.discovered_transitions || 0} discovered)
          </span>
          <span style={{
            fontSize: '.78rem',
            padding: '.2rem .6rem',
            borderRadius: '12px',
            background: 'rgba(56, 189, 248, 0.12)',
            color: '#38bdf8',
            border: '1px solid rgba(56, 189, 248, 0.25)',
            fontWeight: 600
          }}>
            Lifecycle Attempted: {metrics.attempted_transitions || 0} (verified + failed)
          </span>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: '.75rem' }}>
          <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderLeft: '3px solid #22c55e', borderRadius: 'var(--radius-md)', padding: '.75rem 1rem', textAlign: 'center' }}>
            <div style={{ fontSize: '1.3rem', fontWeight: 700, color: '#22c55e' }}>{metrics.verified_transitions || 0}</div>
            <div style={{ fontSize: '.75rem', color: 'var(--text-muted)' }}>Verified</div>
          </div>
          <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderLeft: '3px solid #ef4444', borderRadius: 'var(--radius-md)', padding: '.75rem 1rem', textAlign: 'center' }}>
            <div style={{ fontSize: '1.3rem', fontWeight: 700, color: '#ef4444' }}>{metrics.failed_transitions || 0}</div>
            <div style={{ fontSize: '.75rem', color: 'var(--text-muted)' }}>Failed</div>
          </div>
          <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderLeft: '3px solid #f97316', borderRadius: 'var(--radius-md)', padding: '.75rem 1rem', textAlign: 'center' }}>
            <div style={{ fontSize: '1.3rem', fontWeight: 700, color: '#f97316' }}>{metrics.blocked_transitions || 0}</div>
            <div style={{ fontSize: '.75rem', color: 'var(--text-muted)' }}>Blocked</div>
          </div>
          <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderLeft: '3px solid #94a3b8', borderRadius: 'var(--radius-md)', padding: '.75rem 1rem', textAlign: 'center' }}>
            <div style={{ fontSize: '1.3rem', fontWeight: 700, color: '#94a3b8' }}>{metrics.untested_transitions || 0}</div>
            <div style={{ fontSize: '.75rem', color: 'var(--text-muted)' }}>Untested</div>
          </div>
        </div>
      </div>

      {/* Prioritized Coverage Gaps Section */}
      <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '1.25rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '.75rem' }}>
          <h3 style={{ margin: 0, fontSize: '1.1rem', fontWeight: 600 }}>
            Ranked Coverage Gaps ({gaps.length})
          </h3>
          <span style={{ fontSize: '.78rem', color: 'var(--text-muted)' }}>
            Sorted by explainable risk weight
          </span>
        </div>
        <p style={{ fontSize: '.82rem', color: 'var(--text-muted)', margin: '0 0 1rem 0' }}>
          <em>Gaps identify untested paths prioritized by user journey impact, forms, and observed errors. Untested interactions are not assumed defective.</em>
        </p>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '.85rem' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--bg-border)', textAlign: 'left', color: 'var(--text-muted)' }}>
                <th style={{ padding: '.5rem .75rem' }}>Gap ID</th>
                <th style={{ padding: '.5rem .75rem' }}>Category</th>
                <th style={{ padding: '.5rem .75rem' }}>Target Route / Component</th>
                <th style={{ padding: '.5rem .75rem' }}>Priority & Score</th>
                <th style={{ padding: '.5rem .75rem' }}>Explainable Rationale</th>
              </tr>
            </thead>
            <tbody>
              {gaps.length === 0 ? (
                <tr>
                  <td colSpan={5} style={{ padding: '1rem', textAlign: 'center', color: 'var(--text-muted)' }}>
                    No critical coverage gaps identified.
                  </td>
                </tr>
              ) : (
                gaps.map((gap, i) => (
                  <tr key={gap.id || i} style={{ borderBottom: '1px solid var(--bg-border)' }}>
                    <td style={{ padding: '.6rem .75rem', fontFamily: 'monospace' }}>
                      <code>{gap.id}</code>
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <span style={{ textTransform: 'capitalize' }}>{gap.category?.replace('_', ' ')}</span>
                    </td>
                    <td style={{ padding: '.6rem .75rem', maxWidth: '280px', wordBreak: 'break-all' }}>
                      {gap.target}
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <span style={{
                        padding: '.2rem .5rem',
                        borderRadius: '4px',
                        fontWeight: 600,
                        fontSize: '.75rem',
                        background: gap.priority === 'high' ? '#b91c1c' : (gap.priority === 'medium' ? '#b45309' : '#475569'),
                        color: '#fff'
                      }}>
                        {gap.priority?.toUpperCase()} ({gap.score})
                      </span>
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <ul style={{ margin: 0, paddingLeft: '1.1rem', fontSize: '.82rem', color: 'var(--text-secondary)' }}>
                        {(gap.reasons || []).map((r, rIdx) => (
                          <li key={rIdx}>{r}</li>
                        ))}
                      </ul>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Recommended Risk-Based Tests Section */}
      <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '1.25rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '.75rem' }}>
          <h3 style={{ margin: 0, fontSize: '1.1rem', fontWeight: 600 }}>
            Recommended Additional Tests ({recommendedTests.length})
          </h3>
          <span style={{ fontSize: '.78rem', color: 'var(--text-muted)' }}>
            Safety-checked proposals to close coverage gaps
          </span>
        </div>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '.85rem' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--bg-border)', textAlign: 'left', color: 'var(--text-muted)' }}>
                <th style={{ padding: '.5rem .75rem' }}>Test ID</th>
                <th style={{ padding: '.5rem .75rem' }}>Provenance</th>
                <th style={{ padding: '.5rem .75rem' }}>Title</th>
                <th style={{ padding: '.5rem .75rem' }}>Priority</th>
                <th style={{ padding: '.5rem .75rem' }}>Rationale & Observation</th>
                <th style={{ padding: '.5rem .75rem' }}>Expected Outcome</th>
              </tr>
            </thead>
            <tbody>
              {recommendedTests.length === 0 ? (
                <tr>
                  <td colSpan={6} style={{ padding: '1rem', textAlign: 'center', color: 'var(--text-muted)' }}>
                    No additional tests proposed.
                  </td>
                </tr>
              ) : (
                recommendedTests.map((t, i) => (
                  <tr key={t.id || i} style={{ borderBottom: '1px solid var(--bg-border)' }}>
                    <td style={{ padding: '.6rem .75rem', fontFamily: 'monospace' }}>
                      <code>{t.id}</code>
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <span style={{
                        padding: '.15rem .45rem',
                        borderRadius: '4px',
                        fontSize: '.75rem',
                        fontWeight: 600,
                        background: t.provenance === 'ai_generated' ? '#581c87' : '#1e3a8a',
                        color: t.provenance === 'ai_generated' ? '#c084fc' : '#93c5fd'
                      }}>
                        {t.provenance}
                      </span>
                    </td>
                    <td style={{ padding: '.6rem .75rem', fontWeight: 600 }}>{t.title}</td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <span style={{ textTransform: 'capitalize' }}>{t.priority}</span>
                    </td>
                    <td style={{ padding: '.6rem .75rem', fontSize: '.82rem', color: 'var(--text-secondary)' }}>
                      <div>{t.rationale || t.description}</div>
                      {t.source_observation && (
                        <div style={{ fontSize: '.75rem', color: 'var(--text-muted)', marginTop: '.25rem' }}>
                          Ref: {t.source_observation}
                        </div>
                      )}
                    </td>
                    <td style={{ padding: '.6rem .75rem', fontSize: '.82rem' }}>{t.expected}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Incremental Coverage Gains Section */}
      <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '1.25rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '.75rem' }}>
          <h3 style={{ margin: 0, fontSize: '1.1rem', fontWeight: 600 }}>
            Incremental Coverage Gains ({incrementalGains.length})
          </h3>
          <span style={{ fontSize: '.78rem', color: 'var(--text-muted)' }}>
            Sequential tracking of newly verified entities per test
          </span>
        </div>
        <p style={{ fontSize: '.82rem', color: 'var(--text-muted)', margin: '0 0 1rem 0' }}>
          <em>Tracks whether each test discovered or verified new application behaviors, controls, or transitions, or repeated previously verified coverage.</em>
        </p>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '.85rem' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--bg-border)', textAlign: 'left', color: 'var(--text-muted)' }}>
                <th style={{ padding: '.5rem .75rem' }}>Test ID</th>
                <th style={{ padding: '.5rem .75rem' }}>Provenance</th>
                <th style={{ padding: '.5rem .75rem' }}>Status</th>
                <th style={{ padding: '.5rem .75rem' }}>Coverage Credit</th>
                <th style={{ padding: '.5rem .75rem' }}>New Transitions</th>
                <th style={{ padding: '.5rem .75rem' }}>New Elements</th>
                <th style={{ padding: '.5rem .75rem' }}>Credit Summary</th>
              </tr>
            </thead>
            <tbody>
              {incrementalGains.length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ padding: '1rem', textAlign: 'center', color: 'var(--text-muted)' }}>
                    No incremental coverage events recorded.
                  </td>
                </tr>
              ) : (
                incrementalGains.map((ig, i) => (
                  <tr key={ig.test_id || i} style={{ borderBottom: '1px solid var(--bg-border)' }}>
                    <td style={{ padding: '.6rem .75rem', fontFamily: 'monospace' }}>
                      <code>{ig.test_id}</code>
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <span style={{
                        padding: '.15rem .45rem',
                        borderRadius: '4px',
                        fontSize: '.75rem',
                        fontWeight: 600,
                        background: ig.provenance === 'ai_generated' ? '#581c87' : '#1e3a8a',
                        color: ig.provenance === 'ai_generated' ? '#c084fc' : '#93c5fd'
                      }}>
                        {ig.provenance}
                      </span>
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      <span style={{
                        padding: '.15rem .45rem',
                        borderRadius: '4px',
                        fontSize: '.75rem',
                        fontWeight: 600,
                        background: ig.status === 'passed' ? '#15803d' : (ig.status === 'failed' ? '#b91c1c' : '#b45309'),
                        color: '#fff'
                      }}>
                        {ig.status?.toUpperCase()}
                      </span>
                    </td>
                    <td style={{ padding: '.6rem .75rem' }}>
                      {ig.credit_awarded ? (
                        <span style={{ color: '#22c55e', fontWeight: 700, fontSize: '.8rem' }}>
                          ✓ Credit Awarded
                        </span>
                      ) : (
                        <span style={{ color: 'var(--text-muted)', fontSize: '.8rem' }}>
                          – Redundant / Zero
                        </span>
                      )}
                    </td>
                    <td style={{ padding: '.6rem .75rem', fontSize: '.82rem' }}>
                      {(ig.newly_verified_transitions || []).length}
                    </td>
                    <td style={{ padding: '.6rem .75rem', fontSize: '.82rem' }}>
                      {(ig.newly_exercised_elements || []).length}
                    </td>
                    <td style={{ padding: '.6rem .75rem', fontSize: '.82rem', color: 'var(--text-secondary)' }}>
                      {ig.credit_summary}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Application Interaction Graph Transitions */}
      <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '1.25rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '.75rem' }}>
          <h3 style={{ margin: 0, fontSize: '1.1rem', fontWeight: 600 }}>
            Observed State Transitions ({edges.length})
          </h3>
          <span style={{ fontSize: '.78rem', color: 'var(--text-muted)' }}>
            Pages: {nodes.length} nodes
          </span>
        </div>
        <div style={{ overflowX: 'auto', maxHeight: '400px' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '.82rem' }}>
            <thead style={{ position: 'sticky', top: 0, background: 'var(--bg-surface)' }}>
              <tr style={{ borderBottom: '1px solid var(--bg-border)', textAlign: 'left', color: 'var(--text-muted)' }}>
                <th style={{ padding: '.5rem .75rem' }}>Source State</th>
                <th style={{ padding: '.5rem .75rem' }}>Target State</th>
                <th style={{ padding: '.5rem .75rem' }}>Action / Trigger</th>
                <th style={{ padding: '.5rem .75rem' }}>Status</th>
                <th style={{ padding: '.5rem .75rem' }}>Evidence</th>
              </tr>
            </thead>
            <tbody>
              {edges.length === 0 ? (
                <tr>
                  <td colSpan={5} style={{ padding: '1rem', textAlign: 'center', color: 'var(--text-muted)' }}>
                    No transitions recorded.
                  </td>
                </tr>
              ) : (
                edges.map((e, i) => (
                  <tr key={e.id || i} style={{ borderBottom: '1px solid var(--bg-border)' }}>
                    <td style={{ padding: '.5rem .75rem', maxWidth: '200px', wordBreak: 'break-all' }}>{e.source}</td>
                    <td style={{ padding: '.5rem .75rem', maxWidth: '200px', wordBreak: 'break-all' }}>{e.target}</td>
                    <td style={{ padding: '.5rem .75rem' }}>
                      <code>{e.trigger_action}</code>: {e.trigger_label || e.trigger_element}
                    </td>
                    <td style={{ padding: '.5rem .75rem' }}>
                      <span style={{
                        padding: '.15rem .45rem',
                        borderRadius: '4px',
                        fontSize: '.75rem',
                        fontWeight: 600,
                        background: e.status === 'verified' ? '#15803d' : (
                          e.status === 'failed' ? '#b91c1c' : (
                            e.status === 'blocked' ? '#b45309' : (
                              e.status === 'attempted' ? '#2563eb' : '#475569'
                            )
                          )
                        ),
                        color: '#fff'
                      }}>
                        {e.status?.toUpperCase()}
                      </span>
                    </td>
                    <td style={{ padding: '.5rem .75rem', fontSize: '.78rem', color: 'var(--text-muted)' }}>{e.evidence}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
