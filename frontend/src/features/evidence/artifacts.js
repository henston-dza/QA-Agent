/** Turn a stored evidence path into the address of the artifact endpoint. */
export function artifactUrl(path, runId) {
  if (!path) return ''
  const normalized = `/${String(path).replace(/\\/g, '/')}`
  const evidence = normalized.lastIndexOf('/evidence/')
  if (evidence >= 0 && runId) return `/api/artifacts/${runId}/evidence/${normalized.slice(evidence + '/evidence/'.length)}`
  const index = normalized.indexOf('artifacts/')
  if (index >= 0) return `/api/${normalized.slice(index)}`
  return runId ? `/api/artifacts/${runId}/evidence/${normalized.split('/').pop()}` : ''
}
