import { useEffect, useState } from 'react'
import { useParams, useNavigate, useLocation } from 'react-router'
import FindingsTable from './FindingsTable'
import ChatInterface from './ChatInterface'
import AccessibilityScore from './AccessibilityScore'
import FlowGraph from './FlowGraph'
import FunctionalTestsView from './FunctionalTestsView'
import CoverageView from './CoverageView'
import WorkflowOrchestrationView from './WorkflowOrchestrationView'
import RunProgress from './RunProgress'
import { DefectList, RecoveryList, ScenarioList, SiteMap, SiteOverview } from './SiteTestViews'
import { artifactUrl } from '../artifacts'

const TAB_IDS = ['overview', 'site', 'scenarios', 'defects', 'findings', 'tests', 'coverage', 'visual', 'flow', 'accessibility', 'chat', 'orchestration']

export default function RunDetail() {
  const { runId } = useParams()
  const navigate = useNavigate()
  const location = useLocation()
  const [run, setRun] = useState(null)
  const [loading, setLoading] = useState(true)
  const [progress, setProgress] = useState(null)
  const [chosenTab, setActiveTab] = useState(() => {
    const tab = new URLSearchParams(location.search).get('tab')
    return TAB_IDS.includes(tab) ? tab : ''
  })

  const loadResult = () => fetch(`/api/runs/${runId}`)
    .then(r => { if (!r.ok) throw new Error('not found'); return r.json() })
    .then(data => { setRun(data); setProgress(null) })
    .catch(() => {})
    .finally(() => setLoading(false))

  useEffect(() => {
    setRun(null)
    setProgress(null)
    setLoading(true)
    fetch(`/api/runs/${runId}/progress`)
      .then(r => (r.ok ? r.json() : null))
      .catch(() => null)
      .then(current => {
        if (current && !current.finished) {
          setProgress(current)
          setLoading(false)
        } else {
          loadResult()
        }
      })
  }, [runId])

  useEffect(() => {
    const tab = new URLSearchParams(location.search).get('tab')
    if (TAB_IDS.includes(tab)) {
      setActiveTab(tab)
    }
  }, [location.search])

  if (progress) return (
    <div>
      <button type="button" className="btn btn-ghost" style={{ marginBottom: '.75rem' }} onClick={() => navigate('/')}>← All Runs</button>
      <RunProgress runId={runId} initial={progress} onFinished={final => {
        setLoading(true)
        setProgress(null)
        loadResult()
        if (final.status === 'cancelled') setActiveTab('')
      }} />
    </div>
  )
  if (loading) return <div className="loading">Loading run {runId}…</div>
  if (!run) return (
    <div className="empty-state">
      <div className="icon">❌</div>
      <p>Run <code>{runId}</code> not found.</p>
      <button className="btn btn-ghost mt-2" onClick={() => navigate('/')}>← Back</button>
    </div>
  )

  const req = run.request || {}
  const pages = run.pages || []
  const findings = run.findings || []
  const metrics = run.metrics || {}
  const avgLoadVal = metrics.average_load_ms
  const avgLoadStr = (avgLoadVal !== null && avgLoadVal !== undefined && typeof avgLoadVal === 'number') ? `${avgLoadVal.toFixed(0)} ms` : 'N/A'
  const lcpPages = pages.filter(p => p.metrics?.lcp_ms !== null && p.metrics?.lcp_ms !== undefined && typeof p.metrics?.lcp_ms === 'number')
  const avgLcpStr = lcpPages.length ? `${(lcpPages.reduce((s, p) => s + p.metrics.lcp_ms, 0) / lcpPages.length).toFixed(0)} ms` : 'N/A'
  const ttiPages = pages.filter(p => p.metrics?.tti_ms !== null && p.metrics?.tti_ms !== undefined && typeof p.metrics?.tti_ms === 'number')
  const avgTtiStr = ttiPages.length ? `${(ttiPages.reduce((s, p) => s + p.metrics.tti_ms, 0) / ttiPages.length).toFixed(0)} ms` : 'N/A'
  const risk = run.risk_assessment
  const hasRisk = risk && (typeof risk.score === 'number' || Boolean(risk.level))
  const riskScoreStr = hasRisk ? (typeof risk.score === 'number' ? `${risk.score}` : (risk.level || 'N/A')) : 'N/A'

  const critHigh = findings.filter(f => ['Critical', 'High'].includes(f.severity)).length
  const medium = findings.filter(f => f.severity === 'Medium').length
  const testCases = run.test_cases || []
  const passedTests = testCases.filter(t => t.status === 'passed').length
  const failedTests = testCases.filter(t => t.status === 'failed').length

  // Autonomous runs of this version carry a detailed site test; older runs show the original tabs.
  const siteTest = run.adaptive_telemetry?.site_test
  const activeTab = chosenTab || (siteTest ? 'overview' : 'findings')

  const TABS = siteTest ? [
    { id: 'overview', label: 'Overview' },
    { id: 'site', label: `Pages & Capabilities (${siteTest.site.pages.length})` },
    { id: 'scenarios', label: `Scenarios (${siteTest.scenarios.length})` },
    { id: 'defects', label: `Defects (${siteTest.defects.length})` },
    { id: 'orchestration', label: `Recovery (${siteTest.recovery.attempts.length})` },
    { id: 'visual', label: `Screenshots (${pages.filter(p => p.screenshot).length})` },
    { id: 'flow', label: 'Flow Graph' },
    { id: 'accessibility', label: 'Accessibility' },
    { id: 'chat', label: 'Chat' },
  ] : [
    { id: 'findings', label: `🔍 Findings (${findings.length})` },
    { id: 'tests', label: `🧪 Test Cases (${testCases.length})` },
    { id: 'coverage', label: '📊 Coverage Intelligence' },
    { id: 'visual', label: `🖼 Visual (${pages.filter(p => p.screenshot || p.dark_screenshot).length})` },
    { id: 'flow', label: '🗺 Flow Graph' },
    { id: 'accessibility', label: '♿ Accessibility' },
    { id: 'orchestration', label: '🔄 Adaptive Recovery' },
    { id: 'chat', label: '💬 AI Chat' },
  ]

  return (
    <div>
      {/* Header */}
      <div className="page-header">
        <button className="btn btn-ghost" style={{ marginBottom: '.75rem' }} onClick={() => navigate('/')}>
          ← All Runs
        </button>
        <div className="flex justify-between items-center">
          <div>
            <h1>{req.application_name || 'QA Run'}</h1>
            <p>
              Run <code>{run.run_id}</code> ·{' '}
              <span className={`badge badge-${run.status}`}>{run.status}</span>{' '}
              · {req.environment || 'QA'}
            </p>
          </div>
          <a
            href={`/api/runs/${runId}/report`}
            target="_blank"
            rel="noreferrer"
            className="btn btn-primary"
          >
            📄 Open HTML Report
          </a>
        </div>
      </div>

      {/* Stat cards */}
      <div className="stat-grid" style={{ marginBottom: '1rem' }}>
        <div className="stat-card"><div className="value">{pages.length}</div><div className="label">Pages Explored</div></div>
        <div className="stat-card">
          <div className="value" style={{ color: failedTests > 0 ? 'var(--danger)' : 'var(--success)' }}>
            {passedTests} / {testCases.length}
          </div>
          <div className="label">Tests Passed</div>
        </div>
        <div className="stat-card"><div className="value" style={{ color: critHigh > 0 ? 'var(--danger)' : 'var(--success)' }}>{critHigh}</div><div className="label">Critical / High</div></div>
        <div className="stat-card"><div className="value" style={{ color: medium > 0 ? 'var(--warning)' : 'var(--success)' }}>{medium}</div><div className="label">Medium</div></div>
        <div className="stat-card"><div className="value">{avgLoadStr}</div><div className="label">Avg Load</div></div>
        <div className="stat-card"><div className="value">{avgLcpStr}</div><div className="label">Avg LCP</div></div>
        <div className="stat-card"><div className="value">{avgTtiStr}</div><div className="label">Avg TTI</div></div>
        <div className="stat-card">
          <div className="value">{run.accessibility_score !== null && run.accessibility_score !== undefined && typeof run.accessibility_score === 'number' ? run.accessibility_score.toFixed(0) : 'N/A'}</div>
          <div className="label">A11y Score / 100</div>
        </div>
        <div className="stat-card"><div className="value">{riskScoreStr}</div><div className="label">Risk Score</div></div>
        <div className="stat-card"><div className="value">{(metrics.run_duration_s || 0).toFixed(1)}s</div><div className="label">Run Duration</div></div>
      </div>

      {(run.notes || []).length > 0 && (
        <ul className="notice" style={{ listStyle: 'none', marginBottom: '1rem' }}>
          {run.notes.map((note, i) => <li key={i}>{note}</li>)}
        </ul>
      )}

      {/* Tabs */}
      <div className="tabs">
        {TABS.map(t => (
          <button key={t.id} className={`tab${activeTab === t.id ? ' active' : ''}`} onClick={() => setActiveTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      {/* Tab content */}
      {siteTest && activeTab === 'overview' && <SiteOverview data={siteTest} coverage={run.coverage} />}
      {siteTest && activeTab === 'site' && <SiteMap data={siteTest} runId={runId} />}
      {siteTest && activeTab === 'scenarios' && <ScenarioList data={siteTest} runId={runId} />}
      {siteTest && activeTab === 'defects' && <DefectList data={siteTest} runId={runId} />}
      {siteTest && activeTab === 'orchestration' && <RecoveryList data={siteTest} />}

      {activeTab === 'findings' && <FindingsTable findings={findings} />}

      {activeTab === 'tests' && (
        <FunctionalTestsView testCases={testCases} runId={runId} />
      )}

      {activeTab === 'visual' && (
        <div>
          <p className="text-muted" style={{ marginBottom: '1rem' }}>
            Screenshots captured during the run. Dark-mode screenshots shown alongside light-mode where available.
          </p>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: '1rem' }}>
            {pages.map((page, i) => (
              <div key={i} style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', overflow: 'hidden' }}>
                <div style={{ padding: '.75rem 1rem', borderBottom: '1px solid var(--bg-border)' }}>
                  <div style={{ fontWeight: 600, fontSize: '.9rem', color: 'var(--text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {page.title || page.url}
                  </div>
                  <div className="text-muted">{page.browser} · HTTP {page.status}</div>
                </div>
                {page.screenshot ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '.75rem', padding: '.5rem' }}>
                    <div style={{ display: 'flex', gap: '.25rem' }}>
                    <div style={{ flex: 1, textAlign: 'center' }}>
                      <div className="text-muted" style={{ fontSize: '.7rem', marginBottom: '.25rem' }}>☀ Light</div>
                      <img src={artifactUrl(page.screenshot, runId)} alt="light mode" style={{ width: '100%', borderRadius: '.35rem', cursor: 'zoom-in' }} onClick={() => window.open(artifactUrl(page.screenshot, runId), '_blank')} />
                    </div>
                    {page.dark_screenshot && (
                      <div style={{ flex: 1, textAlign: 'center' }}>
                        <div className="text-muted" style={{ fontSize: '.7rem', marginBottom: '.25rem' }}>🌙 Dark</div>
                        <img src={artifactUrl(page.dark_screenshot, runId)} alt="dark mode" style={{ width: '100%', borderRadius: '.35rem', cursor: 'zoom-in' }} onClick={() => window.open(artifactUrl(page.dark_screenshot, runId), '_blank')} />
                      </div>
                    )}
                    </div>
                    {Array.isArray(page.images) && page.images.length > 0 && (
                      <div>
                        <div style={{ fontSize: '.75rem', fontWeight: 700, color: 'var(--text-secondary)', marginBottom: '.35rem' }}>Detected images</div>
                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(72px, 1fr))', gap: '.5rem' }}>
                          {page.images.slice(0, 6).map((image, imageIndex) => (
                            <div key={imageIndex} style={{ textAlign: 'center' }}>
                              <img
                                src={image.src}
                                alt={image.alt || `image ${imageIndex + 1}`}
                                title={image.alt || image.src}
                                style={{ width: '100%', aspectRatio: '1 / 1', objectFit: 'cover', borderRadius: '.35rem', border: '1px solid var(--bg-border)' }}
                                onError={(event) => { event.currentTarget.style.display = 'none' }}
                              />
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="text-muted" style={{ padding: '1.5rem', textAlign: 'center' }}>No screenshot</div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {activeTab === 'flow' && (
        <div>
          <p className="text-muted" style={{ marginBottom: '1rem' }}>
            Application page navigation graph discovered during the crawl.
          </p>
          <div style={{ background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '1.5rem', overflowX: 'auto' }}>
            <FlowGraph edges={run.flow_graph || []} />
          </div>
          <div style={{ marginTop: '1rem', background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '.75rem 1rem' }}>
            <div className="text-muted" style={{ fontSize: '.8rem', fontWeight: 600, marginBottom: '.5rem' }}>RAW EDGES ({(run.flow_graph || []).length})</div>
            {(run.flow_graph || []).map((edge, i) => (
              <div key={i} className="text-muted" style={{ fontSize: '.8rem', padding: '.15rem 0' }}>
                {edge[0]} → {edge[1]}
              </div>
            ))}
          </div>
        </div>
      )}

      {activeTab === 'accessibility' && (
        <AccessibilityScore score={run.accessibility_score} findings={findings} pages={pages} />
      )}

      {activeTab === 'coverage' && (
        <CoverageView coverage={run.coverage} runId={runId} />
      )}

      {!siteTest && activeTab === 'orchestration' && (
        <WorkflowOrchestrationView runId={runId} executionId={run.execution_id} workflowMode={run.workflow_mode} />
      )}

      {activeTab === 'chat' && <ChatInterface runId={runId} />}
    </div>
  )
}
