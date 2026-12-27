import { EmptyState, Tag } from '../../ui'
import { pathOf, plural } from '../../lib/format'
import Screenshot from './Screenshot'

/** Screenshots of the visited pages, light and dark next to each other where both exist. */
export default function Gallery({ pages, runId }) {
  const shown = pages.filter(page => page.screenshot || page.dark_screenshot)
  if (!shown.length) return <EmptyState icon="image" title="No screenshots">This run did not store pictures of the pages it visited.</EmptyState>
  return (
    <ul className="gallery">
      {shown.map((page, i) => (
        <li key={`${page.url}-${i}`}>
          <div className={page.screenshot && page.dark_screenshot ? 'shot-pair' : ''}>
            <Screenshot path={page.screenshot} runId={runId} alt={`${page.title || page.url}, light appearance`} />
            <Screenshot path={page.dark_screenshot} runId={runId} alt={`${page.title || page.url}, dark appearance`} />
          </div>
          <p className="truncate"><strong>{page.title || pathOf(page.url)}</strong></p>
          <p className="muted small truncate">{pathOf(page.url)}</p>
          <p className="row gallery-tags">
            {page.status ? <Tag>HTTP {page.status}</Tag> : null}
            {page.browser && <Tag>{page.browser}</Tag>}
            {page.images?.length > 0 && <Tag icon="image">{plural(page.images.length, 'image')} on the page</Tag>}
          </p>
        </li>
      ))}
    </ul>
  )
}
