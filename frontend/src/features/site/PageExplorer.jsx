import { useMemo, useState } from 'react'
import { humanize, formatMs, pathOf, plural } from '../../lib/format'
import { Badge, EmptyState, Icon, KeyValue, PageLink, SearchInput, Table, Tag, Tooltip } from '../../ui'
import Screenshot from '../evidence/Screenshot'
import { RISK, countGroups, groupOf, groupText } from './elements'
import { pathTo, typeLabel } from './Structure'

export function RiskBadge({ risk }) {
  const state = RISK[risk] || { label: humanize(risk), tone: 'neutral' }
  return <Badge tone={state.tone} icon={state.icon} hint={state.hint}>{state.label}</Badge>
}

function PageDetail({ page, pages, capabilities, runId }) {
  const groups = countGroups(page.elements.map(element => ({ ...element, group: groupOf(element) })))
  const found = Object.entries(capabilities).filter(([, entry]) => entry.pages?.includes(page.url)).map(([name]) => name)
  const way = pathTo(page, pages)
  return (
    <div className="stack">
      <div className="row-between">
        <div>
          <h3>{page.title || pathOf(page.url)}</h3>
          <PageLink url={page.url} className="small wrap-anywhere">{page.url} <Icon name="external" size={12} /></PageLink>
        </div>
        <Tag icon="page">{typeLabel(page.type)}</Tag>
      </div>
      <Screenshot path={page.screenshot} runId={runId} alt={`Screenshot of ${page.title || pathOf(page.url)}`} className="shot-page" />
      <KeyValue
        items={[
          ['Recognised by', page.type_evidence?.length ? `${humanize(page.type_evidence.join('; '))} (${Math.round(page.type_confidence * 100)}% confidence)` : null],
          ['Way to this page', way.length > 1 ? way.map(entry => entry.title || pathOf(entry.url)).join(' → ') : 'Start page'],
          ['Answer', page.status ? `HTTP ${page.status}${page.load_ms ? `, loaded in ${formatMs(page.load_ms)}` : ''}` : null],
          ['Access', page.requires_auth ? 'Only after signing in' : null],
          ['Capabilities', found.length ? <span className="tags">{found.map(name => <Tag key={name}>{humanize(name)}</Tag>)}</span> : null],
          ['Controls', groupText(groups) || 'None found'],
          ['Reveals', page.behaviours?.length ? page.behaviours.map(entry => `"${entry.trigger}" ${humanize(entry.effect).toLowerCase()}`).join('; ') : null],
          ['Problems seen', [...(page.accessibility_issues || []), ...(page.rendering_issues || [])].length ? <ul className="list">{[...(page.accessibility_issues || []), ...(page.rendering_issues || [])].map((issue, i) => <li key={i}>{typeof issue === 'string' ? issue : issue.message || issue.detail || issue.title || humanize(issue.kind || issue.rule || issue.type)}</li>)}</ul> : null],
        ]}
      />
      {page.forms.length > 0 && (
        <div>
          <h4>Forms</h4>
          {page.forms.map((form, i) => (
            <div key={i} className="form-model">
              <p><Icon name="form" size={15} /> <strong>{form.name || `${humanize(form.purpose)} form`}</strong> <span className="muted">{humanize(form.purpose)}{form.submit && `, sent with "${form.submit}"`}</span></p>
              <p className="tags">{form.fields.map(field => <Tag key={field}>{field}{form.required.includes(field) && <span className="muted"> required</span>}</Tag>)}</p>
            </div>
          ))}
        </div>
      )}
      <div>
        <h4>Interactive elements</h4>
        {page.elements.length ? (
          <Table
            caption={`Interactive elements on ${page.title || page.url}`}
            className="table-inset"
            rows={page.elements}
            rowKey={row => row.id}
            columns={[
              { key: 'name', label: 'Element', render: row => <><strong>{row.name || 'Without a name'}</strong>{row.required && <span className="muted"> required</span>}{row.revealed_by && <span className="cell-note">Shown by "{row.revealed_by}"</span>}</> },
              { key: 'role', label: 'Kind', render: row => humanize(row.role) || '–' },
              { key: 'purpose', label: 'Purpose', render: row => humanize(row.purpose) },
              { key: 'risk', label: 'Risk', render: row => <RiskBadge risk={row.risk} /> },
            ]}
          />
        ) : <p className="muted">No interactive elements were found.</p>}
        {page.elements_omitted > 0 && <p className="muted small">{plural(page.elements_omitted, 'more element')} on this page {page.elements_omitted === 1 ? 'is' : 'are'} not listed.</p>}
      </div>
    </div>
  )
}

/** The visited pages on the left, everything about the selected one on the right. */
export default function PageExplorer({ site, runId }) {
  const [text, setText] = useState('')
  const [selected, setSelected] = useState(0)
  const { pages, capabilities } = site
  const needle = text.trim().toLowerCase()
  const shown = useMemo(() => pages.map((page, index) => ({ page, index })).filter(({ page }) => !needle || `${page.title} ${page.url} ${page.type}`.toLowerCase().includes(needle)), [pages, needle])
  if (!pages.length) return <EmptyState icon="page" title="No pages">The website could not be explored in this run.</EmptyState>
  return (
    <div className="explorer">
      <div className="explorer-list">
        <SearchInput label="Search pages" value={text} onChange={setText} />
        <ul aria-label="Pages">
          {shown.map(({ page, index }) => (
            <li key={`${page.url}-${index}`}>
              <button type="button" aria-pressed={index === selected} onClick={() => setSelected(index)}>
                <span className="truncate"><strong>{page.title || pathOf(page.url)}</strong></span>
                <span className="muted small truncate">{pathOf(page.url)}</span>
                <span className="explorer-side">
                  <span className="muted xsmall">{typeLabel(page.type)}</span>
                  {page.requires_auth && <Tooltip label="Only after signing in"><Icon name="lock" size={13} /></Tooltip>}
                </span>
              </button>
            </li>
          ))}
        </ul>
        {!shown.length && <p className="muted small explorer-none">No page matches.</p>}
      </div>
      <div className="explorer-detail" key={selected}><PageDetail page={pages[selected]} pages={pages} capabilities={capabilities} runId={runId} /></div>
    </div>
  )
}
