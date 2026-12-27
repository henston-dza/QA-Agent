/** Dates, durations and numbers, written the same way everywhere. */
const LOCALE = undefined // the language of the browser

/** The server stores times in UTC, partly without saying so; schedules use seconds since 1970. */
export function parseTime(value) {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'number') return new Date(value * 1000)
  let text = String(value).trim().replace(' ', 'T')
  if (!/[zZ]$|[+-]\d{2}:?\d{2}$/.test(text)) text += text.includes('T') ? 'Z' : 'T00:00:00Z'
  const date = new Date(text)
  return Number.isNaN(date.getTime()) ? null : date
}

export function formatDateTime(value) {
  const date = parseTime(value)
  return date ? date.toLocaleString(LOCALE, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '–'
}

export function formatDate(value) {
  const date = parseTime(value)
  return date ? date.toLocaleDateString(LOCALE, { day: 'numeric', month: 'short', year: 'numeric' }) : '–'
}

export function formatClock(value) {
  const date = parseTime(value)
  return date ? date.toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '–'
}

export function formatRelative(value, now = Date.now()) {
  const date = parseTime(value)
  if (!date) return '–'
  const seconds = Math.round((date.getTime() - now) / 1000)
  const units = [['year', 31536000], ['month', 2592000], ['week', 604800], ['day', 86400], ['hour', 3600], ['minute', 60]]
  const formatter = new Intl.RelativeTimeFormat(LOCALE, { numeric: 'auto' })
  for (const [unit, size] of units) if (Math.abs(seconds) >= size) return formatter.format(Math.trunc(seconds / size), unit)
  return 'just now'
}

/** A number and its unit, which never end up on two lines. */
const unit = (value, name) => `${value}\u00a0${name}`

export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return '–'
  const total = Number(seconds)
  if (total === 0) return unit(0, 's')
  if (total < 1) return unit(Math.round(total * 1000), 'ms')
  if (total < 60) return unit(total < 10 ? total.toFixed(1) : Math.round(total), 's')
  const whole = Math.round(total)
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor((whole % 3600) / 60)
  const rest = whole % 60
  if (hours) return `${unit(hours, 'h')} ${unit(minutes, 'min')}`
  return rest ? `${unit(minutes, 'min')} ${unit(rest, 's')}` : unit(minutes, 'min')
}

/** A running clock: ``0:42``, ``12:05``, ``1:02:33``. */
export function formatTimer(seconds) {
  const whole = Math.max(0, Math.floor(seconds || 0))
  const parts = [Math.floor(whole / 3600), Math.floor((whole % 3600) / 60), whole % 60]
  return (parts[0] ? parts : parts.slice(1)).map((part, i) => (i ? String(part).padStart(2, '0') : part)).join(':')
}

export const formatMs = ms => (ms === null || ms === undefined ? '–' : formatDuration(Number(ms) / 1000))

export function formatNumber(value) {
  return value === null || value === undefined ? '–' : Number(value).toLocaleString(LOCALE)
}

export function formatPercent(value, digits = 0) {
  return value === null || value === undefined ? '–' : `${Number(value).toLocaleString(LOCALE, { maximumFractionDigits: digits })}%`
}

export const plural = (count, noun, many = `${noun}s`) => `${formatNumber(count)} ${count === 1 ? noun : many}`

const ABBREVIATIONS = new Set(['api', 'cors', 'css', 'csrf', 'dom', 'html', 'http', 'https', 'id', 'json', 'pdf', 'seo', 'spa', 'sql', 'ui', 'url', 'xss'])

/** ``broken_link`` → ``Broken link``, ``ui_rendering`` → ``UI rendering`` */
export function humanize(value) {
  const text = String(value || '').replace(/[_-]+/g, ' ').trim().replace(/\b[a-z]+\b/g, word => (ABBREVIATIONS.has(word) ? word.toUpperCase() : word))
  return text ? text[0].toUpperCase() + text.slice(1) : ''
}

/** The name a person gave a test, or the host of the website. */
export const nameOf = run => run.application_name || hostOf(run.url)

export function hostOf(url) {
  try {
    return new URL(url).host
  } catch {
    return String(url || '')
  }
}

/** The part of an address that distinguishes pages of one site. */
export function pathOf(url) {
  try {
    const parsed = new URL(url)
    return `${parsed.pathname}${parsed.search}${parsed.hash}` || '/'
  } catch {
    return String(url || '')
  }
}

export const splitList = value => String(value || '').split(/[\n,]/).map(entry => entry.trim()).filter(Boolean)
