import { useState } from 'react'
import { useFile } from '../../api/useApi'
import { Dialog, Icon } from '../../ui'
import { artifactUrl } from './artifacts'

/** A stored screenshot. Click to see it in full size. */
export default function Screenshot({ path, runId, alt, className = '' }) {
  const url = artifactUrl(path, runId)
  const { source, failed } = useFile(url)
  const [broken, setBroken] = useState('')
  const [open, setOpen] = useState(false)
  if (!path) return null
  if (failed || broken === url) return <p className="shot-missing"><Icon name="image" size={15} /> The screenshot is no longer stored.</p>
  return (
    <>
      <button type="button" className={`shot ${className}`} onClick={() => setOpen(true)} aria-label={`${alt}. Show in full size`}>
        {source ? <img src={source} alt={alt} loading="lazy" onError={() => setBroken(url)} /> : <span className="skeleton shot-loading" />}
      </button>
      <Dialog open={open} onClose={() => setOpen(false)} title={alt} size="xl" className="shot-dialog">
        <img src={source} alt={alt} />
      </Dialog>
    </>
  )
}
