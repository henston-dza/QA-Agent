import { download } from '../../api/client'
import { humanize } from '../../lib/format'
import { Button, useToast } from '../../ui'
import { artifactUrl } from './artifacts'
import Screenshot from './Screenshot'

/** Evidence as a list of ``{ kind, path, detail }``: texts, files to download and pictures. */
export default function FindingEvidence({ evidence, runId, title }) {
  const toast = useToast()
  const texts = evidence.filter(entry => entry.detail && !entry.path)
  const files = evidence.filter(entry => entry.path && entry.kind !== 'screenshot')
  const shots = [...new Map(evidence.filter(entry => entry.path && entry.kind === 'screenshot').map(entry => [entry.path, entry])).values()]
  if (!texts.length && !files.length && !shots.length) return null
  return (
    <div className="stack-tight">
      <h4>Evidence</h4>
      {texts.length > 0 && <ul className="evidence">{texts.map((entry, i) => <li key={i}><span className="muted">{humanize(entry.kind)}</span><code className="wrap-anywhere">{entry.detail}</code></li>)}</ul>}
      {files.length > 0 && (
        <p className="row">
          {files.map((entry, i) => (
            <Button key={i} size="sm" icon="download" onClick={() => download(artifactUrl(entry.path, runId), entry.path.split(/[\\/]/).pop()).catch(error => toast.error(error.message))}>{entry.kind === 'trace' ? 'Playwright trace' : humanize(entry.kind)}</Button>
          ))}
        </p>
      )}
      {shots.length > 0 && <div className="shots">{shots.map(entry => <Screenshot key={entry.path} path={entry.path} runId={runId} alt={entry.detail ? `${title}: ${entry.detail}` : title} />)}</div>}
    </div>
  )
}
