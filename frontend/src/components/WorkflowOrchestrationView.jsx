import React, { useEffect, useState } from 'react'

export default function WorkflowOrchestrationView({ runId, executionId, workflowMode }) {
  const [orchestrations, setOrchestrations] = useState([])
  const [revisions, setRevisions] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const targetId = executionId || runId

  useEffect(() => {
    if (!targetId) {
      setLoading(false)
      return
    }

    Promise.all([
      fetch(`/api/workflows/executions/${targetId}/orchestration`)
        .then(r => r.ok ? r.json() : [])
        .catch(() => []),
      fetch(`/api/workflows/executions/${targetId}/revisions`)
        .then(r => r.ok ? r.json() : [])
        .catch(() => []),
    ])
      .then(([orchData, revData]) => {
        setOrchestrations(orchData || [])
        setRevisions(revData || [])
        setLoading(false)
      })
      .catch(err => {
        setError(err.message)
        setLoading(false)
      })
  }, [targetId])

  if (loading) {
    return <div className="text-muted" style={{ padding: '2rem', textAlign: 'center' }}>Loading adaptive orchestration telemetry…</div>
  }

  const latestOrch = orchestrations.length > 0 ? orchestrations[orchestrations.length - 1] : null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      {/* Header Overview Card */}
      <div style={{
        background: 'var(--bg-surface)',
        border: '1px solid var(--bg-border)',
        borderRadius: 'var(--radius-md)',
        padding: '1.5rem',
      }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
          <div>
            <h3 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 600 }}>Multi-Strategy Adaptive Orchestration</h3>
            <p className="text-muted" style={{ margin: '0.25rem 0 0 0', fontSize: '0.85rem' }}>
              Deterministic strategy evaluation, ranking, and sequential sub-DAG recovery.
            </p>
          </div>
          <span className={`badge badge-${latestOrch ? latestOrch.status : 'inconclusive'}`} style={{ fontSize: '0.85rem', padding: '0.35rem 0.75rem' }}>
            {latestOrch ? latestOrch.status.toUpperCase() : 'NO ORCHESTRATION'}
          </span>
        </div>

        {!latestOrch && (
          <div style={{
            marginTop: '1rem',
            padding: '1rem 1.25rem',
            background: 'rgba(59, 130, 246, 0.08)',
            border: '1px solid rgba(59, 130, 246, 0.25)',
            borderRadius: 'var(--radius-sm)',
            fontSize: '0.9rem',
            lineHeight: 1.5,
          }}>
            <strong>ℹ Exploratory Mode Run:</strong> Autonomous multi-strategy workflow orchestration was not enabled for this run.
            <div className="text-muted" style={{ marginTop: '0.35rem', fontSize: '0.85rem' }}>
              To enable automatic capability discovery, DAG workflow synthesis, and multi-strategy adaptive recovery, select <strong>"Autonomous Workflow Testing"</strong> when creating a new QA run.
            </div>
          </div>
        )}

        {latestOrch && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '1rem', marginTop: '1rem' }}>
            <div style={{ padding: '0.75rem', background: 'var(--bg-card, rgba(255,255,255,0.03))', borderRadius: 'var(--radius-sm)' }}>
              <div className="text-muted" style={{ fontSize: '0.75rem', textTransform: 'uppercase' }}>Orchestration ID</div>
              <div style={{ fontWeight: 600, fontSize: '0.9rem', marginTop: '0.25rem' }}><code>{latestOrch.orchestration_id}</code></div>
            </div>
            <div style={{ padding: '0.75rem', background: 'var(--bg-card, rgba(255,255,255,0.03))', borderRadius: 'var(--radius-sm)' }}>
              <div className="text-muted" style={{ fontSize: '0.75rem', textTransform: 'uppercase' }}>Current Strategy</div>
              <div style={{ fontWeight: 600, fontSize: '0.9rem', marginTop: '0.25rem' }}>{latestOrch.current_strategy || 'None'}</div>
            </div>
            <div style={{ padding: '0.75rem', background: 'var(--bg-card, rgba(255,255,255,0.03))', borderRadius: 'var(--radius-sm)' }}>
              <div className="text-muted" style={{ fontSize: '0.75rem', textTransform: 'uppercase' }}>Selected Revisions</div>
              <div style={{ fontWeight: 600, fontSize: '0.9rem', marginTop: '0.25rem' }}>{latestOrch.selected_revisions.length}</div>
            </div>
            <div style={{ padding: '0.75rem', background: 'var(--bg-card, rgba(255,255,255,0.03))', borderRadius: 'var(--radius-sm)' }}>
              <div className="text-muted" style={{ fontSize: '0.75rem', textTransform: 'uppercase' }}>Global Actions Attempted</div>
              <div style={{ fontWeight: 600, fontSize: '0.9rem', marginTop: '0.25rem' }}>
                {latestOrch.remaining_budget ? latestOrch.remaining_budget.actions_attempted || 0 : 0}
              </div>
            </div>
          </div>
        )}

        {latestOrch && latestOrch.quarantine_reason && (
          <div style={{
            marginTop: '1rem',
            padding: '0.75rem 1rem',
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            borderRadius: 'var(--radius-sm)',
            color: '#ef4444',
            fontSize: '0.85rem'
          }}>
            <strong>Quarantine Reason:</strong> {latestOrch.quarantine_reason}
          </div>
        )}
      </div>

      {/* Candidate Strategy Ranking Table */}
      <div style={{
        background: 'var(--bg-surface)',
        border: '1px solid var(--bg-border)',
        borderRadius: 'var(--radius-md)',
        padding: '1.5rem',
      }}>
        <h4 style={{ margin: '0 0 1rem 0', fontSize: '1rem', fontWeight: 600 }}>Candidate Strategy Rankings</h4>
        {latestOrch && latestOrch.candidate_rankings && latestOrch.candidate_rankings.length > 0 ? (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.85rem' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--bg-border)', textAlign: 'left', color: 'var(--text-secondary)' }}>
                  <th style={{ padding: '0.5rem' }}>Rank</th>
                  <th style={{ padding: '0.5rem' }}>Strategy ID</th>
                  <th style={{ padding: '0.5rem' }}>Score</th>
                  <th style={{ padding: '0.5rem' }}>Expected Benefit</th>
                  <th style={{ padding: '0.5rem' }}>Risk Level</th>
                  <th style={{ padding: '0.5rem' }}>Est. Action Cost</th>
                  <th style={{ padding: '0.5rem' }}>Confidence</th>
                  <th style={{ padding: '0.5rem' }}>Status / Reason</th>
                </tr>
              </thead>
              <tbody>
                {latestOrch.candidate_rankings.map((cand, idx) => (
                  <tr key={idx} style={{ borderBottom: '1px solid var(--bg-border)' }}>
                    <td style={{ padding: '0.5rem', fontWeight: 600 }}>{cand.is_eligible ? `#${cand.rank}` : '—'}</td>
                    <td style={{ padding: '0.5rem' }}><code>{cand.strategy_id}</code></td>
                    <td style={{ padding: '0.5rem' }}>{cand.score >= 0 ? cand.score.toFixed(4) : 'N/A'}</td>
                    <td style={{ padding: '0.5rem' }}>{(cand.expected_benefit * 100).toFixed(0)}%</td>
                    <td style={{ padding: '0.5rem' }}>
                      <span className={`badge badge-${cand.risk_level === 'low' ? 'passed' : cand.risk_level === 'medium' ? 'warning' : 'failed'}`}>
                        {cand.risk_level}
                      </span>
                    </td>
                    <td style={{ padding: '0.5rem' }}>{cand.estimated_cost} actions</td>
                    <td style={{ padding: '0.5rem' }}>{(cand.confidence * 100).toFixed(0)}%</td>
                    <td style={{ padding: '0.5rem', color: cand.is_eligible ? 'var(--text-primary)' : 'var(--text-muted)' }}>
                      {cand.is_eligible ? (cand.rationale || 'Eligible') : `Ineligible: ${cand.ineligibility_reason}`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="text-muted" style={{ padding: '1rem', textAlign: 'center' }}>No candidate evaluations recorded.</div>
        )}
      </div>

      {/* Sequential Execution & Revisions History */}
      <div style={{
        background: 'var(--bg-surface)',
        border: '1px solid var(--bg-border)',
        borderRadius: 'var(--radius-md)',
        padding: '1.5rem',
      }}>
        <h4 style={{ margin: '0 0 1rem 0', fontSize: '1rem', fontWeight: 600 }}>Applied Workflow Revisions ({revisions.length})</h4>
        {revisions.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            {revisions.map((rev, idx) => (
              <div key={idx} style={{
                border: '1px solid var(--bg-border)',
                borderRadius: 'var(--radius-sm)',
                padding: '0.75rem 1rem',
                background: 'var(--bg-card, rgba(255,255,255,0.02))',
              }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div style={{ fontWeight: 600 }}>Revision <code>{rev.revision_id}</code></div>
                  <span className={`badge badge-${rev.validation_status === 'valid' ? 'passed' : 'failed'}`}>
                    {rev.validation_status}
                  </span>
                </div>
                <div className="text-muted" style={{ fontSize: '0.8rem', marginTop: '0.25rem' }}>
                  Strategy: <code>{rev.strategy_applied}</code> · Modified Steps: {rev.modified_step_ids?.join(', ') || 'None'}
                </div>
                <div style={{ fontSize: '0.85rem', marginTop: '0.5rem' }}>
                  {rev.rationale}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="text-muted" style={{ padding: '1rem', textAlign: 'center' }}>No revisions generated.</div>
        )}
      </div>
    </div>
  )
}

