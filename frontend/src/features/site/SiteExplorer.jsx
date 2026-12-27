import { useState } from 'react'
import { formatNumber, humanize, plural } from '../../lib/format'
import { Panel, Segmented, Stat, Tag } from '../../ui'
import Capabilities from './Capabilities'
import ElementExplorer from './ElementExplorer'
import { countGroups, elementsOf, groupText } from './elements'
import PageExplorer from './PageExplorer'
import Structure, { typeLabel } from './Structure'

const VIEWS = [['pages', 'Pages', 'page'], ['elements', 'Elements', 'button'], ['structure', 'Structure', 'globe']]

/** Everything the engine learned about a website, from the whole down to a single control. */
export default function SiteExplorer({ site, runId, initial = 'pages' }) {
  const [view, setView] = useState(initial)
  const groups = countGroups(elementsOf(site))
  const omitted = site.pages.reduce((sum, page) => sum + (page.elements_omitted || 0), 0)
  const controls = Object.values(groups).reduce((sum, count) => sum + count, 0) + omitted
  const types = new Map()
  for (const page of site.pages) types.set(typeLabel(page.type), (types.get(typeLabel(page.type)) || 0) + 1)
  return (
    <div className="stack-loose">
      <section className="board board-site" aria-label="Website at a glance">
        <div className="region ledger ledger-row">
          <Stat label="Pages explored" value={formatNumber(site.pages.length)} note={humanize(site.stop_reason)} />
          <Stat label="Interactive elements" value={formatNumber(controls)} note={groupText(groups, 3)} />
          <Stat label="Capabilities" value={formatNumber(Object.keys(site.capabilities).length)} />
          <Stat label="Links checked" value={formatNumber(site.links_checked)} note={site.links_broken ? `${plural(site.links_broken, 'broken link')}` : 'none broken'} tone={site.links_broken ? 'fail' : ''} />
        </div>
        <div className="region site-kinds">
          <p className="stat-label">Page types</p>
          <p className="tags">{[...types].sort((a, b) => b[1] - a[1]).map(([name, count]) => <Tag key={name}>{name} <strong className="num">{count}</strong></Tag>)}</p>
          {(site.frameworks.length > 0 || site.is_spa) && (
            <>
              <p className="stat-label">Built with</p>
              <p className="tags">{site.frameworks.map(name => <Tag key={name} icon="layers">{name}</Tag>)}{site.is_spa && <Tag icon="layers">Single-page application</Tag>}</p>
            </>
          )}
        </div>
      </section>
      <Panel title="Capabilities" description="What a visitor can do on this website, and whether it was tested." flush><Capabilities site={site} runId={runId} /></Panel>
      <Panel title="Explorer" flush actions={<Segmented label="Explore by" value={view} onChange={setView} options={VIEWS} />}>
        {view === 'pages' && <PageExplorer site={site} runId={runId} />}
        {view === 'elements' && <ElementExplorer site={site} />}
        {view === 'structure' && <Structure edges={site.navigation_graph} pages={site.pages} />}
      </Panel>
    </div>
  )
}
