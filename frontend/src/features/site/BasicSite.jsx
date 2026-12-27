import { formatMs, formatNumber, pathOf } from '../../lib/format'
import { EmptyState, Notice, PageLink, Panel, Stat, Table } from '../../ui'
import Structure from './Structure'

const sum = (pages, value) => pages.reduce((total, page) => total + (value(page) || 0), 0)

/** Pages of an exploratory run. It counts controls, but does not work out what a page is for. */
export default function BasicSite({ run }) {
  const { pages = [] } = run
  if (!pages.length) return <EmptyState icon="page" title="No page was reached">{(run.notes || [])[0] || 'The website could not be explored in this run.'}</EmptyState>
  return (
    <div className="stack-loose">
      {run.workflow_mode !== 'autonomous' && <Notice title="Basic discovery">Exploratory runs record pages, links and forms. An autonomous test also recognises what each page is for, what its controls do and what the website can do.</Notice>}
      <section className="board" aria-label="Website at a glance">
        <div className="ledger ledger-wide ledger-four">
          <Stat label="Pages explored" value={formatNumber(pages.length)} />
          <Stat label="Links" value={formatNumber(sum(pages, page => page.links?.length))} />
          <Stat label="Buttons" value={formatNumber(sum(pages, page => page.buttons))} />
          <Stat label="Forms" value={formatNumber(sum(pages, page => page.forms))} />
        </div>
      </section>
      <Panel title="Pages" flush>
        <Table
          caption="Pages explored in this run"
          rows={pages}
          rowKey={(row, i) => `${row.url}-${i}`}
          columns={[
            { key: 'page', label: 'Page', className: 'cell-main', render: row => <><PageLink url={row.url}>{row.title || pathOf(row.url)}</PageLink><span className="cell-note wrap-anywhere">{pathOf(row.url)}</span></> },
            { key: 'status', label: 'Answer', render: row => (row.status ? `HTTP ${row.status}` : 'None') },
            { key: 'links', label: 'Links', align: 'right', render: row => formatNumber(row.links?.length || 0) },
            { key: 'buttons', label: 'Buttons', align: 'right', render: row => formatNumber(row.buttons || 0) },
            { key: 'fields', label: 'Fields', align: 'right', render: row => formatNumber(row.inputs?.length || 0) },
            { key: 'forms', label: 'Forms', align: 'right', render: row => formatNumber(row.forms || 0) },
            { key: 'load', label: 'Load time', align: 'right', render: row => formatMs(row.metrics?.load_ms) },
          ]}
        />
      </Panel>
      <Panel title="Website structure" flush><Structure edges={run.flow_graph || []} pages={pages} /></Panel>
    </div>
  )
}
