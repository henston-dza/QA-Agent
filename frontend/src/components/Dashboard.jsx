import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'

const DEFAULT_FORM = {
  url: '',
  application_name: '',
  description: '',
  username: '',
  password: '',
  environment: 'QA',
  user_roles: '',
  expected_workflows: '',
  business_rules: '',
  test_priorities: '',
  api_documentation_url: '',
  api_base_url: '',
  max_pages: 15,
  max_depth: 2,
  browser_names: ['chromium'],
  mobile_emulation: false,
  security_authorized: true,
  allow_active_security_probes: false,
  parallel_browsers: false,
  test_logout: false,
  test_session_timeout: false,
  csrf_check: false,
  rate_limit_check: false,
  file_upload_check: false,
  test_keyboard_navigation: false,
  allow_mutations: false,
  allow_production: false,
  headless: true,
  test_boundary_values: false,
  test_negative_inputs: false,
  test_button_functionality: false,
  workflow_mode: 'autonomous',
  excluded_paths: '',
  timeout_seconds: 300,
}

const SAMPLE_FORM = {
  ...DEFAULT_FORM,
  url: 'https://demo.company.com',
  application_name: 'Online Banking Portal',
  description: 'Customers can transfer funds, view transactions, pay bills, manage beneficiaries and apply for loans.',
  username: 'admin@test.com',
  password: '********',
  environment: 'QA',
  user_roles: 'Admin\nCustomer',
  expected_workflows: 'Log in\nView transactions\nTransfer funds\nPay bills\nLogout',
  business_rules: 'Transfer should fail if balance is insufficient\nProtected pages require authentication',
  test_priorities: 'authentication\ncheckout\nsecurity\naccessibility',
  api_documentation_url: '',
  api_base_url: '',
  max_pages: 12,
  max_depth: 2,
  browser_names: ['chromium', 'firefox'],
  mobile_emulation: true,
  security_authorized: true,
  allow_active_security_probes: false,
  parallel_browsers: true,
  test_logout: true,
  test_session_timeout: true,
  csrf_check: true,
  rate_limit_check: true,
  file_upload_check: false,
  test_keyboard_navigation: true,
  allow_mutations: true,
  allow_production: false,
  headless: true,
  test_boundary_values: false,
  test_negative_inputs: false,
  test_button_functionality: false,
  workflow_mode: 'autonomous',
}

const BROWSER_CHOICES = ['chromium', 'firefox', 'webkit']
const ENVIRONMENTS = ['QA', 'UAT', 'Production']

function splitLines(value) {
  return value
    .split(/\n|,/)
    .map(item => item.trim())
    .filter(Boolean)
}

function toNumber(value, fallback) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

// Only options that have an effect in the chosen mode are offered.
const TOGGLES = [
  ['allow_mutations', 'Allow changes to test data', true],
  ['allow_production', 'Allow production', true],
  ['headless', 'Headless mode', true],
  ['mobile_emulation', 'Mobile emulation'],
  ['security_authorized', 'Security authorized'],
  ['allow_active_security_probes', 'Active security probes'],
  ['parallel_browsers', 'Parallel browsers'],
  ['test_logout', 'Logout validation'],
  ['test_session_timeout', 'Session timeout'],
  ['rate_limit_check', 'Rate limiting'],
  ['file_upload_check', 'File upload checks'],
  ['test_keyboard_navigation', 'Keyboard navigation'],
  ['test_boundary_values', 'Boundary value testing'],
  ['test_negative_inputs', 'Negative testing'],
  ['test_button_functionality', 'Button validation'],
]

function hostOf(url) {
  try {
    return new URL(url.trim()).host || 'Web Application'
  } catch {
    return 'Web Application'
  }
}

function buildPayload(form) {
  const { username, password, ...rest } = form
  return {
    ...rest,
    url: form.url.trim(),
    application_name: form.application_name.trim() || hostOf(form.url),
    description: form.description.trim(),
    credentials: { username: username.trim(), password },
    user_roles: splitLines(form.user_roles),
    expected_workflows: splitLines(form.expected_workflows),
    business_rules: splitLines(form.business_rules),
    test_priorities: splitLines(form.test_priorities),
    excluded_paths: splitLines(form.excluded_paths),
    api_documentation_url: form.api_documentation_url.trim() || null,
    api_base_url: form.api_base_url.trim() || null,
    max_pages: toNumber(form.max_pages, 15),
    max_depth: toNumber(form.max_depth, 2),
    timeout_seconds: toNumber(form.timeout_seconds, 300),
  }
}

