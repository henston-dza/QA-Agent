const WCAG_META = {
  AAA: { color: '#22c55e', desc: 'High automated check pass rate (~30–40% of WCAG criteria).' },
  AA:  { color: '#6366f1', desc: 'Good automated check pass rate (~30–40% of WCAG criteria).' },
  A:   { color: '#f59e0b', desc: 'Partial — notable automated accessibility barriers detected.' },
  'Needs Work': { color: '#ef4444', desc: 'Below acceptable threshold — significant accessibility barriers present.' },
  'N/A': { color: '#64748b', desc: 'Not assessed — accessibility testing was blocked or target application was unavailable.' },
}

function wcagLevel(score) {
  if (score === null || score === undefined || typeof score !== 'number') return 'N/A'
  if (score >= 95) return 'AAA'
  if (score >= 80) return 'AA'
  if (score >= 60) return 'A'
  return 'Needs Work'
}

export default function AccessibilityScore({ score = null, findings = [], pages = [] }) {
  const isAssessed = score !== null && score !== undefined && typeof score === 'number'
  const level = wcagLevel(score)
  const meta = WCAG_META[level] || WCAG_META['N/A']
  const a11yFindings = findings.filter(f => f.module === 'accessibility')
  const hasNav = pages.some(p => p.nav_links && p.nav_links.length > 0)
  const allHaveLang = pages.length > 0 && pages.every(p => p.language)
  const missingAlt = findings.some(f => f.title.includes('alternative text'))
  const missingLabel = findings.some(f => f.title.includes('label'))

  const circumference = 2 * Math.PI * 54
  const numericScore = isAssessed ? score : 0
  const dashOffset = circumference * (1 - numericScore / 100)

  return (
    <div>
      {/* Score ring + summary */}
      <div style={{ display: 'flex', gap: '2rem', alignItems: 'flex-start', marginBottom: '2rem', flexWrap: 'wrap' }}>
        {/* SVG ring */}
        <div style={{ textAlign: 'center', minWidth: '140px' }}>
          <svg width="140" height="140" viewBox="0 0 120 120">
            <circle cx="60" cy="60" r="54" fill="none" stroke="var(--bg-border)" strokeWidth="10" />
            <circle
              cx="60" cy="60" r="54"
              fill="none"
              stroke={meta.color}
              strokeWidth="10"
              strokeDasharray={circumference}
              strokeDashoffset={isAssessed ? dashOffset : circumference}
              strokeLinecap="round"
              transform="rotate(-90 60 60)"
              style={{ transition: 'stroke-dashoffset 1s ease' }}
            />
            <text x="60" y={isAssessed ? "55" : "66"} textAnchor="middle" fontSize={isAssessed ? "22" : "19"} fontWeight="700" fill={meta.color}>
              {isAssessed ? score.toFixed(0) : 'N/A'}
            </text>
            {isAssessed && <text x="60" y="72" textAnchor="middle" fontSize="10" fill="var(--text-muted)">/100</text>}
          </svg>
          <div style={{ marginTop: '.5rem', display: 'inline-block', background: meta.color + '22', color: meta.color, borderRadius: '9999px', padding: '.25rem .9rem', fontWeight: 700, fontSize: '.9rem' }}>
            {level === 'N/A' ? 'N/A — Blocked' : `Automated: ${level}`}
          </div>
        </div>

        {/* Explanation */}
        <div style={{ flex: 1, minWidth: '220px' }}>
          <h2 style={{ fontSize: '1.3rem', fontWeight: 700, color: 'var(--text-primary)', marginBottom: '.5rem' }}>
            Accessibility Assessment
          </h2>
          <p style={{ color: 'var(--text-secondary)', marginBottom: '1rem' }}>{meta.desc}</p>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '.5rem' }}>
            {[
              ['Semantic navigation landmark', hasNav, 'nav_links detected', 'No <nav> landmark detected'],
              ['Document language declared', allHaveLang, 'All pages declare lang', 'Some pages missing lang attribute'],
              ['Image alt text', !missingAlt, 'All images have alt text', 'Some images missing alt attribute'],
              ['Form labels', !missingLabel, 'All inputs are labelled', 'Some inputs lack programmatic labels'],
            ].map(([label, ok, good, bad]) => (
              <div key={label} style={{ display: 'flex', alignItems: 'center', gap: '.6rem', fontSize: '.9rem' }}>
                <span style={{ color: ok ? '#22c55e' : '#ef4444', fontSize: '1rem' }}>{ok ? '✓' : '✗'}</span>
                <span style={{ color: 'var(--text-secondary)', flex: 1 }}>{label}</span>
                <span style={{ color: ok ? '#22c55e' : '#ef4444', fontSize: '.8rem' }}>{ok ? good : bad}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Pages assessed list */}
      {pages.length > 0 && (
        <div style={{ marginBottom: '1.5rem', background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', padding: '1rem' }}>
          <h3 style={{ fontSize: '1rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '.5rem' }}>
            Pages Assessed ({pages.length})
          </h3>
          <ul style={{ paddingLeft: '1.2rem', color: 'var(--text-secondary)', fontSize: '.85rem', margin: 0 }}>
            {pages.map((p, idx) => (
              <li key={idx} style={{ marginBottom: '.25rem' }}>
                <strong>{p.title || 'Untitled'}</strong> — <code>{p.url}</code> ({p.status ? `HTTP ${p.status}` : 'no response'})
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* WCAG Conformance Disclaimer */}
      <div style={{ marginBottom: '1.5rem', padding: '.75rem 1rem', background: 'var(--bg-surface)', border: '1px solid var(--bg-border)', borderRadius: 'var(--radius-md)', fontSize: '.8rem', color: 'var(--text-muted)' }}>
        ℹ️ <strong>Automated WCAG Screening:</strong> Automated tests screen for detectable rules (~30–40% of WCAG criteria). Automated testing alone does not certify full WCAG conformance, which requires human evaluation and screen-reader testing.
      </div>

      {/* A11y findings table */}
      {a11yFindings.length > 0 ? (
        <div>
          <h3 style={{ fontSize: '1rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '.75rem' }}>
            Accessibility Findings ({a11yFindings.length})
          </h3>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>ID</th><th>Severity</th><th>Title</th><th>Actual</th></tr>
              </thead>
              <tbody>
                {a11yFindings.map((f, idx) => (
                  <tr key={`${f.id}-${idx}`}>
                    <td><code>{f.id}</code></td>
                    <td><span className={`badge badge-${f.severity}`}>{f.severity}</span></td>
                    <td style={{ color: 'var(--text-primary)' }}>{f.title}</td>
                    <td>{f.actual?.slice(0, 120)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <div className="empty-state">
          <div className="icon">♿</div>
          <p>No accessibility findings — great work!</p>
        </div>
      )}
    </div>
  )
}
