import { Link } from 'react-router'
import { humanize, plural } from '../../lib/format'
import { EmptyState, Table } from '../../ui'

/** What the website can do, how it was recognised and whether it was tested. */
export default function Capabilities({ site, runId }) {
  const rows = Object.entries(site.capabilities).map(([name, entry]) => ({ name, ...entry })).sort((a, b) => b.scenario_ids.length - a.scenario_ids.length || a.name.localeCompare(b.name))
  if (!rows.length) return <EmptyState compact icon="target" title="No capability recognised">The explored pages show no function that HINSHO knows how to test.</EmptyState>
  return (
    <Table
      caption="Capabilities of the website"
      rows={rows}
      rowKey={row => row.name}
      columns={[
        { key: 'name', label: 'Capability', render: row => <><strong>{humanize(row.name)}</strong>{row.requires_auth && <span className="cell-note">Only after signing in</span>}</> },
        { key: 'examples', label: 'Seen as', className: 'cell-wide', render: row => humanize(row.examples.slice(0, 4).join(', ')) || '–' },
        { key: 'pages', label: 'Pages', align: 'right', render: row => row.pages?.length ?? '–' },
        { key: 'count', label: 'Places', align: 'right', render: row => row.count },
        { key: 'scenarios', label: 'Tested by', className: 'nowrap', render: row => (row.scenario_ids.length ? <Link className="link" to={`/runs/${runId}?tab=scenarios&item=${row.scenario_ids[0]}`}>{plural(row.scenario_ids.length, 'scenario')}</Link> : <span className="muted">Not tested</span>) },
      ]}
    />
  )
}