async function errorText(response) {
  const text = await response.text()
  try {
    return JSON.parse(text).detail || text
  } catch {
    return text
  }
}

export default function Dashboard({ showOnlyTable = false }) {
  const [runs, setRuns] = useState([])
  const [activeRuns, setActiveRuns] = useState([])
  const [loading, setLoading] = useState(true)
  const [searchQuery, setSearchQuery] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [downloadingReport, setDownloadingReport] = useState(false)
  const [showExportMenu, setShowExportMenu] = useState(false)
  const [severityCounts, setSeverityCounts] = useState({ Low: 0, Medium: 0, High: 0, Critical: 0 })
  const [message, setMessage] = useState('')
  const [form, setForm] = useState(DEFAULT_FORM)
  const navigate = useNavigate()

  const loadRuns = async () => {
    setLoading(true)
    fetch('/api/active-runs')
      .then(response => (response.ok ? response.json() : []))
      .then(data => setActiveRuns(Array.isArray(data) ? data : []))
      .catch(() => setActiveRuns([]))
    try {
      const response = await fetch('/api/runs')
      const data = await response.json()
      const nextRuns = Array.isArray(data) ? data : []
      setRuns(nextRuns)
      const breakdowns = await Promise.all(nextRuns.map(async run => {
        try {
          const breakdownResponse = await fetch(`/api/runs/${run.run_id}/severity-breakdown`)
          return breakdownResponse.ok ? await breakdownResponse.json() : null
        } catch {
          return null
        }
      }))
      setSeverityCounts(breakdowns.reduce((totals, breakdown) => {
        if (!breakdown) return totals
        Object.keys(totals).forEach(severity => { totals[severity] += Number(breakdown[severity]) || 0 })
        return totals
      }, { Low: 0, Medium: 0, High: 0, Critical: 0 }))
    } catch {
      setRuns([])
      setSeverityCounts({ Low: 0, Medium: 0, High: 0, Critical: 0 })
    } finally {
      setLoading(false)
    }
  }

  const clearHistory = async () => {
    if (!window.confirm("Are you sure you want to clear all run history? This action cannot be undone.")) return;
    try {
      await fetch('/api/runs', { method: 'DELETE' });
      await loadRuns();
    } catch (e) {
      console.error("Failed to clear history", e);
    }
  }

  const deleteRun = async (event, runId) => {
    event.stopPropagation();
    if (!window.confirm("Are you sure you want to delete this run?")) return;
    try {
      await fetch(`/api/runs/${runId}`, { method: 'DELETE' });
      await loadRuns();
    } catch (e) {
      console.error("Failed to delete run", e);
    }
  }

  useEffect(() => {
    loadRuns()
  }, [])

  const totalRuns = runs.length
  const completedRuns = runs.filter(run => run.status === 'completed').length
  const failedRuns = runs.filter(run => ['error', 'failed'].includes(run.status)).length
  const blockedRuns = runs.filter(run => run.status === 'blocked').length
  const pendingRuns = activeRuns.length
  const totalFindings = runs.reduce((acc, run) => acc + (run.findings_count || 0), 0)
  const assessedScores = runs
    .map(run => run.accessibility_score)
    .filter(score => score !== null && score !== undefined && typeof score === 'number')
  const avgScore = assessedScores.length
    ? Math.round(assessedScores.reduce((acc, score) => acc + score, 0) / assessedScores.length)
    : null

  const filteredRuns = useMemo(() => {
    const term = searchQuery.toLowerCase()
    return runs.filter(run => (
      run.run_id?.toLowerCase().includes(term) ||
      run.application_name?.toLowerCase().includes(term) ||
      run.status?.toLowerCase().includes(term)
    ))
  }, [runs, searchQuery])

  const recentRuns = runs.slice(0, 3)
  const completedPercent = totalRuns ? Math.round((completedRuns / totalRuns) * 100) : 0
  const otherPercent = totalRuns ? 100 - completedPercent : 0
  const strokeDashoffset = 226.19 - (226.19 * completedPercent) / 100
  const criticalCount = severityCounts.Critical
  const highCount = severityCounts.High
  const mediumCount = severityCounts.Medium
  const lowCount = severityCounts.Low
  const severityTotal = lowCount + mediumCount + highCount + criticalCount
  // Older backend instances do not include report_available. Treat an absent
  // value as available so the recovery-capable download endpoint can be used.
  const latestRun = runs.find(run => run.report_available !== false) || runs[0] || null
  const latestReportHref = latestRun?.run_id ? `/api/runs/${latestRun.run_id}/report` : null

  const handleSubmit = async (event) => {
    event.preventDefault()
    setMessage('')
    setSubmitting(true)

    try {
      const response = await fetch('/api/runs/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildPayload(form)),
      })

      if (!response.ok) {
        throw new Error(await errorText(response))
      }

      const data = await response.json()
      setForm(prev => ({ ...prev, password: '' }))
      navigate(`/runs/${data.run_id}`)
    } catch (error) {
      setMessage(`Unable to start the run. ${error instanceof Error ? error.message : 'Check the backend server.'}`)
    } finally {
      setSubmitting(false)
    }
  }

  const handleCopyRequest = async () => {
    // The clipboard is readable by other programs, so the password stays out of it.
    const payload = buildPayload({ ...form, password: '' })
    await navigator.clipboard.writeText(JSON.stringify(payload, null, 2))
    setMessage('Request JSON copied to the clipboard, without the password.')
  }

  const reportFormats = [
    { id: 'pdf', label: 'PDF', extension: 'pdf' },
    { id: 'html', label: 'HTML', extension: 'html' },
    { id: 'excel', label: 'Excel', extension: 'xlsx' },
    { id: 'json', label: 'JSON', extension: 'json' },
    { id: 'junit', label: 'JUnit XML', extension: 'xml' },
    { id: 'allure', label: 'Allure-compatible results', extension: 'zip' },
  ]

  const downloadLatestReport = async (format) => {
    if (!latestReportHref || !latestRun?.run_id || downloadingReport) return

    setMessage('')
    setDownloadingReport(true)
    try {
      const response = await fetch(`${latestReportHref}/download?format=${format.id}`)
      if (!response.ok) {
        throw new Error(await response.text())
      }

      const blob = await response.blob()
      const objectUrl = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = objectUrl
      const disposition = response.headers.get('content-disposition') || ''
      const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1]
      link.download = filename || `${latestRun.run_id}-report.${format.extension}`
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
      setShowExportMenu(false)
      setMessage(`${format.label} download started.`)
    } catch (error) {
      setMessage(`Unable to download the latest report. ${error instanceof Error ? error.message : 'Check the backend server.'}`)
    } finally {
      setDownloadingReport(false)
    }
  }

  const openLatestA11yScore = () => {
    if (!latestRun?.run_id) return
    navigate(`/runs/${latestRun.run_id}?tab=accessibility`)
  }

  const setBrowser = (browser) => {
    setForm(current => {
      const nextBrowsers = current.browser_names.includes(browser)
        ? current.browser_names.filter(item => item !== browser)
        : [...current.browser_names, browser]
      return { ...current, browser_names: nextBrowsers.length ? nextBrowsers : ['chromium'] }
    })
  }

  const sampleRun = () => setForm({ ...SAMPLE_FORM })
  const resetForm = () => setForm(DEFAULT_FORM)
  const autonomous = form.workflow_mode === 'autonomous'

  return (
    <div>
      <div className="header-row">
        <div className="header-title">
          <h1>Autonomous QA</h1>
          <p className="text-muted">Launch a run, inspect current results, and review the latest evidence from the browser agent.</p>
        </div>
        <div className="header-actions">
          <div className="search-container">
            <span className="search-icon">🔍</span>
            <input
              type="text"
              placeholder="Search runs..."
              aria-label="Search runs"
              className="search-input"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
            />
          </div>
          <button className="btn btn-ghost" onClick={loadRuns} type="button">Refresh</button>
          <button className="btn-upgrade" onClick={sampleRun} type="button">Load Sample</button>
          <button className="btn-bell" onClick={handleCopyRequest} type="button" aria-label="Copy request JSON">⧉</button>
        </div>
      </div>

      {!showOnlyTable && (
        <section className="request-panel">
          <div className="request-panel__copy">
            <div className="section-kicker">Run intake</div>
            <h2>Build the request the agent needs</h2>
            <p>
              Only the application URL is required. Add an account to test what lies behind the sign-in,
              priorities to steer the test, and paths the agent must not open.
            </p>
            <div className="request-actions">
              <button className="btn btn-primary" type="button" onClick={sampleRun} disabled={submitting}>Load banking sample</button>
              <button className="btn btn-ghost" type="button" onClick={resetForm} disabled={submitting}>Reset form</button>
              <button className="btn btn-ghost" type="button" onClick={handleCopyRequest} disabled={submitting}>Copy JSON</button>
            </div>
            {message && <div className="status-message">{message}</div>}
          </div>

          <form className="request-form" onSubmit={handleSubmit}>
            <div style={{ marginBottom: '1.25rem', padding: '1rem', background: 'var(--bg-card, rgba(255,255,255,0.03))', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)' }}>
              <div style={{ fontWeight: 600, fontSize: '0.9rem', marginBottom: '0.5rem' }}>Testing Workflow Mode</div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
                <label style={{
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '0.25rem',
                  padding: '0.75rem',
                  border: `2px solid ${form.workflow_mode === 'autonomous' ? 'var(--primary, #3b82f6)' : 'var(--bg-border)'}`,
                  borderRadius: 'var(--radius-sm)',
                  cursor: 'pointer',
                  background: form.workflow_mode === 'autonomous' ? 'rgba(59, 130, 246, 0.08)' : 'transparent',
                }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontWeight: 600 }}>
                    <input
                      type="radio"
                      name="workflow_mode"
                      value="autonomous"
                      checked={form.workflow_mode === 'autonomous'}
                      onChange={() => setForm({ ...form, workflow_mode: 'autonomous' })}
                    />
                    <span>⚡ Autonomous Workflow Testing</span>
                  </div>
                  <span className="text-muted" style={{ fontSize: '0.8rem', marginLeft: '1.5rem' }}>
                    Explores the website, derives scenarios from what it finds, runs them, recovers where it is safe and reports defects with evidence.
                  </span>
                </label>
                <label style={{
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '0.25rem',
                  padding: '0.75rem',
                  border: `2px solid ${form.workflow_mode === 'exploratory' ? 'var(--primary, #3b82f6)' : 'var(--bg-border)'}`,
                  borderRadius: 'var(--radius-sm)',
                  cursor: 'pointer',
                  background: form.workflow_mode === 'exploratory' ? 'rgba(59, 130, 246, 0.08)' : 'transparent',
                }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontWeight: 600 }}>
                    <input
                      type="radio"
                      name="workflow_mode"
                      value="exploratory"
                      checked={form.workflow_mode === 'exploratory'}
                      onChange={() => setForm({ ...form, workflow_mode: 'exploratory' })}
                    />
                    <span>🔍 Exploratory Audit (Legacy)</span>
                  </div>
                  <span className="text-muted" style={{ fontSize: '0.8rem', marginLeft: '1.5rem' }}>
                    Broad application crawling, passive security checks, accessibility scoring, and exploratory functional tests.
                  </span>
                </label>
              </div>
            </div>
            <div className="form-grid">
              <label className="form-field">
                <span>Application URL</span>
                <input required value={form.url} onChange={event => setForm({ ...form, url: event.target.value })} placeholder="https://your-qa-target.example" />
              </label>
              <label className="form-field">
                <span>Application name</span>
                <input value={form.application_name} onChange={event => setForm({ ...form, application_name: event.target.value })} placeholder="Online Banking Portal" />
              </label>
              {!autonomous && <label className="form-field form-field--wide">
                <span>Description</span>
                <textarea rows="3" value={form.description} onChange={event => setForm({ ...form, description: event.target.value })} placeholder="Describe the product and its primary workflows." />
              </label>}
              <label className="form-field">
                <span>Username</span>
                <input value={form.username} onChange={event => setForm({ ...form, username: event.target.value })} placeholder="admin@test.com" />
              </label>
              <label className="form-field">
                <span>Password</span>
                <input type="password" value={form.password} onChange={event => setForm({ ...form, password: event.target.value })} placeholder="••••••••" />
              </label>
              <label className="form-field">
                <span>Environment</span>
                <select value={form.environment} onChange={event => setForm({ ...form, environment: event.target.value })}>
                  {ENVIRONMENTS.map(environment => <option key={environment} value={environment}>{environment}</option>)}
                </select>
              </label>
              <label className="form-field form-field--wide">
                <span>Expected workflows</span>
                <textarea rows="3" value={form.expected_workflows} onChange={event => setForm({ ...form, expected_workflows: event.target.value })} placeholder="Log in\nView transactions\nTransfer funds" />
              </label>
              {!autonomous && <label className="form-field form-field--wide">
                <span>Business rules</span>
                <textarea rows="3" value={form.business_rules} onChange={event => setForm({ ...form, business_rules: event.target.value })} placeholder="Transfers should fail when funds are insufficient." />
              </label>}
              <label className="form-field form-field--wide">
                <span>Test priorities</span>
                <textarea rows="2" value={form.test_priorities} onChange={event => setForm({ ...form, test_priorities: event.target.value })} placeholder="authentication\ncheckout\nsecurity" />
              </label>
              {!autonomous && <label className="form-field">
                <span>User roles</span>
                <textarea rows="2" value={form.user_roles} onChange={event => setForm({ ...form, user_roles: event.target.value })} placeholder="Admin\nCustomer" />
              </label>}

              <label className="form-field">
                <span>Max pages</span>
                <input type="number" min="1" value={form.max_pages} onChange={event => setForm({ ...form, max_pages: event.target.value })} />
              </label>
              <label className="form-field">
                <span>Max depth</span>
                <input type="number" min="1" value={form.max_depth} onChange={event => setForm({ ...form, max_depth: event.target.value })} />
              </label>
              {autonomous && <>
                <label className="form-field">
                  <span>Time budget (seconds)</span>
                  <input type="number" min="30" max="3600" value={form.timeout_seconds} onChange={event => setForm({ ...form, timeout_seconds: event.target.value })} />
                </label>
                <label className="form-field form-field--wide">
                  <span>Do not open (one path per line)</span>
                  <textarea rows="2" value={form.excluded_paths} onChange={event => setForm({ ...form, excluded_paths: event.target.value })} placeholder={'/admin\n/reports/*'} />
                </label>
              </>}
            </div>

            {!autonomous && <div className="chip-section">
              <span className="chip-section__label">Browsers</span>
              <div className="chip-group">
                {BROWSER_CHOICES.map(browser => (
                  <button
                    key={browser}
                    type="button"
                    className={`chip-toggle${form.browser_names.includes(browser) ? ' active' : ''}`}
                    onClick={() => setBrowser(browser)}
                  >
                    {browser}
                  </button>
                ))}
              </div>
            </div>}

            <div className="toggle-grid">
              {TOGGLES.filter(([, , both]) => both || !autonomous).map(([key, label]) => (
                <label key={key} className="toggle-option">
                  <input
                    type="checkbox"
                    checked={form[key]}
                    onChange={event => setForm({ ...form, [key]: event.target.checked })}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>

            <div className="request-form__actions">
              <button className="btn btn-primary" type="submit" disabled={submitting}>
                {submitting ? 'Starting run...' : 'Start QA Run'}
              </button>
              <button className="btn btn-ghost" type="button" onClick={loadRuns} disabled={submitting}>Refresh results</button>
              <button className="btn btn-ghost" type="button" onClick={clearHistory} disabled={submitting || runs.length === 0} style={{ color: 'red' }}>Clear history</button>
            </div>
          </form>
        </section>
      )}

      <div className="dashboard-grid">
        <div className="widget-card widget-yellow">
          <div className="widget-header">
            <span>Runs Success</span>
            <span className="more">{completedRuns} complete</span>
          </div>

          <div className="donut-container">
            <svg width="120" height="120" viewBox="0 0 100 100">
              <circle cx="50" cy="50" r="36" fill="transparent" stroke="#131417" strokeWidth="12" opacity="0.1" />
              <circle
                cx="50"
                cy="50"
                r="36"
                fill="transparent"
                stroke="#131417"
                strokeWidth="12"
                strokeDasharray="226.19"
                strokeDashoffset={strokeDashoffset}
                strokeLinecap="round"
                transform="rotate(-90 50 50)"
              />
            </svg>
            <div className="donut-text">{completedPercent}%</div>
          </div>

          <div className="donut-labels">
            <div className="donut-label-row">
              <span>Completed</span>
              <span>{completedPercent}%</span>
            </div>
            <div className="donut-label-row">
              <span>Pending / Failed</span>
              <span>{otherPercent}%</span>
            </div>
          </div>
        </div>

        <div className="widget-card widget-dark widget-dark-pattern report-widget">
          <div className="report-header">
            <a className="report-btn" href={latestReportHref || '#'} target="_blank" rel="noreferrer" onClick={event => !latestReportHref && event.preventDefault()}>
              Open latest report
            </a>
            <span style={{ fontSize: '0.85rem', color: 'var(--text-muted)' }}>/ {new Date().getFullYear()}</span>
          </div>

          <div style={{ margin: '1rem 0' }}>
            <div style={{ fontSize: '0.9rem', color: 'var(--text-secondary)' }}>Latest Run</div>
            <div style={{ fontSize: '1.2rem', fontWeight: 700, marginTop: '0.25rem' }}>
              {latestRun?.application_name || 'No downloadable reports'}
            </div>
            <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
              {latestRun?.run_id ? `ID: ${latestRun.run_id.substring(0, 8)}...` : '—'}
            </div>
          </div>

          <div className="report-export">
            <button
              className="download-box"
              type="button"
              onClick={() => setShowExportMenu(open => !open)}
              disabled={!latestReportHref || downloadingReport}
              aria-expanded={showExportMenu}
              aria-controls="report-export-menu"
            >
              <span style={{ fontSize: '0.9rem', fontWeight: 600 }}>Download report</span>
              <div className="download-btn-icon">{downloadingReport ? '…' : '⌄'}</div>
            </button>
            {showExportMenu && (
              <div className="report-export-menu" id="report-export-menu" role="menu" aria-label="Report download formats">
                {reportFormats.map(format => (
                  <button key={format.id} type="button" role="menuitem" onClick={() => downloadLatestReport(format)}>
                    {format.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="widget-card widget-light">
          <div className="card-header-row">
            <span className="card-title">A11y Score</span>
            <button className="btn-arrow" onClick={() => navigate('/activity')} type="button">↗</button>
          </div>

          <div className="days-grid">
            {recentRuns.map((run, index) => (
              <div key={run.run_id} className={`day-pill ${index === 0 ? 'active' : ''}`}>
                <span style={{ fontSize: '0.75rem', opacity: 0.7 }}>Run</span>
                <span style={{ fontWeight: 700, fontSize: '0.9rem' }}>{totalRuns - index}</span>
              </div>
            ))}
            {recentRuns.length === 0 && (
              <div className="day-pill active">
                <span>None</span>
              </div>
            )}
          </div>

          <div className="value-row">
            <div className="big-value">{avgScore !== null ? `${avgScore}%` : '—'}</div>
            <div style={{ fontSize: '0.8rem', textAlign: 'right', opacity: 0.8 }}>
              <strong>Avg score</strong>
              <br />across all runs
            </div>
          </div>
        </div>

        <div className="widget-card widget-dark">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ fontWeight: 600, fontSize: '1rem', color: 'var(--text-secondary)' }}>Findings</span>
            <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>Details</span>
          </div>

          <div>
            <div className="roi-value">{totalFindings}</div>
            <div className="roi-label">Total bugs & accessibility alerts</div>
          </div>

          <div className="roi-subtext">
            <span>Failed: {failedRuns}</span>
            <span>Blocked: {blockedRuns}</span>
            <span>Pending: {pendingRuns}</span>
          </div>

          <div className="sparkline-container">
            <svg width="100%" height="100%" viewBox="0 0 100 30" preserveAspectRatio="none">
              <path
                d="M0,25 Q15,5 30,20 T60,10 T90,25 L100,5"
                fill="none"
                stroke="var(--accent-yellow)"
                strokeWidth="2.5"
                strokeLinecap="round"
              />
              <circle cx="100" cy="5" r="3" fill="var(--accent-yellow)" />
            </svg>
          </div>
        </div>

        <div className="widget-card widget-image" style={{ background: 'linear-gradient(135deg, #131417 0%, #2c2e38 100%)' }}>
          <div className="image-card-overlay">
            <div style={{ width: '100%', height: '80px', display: 'flex', justifyContent: 'center', alignItems: 'center', marginBottom: '1.5rem' }}>
              <svg width="80" height="80" viewBox="0 0 100 100">
                <defs>
                  <linearGradient id="grad" x1="0%" y1="0%" x2="100%" y2="100%">
                    <stop offset="0%" stopColor="var(--accent-yellow)" />
                    <stop offset="100%" stopColor="#7c5dfa" />
                  </linearGradient>
                </defs>
                <circle cx="50" cy="50" r="30" fill="none" stroke="url(#grad)" strokeWidth="1.5" strokeDasharray="5,5" />
                <polygon points="50,25 75,65 25,65" fill="none" stroke="var(--accent-yellow)" strokeWidth="2" strokeLinejoin="round" />
                <circle cx="50" cy="45" r="6" fill="#7c5dfa" />
              </svg>
            </div>
            <button className="badge-ai" type="button" onClick={openLatestA11yScore} disabled={!latestRun?.run_id}>
              Web Score with AI
            </button>
          </div>
        </div>

        <div className="widget-card widget-dark">
          <div style={{ fontWeight: 600, fontSize: '1rem', color: 'var(--text-secondary)' }}>Severity Breakdown</div>

          <div className="chart-bar-container">
            {[
              { label: 'Low', count: lowCount, height: severityTotal ? (lowCount / severityTotal) * 100 : 0 },
              { label: 'Med', count: mediumCount, height: severityTotal ? (mediumCount / severityTotal) * 100 : 0, active: true },
              { label: 'High', count: highCount, height: severityTotal ? (highCount / severityTotal) * 100 : 0 },
              { label: 'Crit', count: criticalCount, height: severityTotal ? (criticalCount / severityTotal) * 100 : 0 },
            ].map((bar, index) => (
              <div key={index} className="chart-bar-col">
                <div
                  className={`chart-bar ${bar.active ? 'active' : ''}`}
                  style={{ height: `${bar.count ? Math.max(bar.height, 15) : 0}%` }}
                >
                  {bar.count > 0 && <div className="bar-tooltip">{bar.count}</div>}
                </div>
                <span className="bar-label">{bar.label}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {activeRuns.length > 0 && (
        <section className="panel" style={{ marginBottom: '1.5rem' }}>
          <h2>In progress</h2>
          <ul className="pick-list">
            {activeRuns.map(run => (
              <li key={run.run_id}>
                <button type="button" onClick={() => navigate(`/runs/${run.run_id}`)}>
                  <strong>{run.url}</strong><span className="text-muted">{run.message}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="table-section">
        <h2>{showOnlyTable ? 'All Test Runs' : 'Recent Activities'}</h2>

        {loading ? (
          <div style={{ padding: '3rem', textAlign: 'center', color: 'var(--text-muted)' }}>Loading runs...</div>
        ) : filteredRuns.length === 0 ? (
          <div style={{ padding: '3rem', textAlign: 'center', color: 'var(--text-muted)' }}>
            No runs match your search query.
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Application</th>
                  <th>Status</th>
                  <th>Pages</th>
                  <th>Findings</th>
                  <th>A11y Score</th>
                  <th>Created At</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredRuns.map(run => (
                  <tr
                    key={run.run_id}
                    onClick={() => navigate(`/runs/${run.run_id}`)}
                    style={{ cursor: 'pointer' }}
                  >
                    <td style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                      {run.application_name || 'Unnamed Application'}
                      <span className="badge" style={{ fontSize: '0.7rem', marginLeft: '0.5rem', background: run.workflow_mode === 'autonomous' ? 'rgba(59, 130, 246, 0.15)' : 'rgba(255, 255, 255, 0.05)', color: run.workflow_mode === 'autonomous' ? '#60a5fa' : 'var(--text-muted)' }}>
                        {run.workflow_mode === 'autonomous' ? '⚡ Autonomous' : '🔍 Exploratory'}
                      </span>
                    </td>
                    <td>
                      <span className={`badge badge-${run.status || 'running'}`}>
                        {run.status || 'running'}
                      </span>
                    </td>
                    <td>{run.pages_count ?? 0} pages</td>
                    <td style={{ color: (run.findings_count || 0) > 0 ? 'var(--warning)' : 'var(--success)' }}>
                      {run.findings_count ?? 0} findings
                    </td>
                    <td style={{ fontWeight: 700 }}>
                      {run.accessibility_score !== null && run.accessibility_score !== undefined && typeof run.accessibility_score === 'number'
                        ? `${Math.round(run.accessibility_score)}%`
                        : '—'}
                    </td>
                    <td>
                      {run.created_at ? new Date(run.created_at).toLocaleDateString() : '—'}
                    </td>
                    <td>
                      <button
                        onClick={(e) => deleteRun(e, run.run_id)}
                        title="Delete this run"
                        style={{ background: 'transparent', border: 'none', cursor: 'pointer', fontSize: '1.2rem', padding: '0.2rem' }}
                      >
                        🗑️
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
