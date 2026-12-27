/**
 * The only place that talks to the server. Adds the API key when the server asks for one and
 * turns every failure into an ``ApiError`` with a sentence a person can act on.
 */
const KEY_NAME = 'hinsho.apiKey'
export const LOCKED_EVENT = 'hinsho:locked'

export class ApiError extends Error {
  constructor(message, status = 0) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/** The key lives only as long as the browser tab and is never written to disk by the dashboard. */
export const getApiKey = () => window.sessionStorage.getItem(KEY_NAME) || ''
export function setApiKey(key) {
  if (key) window.sessionStorage.setItem(KEY_NAME, key)
  else window.sessionStorage.removeItem(KEY_NAME)
}

async function explain(response) {
  let detail
  try {
    detail = (await response.json())?.detail
  } catch {
    detail = ''
  }
  if (Array.isArray(detail)) detail = detail.map(entry => entry.msg || String(entry)).join('. ')
  if (detail) return String(detail)
  if (response.status === 404) return 'It does not exist, or it was deleted.'
  return `The server answered with an error (HTTP ${response.status}).`
}

export async function request(path, { method = 'GET', body, signal } = {}) {
  const key = getApiKey()
  const headers = {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (key) headers['x-qa-api-key'] = key
  let response
  try {
    response = await fetch(path, { method, signal, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  } catch (error) {
    if (error.name === 'AbortError') throw error
    throw new ApiError('HINSHO cannot reach its server. Check that it is running and that you are connected.')
  }
  if (response.status === 401) window.dispatchEvent(new Event(LOCKED_EVENT))
  if (!response.ok) throw new ApiError(await explain(response), response.status)
  return response
}

export const get = async (path, options) => (await request(path, options)).json()
export const post = async (path, body, options) => (await request(path, { ...options, method: 'POST', body: body ?? {} })).json()
export const del = async (path, options) => (await request(path, { ...options, method: 'DELETE' })).json()

/** A list with the number of all matching entries, which the server sends in a header. */
export async function getPage(path, options) {
  const response = await request(path, options)
  const items = await response.json()
  return { items, total: Number(response.headers.get('X-Total-Count') ?? items.length) }
}

/** Save a file under the name the server gives it. */
export async function download(path, fallbackName) {
  const response = await request(path)
  const name = /filename="?([^";]+)"?/.exec(response.headers.get('content-disposition') || '')?.[1] || fallbackName
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** Open the HTML report. With an API key a plain link would be refused, so the page is fetched with its images. */
export async function openReport(runId) {
  const path = `/api/runs/${encodeURIComponent(runId)}/report`
  if (!getApiKey()) {
    window.open(path, '_blank', 'noopener')
    return
  }
  const view = window.open('', '_blank')
  if (!view) throw new Error('The browser blocked the new tab. Allow pop-ups for this address to open reports.')
  let html
  try {
    html = await (await request(path)).text()
  } catch (error) {
    view.close()
    throw error
  }
  const files = [...new Set([...html.matchAll(/(?:src|href)=['"](\/api\/artifacts\/[^'"]+)['"]/g)].map(match => match[1]))]
  for (const file of files) {
    try {
      const blob = await (await request(file)).blob()
      html = html.split(file).join(URL.createObjectURL(blob))
    } catch {
      // A missing image must not keep the report from opening.
    }
  }
  view.location = URL.createObjectURL(new Blob([html], { type: 'text/html' }))
}

export function query(values) {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(values)) if (value !== undefined && value !== null && value !== '' && value !== 'all') params.set(name, value)
  const text = params.toString()
  return text ? `?${text}` : ''
}
