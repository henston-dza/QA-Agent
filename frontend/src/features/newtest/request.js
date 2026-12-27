import { hostOf, splitList } from '../../lib/format'

export const ENVIRONMENTS = ['QA', 'UAT', 'Production']
export const BROWSERS = [['chromium', 'Chromium'], ['firefox', 'Firefox'], ['webkit', 'WebKit']]

export const DEFAULT_FORM = {
  url: '', application_name: '', environment: 'QA', workflow_mode: 'autonomous',
  description: '', expected_workflows: '', test_priorities: '', business_rules: '', user_roles: '',
  username: '', password: '',
  allow_mutations: false, allow_production: false, excluded_paths: '',
  max_pages: 15, max_depth: 2, timeout_seconds: 300, headless: true,
  browser_names: ['chromium'], parallel_browsers: false, mobile_emulation: false, dark_mode_testing: false,
  security_authorized: true, allow_active_security_probes: false, csrf_check: false, rate_limit_check: false, file_upload_check: false,
  test_logout: false, test_session_timeout: false, test_keyboard_navigation: false, detect_overlaps: false,
  test_negative_inputs: false, test_boundary_values: false, test_button_functionality: false,
}

/** Settings a person may keep as their own starting point. */
export const DEFAULTABLE = ['workflow_mode', 'environment', 'max_pages', 'max_depth', 'timeout_seconds', 'headless']
export const DEFAULTS_KEY = 'hinsho.testDefaults'
export const FALLBACK_LIMITS = { max_pages: { min: 1, max: 100 }, max_depth: { min: 0, max: 5 }, timeout_seconds: { min: 30, max: 3600 } }

const LISTS = ['expected_workflows', 'test_priorities', 'business_rules', 'user_roles', 'excluded_paths']

/** Checks of the exploratory mode, in groups. ``needs`` names the permission without which a check does nothing. */
export const CHECKS = [
  {
    title: 'Display',
    items: [
      ['mobile_emulation', 'Phone layout', 'Visits the pages again as a phone.'],
      ['dark_mode_testing', 'Dark appearance', 'Takes a second picture of each page in dark mode.'],
      ['detect_overlaps', 'Overlapping elements', 'Reports controls and texts that cover each other.'],
    ],
  },
  {
    title: 'Interaction',
    items: [
      ['test_keyboard_navigation', 'Keyboard navigation', 'Moves through the page with the Tab key and looks for a visible focus.'],
      ['test_button_functionality', 'Buttons', 'Presses a button that does not send a form and looks for errors.', 'submit'],
      ['test_negative_inputs', 'Invalid input', 'Sends a form with characters that must not be accepted as they are.', 'submit'],
      ['test_boundary_values', 'Very long input', 'Sends a form with 10,000 characters in one field.', 'submit'],
    ],
  },
  {
    title: 'Session',
    items: [
      ['test_logout', 'Signing out', 'Checks that protected pages are closed after signing out.', 'account'],
      ['test_session_timeout', 'Session expiry', 'Waits and checks whether the session ends.', 'account'],
    ],
  },
  {
    title: 'Security',
    items: [
      ['security_authorized', 'Passive security checks', 'Reads response headers and settings. Nothing is attacked. Only for websites you are allowed to test.'],
      ['csrf_check', 'Protection against forged requests', 'Looks for a token in forms that change data.'],
      ['file_upload_check', 'File uploads', 'Looks at the restrictions of upload fields. No file is sent.'],
      ['allow_active_security_probes', 'Active probes', 'Enters harmless attack patterns into fields and watches the reaction. Needs the passive checks and the written consent of the operator.', 'security'],
      ['rate_limit_check', 'Rate limit', 'Sends several quick requests and expects to be slowed down.', 'probes'],
    ],
  },
]

export const isLocal = url => {
  try {
    const host = new URL(url).hostname.replace(/^\[|\]$/g, '')
    return host === 'localhost' || host === '::1' || /^127\./.test(host)
  } catch {
    return false
  }
}

const isProduction = form => form.environment === 'Production'

/** The rule of the server for forms in exploratory runs: free on local test systems, elsewhere with permission. */
export const maySubmit = form => form.allow_mutations || (isLocal(form.url) && !isProduction(form))

/** Why a check cannot work with the other settings, or an empty text. */
export function missingFor(need, form) {
  if (need === 'submit' && !maySubmit(form)) return 'Needs permission to change test data.'
  if (need === 'account' && !(form.username && form.password)) return 'Needs a test account.'
  if (need === 'security' && !form.security_authorized) return 'Needs the passive security checks.'
  if (need === 'probes' && !(form.security_authorized && form.allow_active_security_probes)) return 'Needs active probes.'
  return ''
}

const EXPLORATORY_ONLY = CHECKS.flatMap(group => group.items.map(([name, , , need]) => [name, need]))

/** The request exactly as the server expects it. Settings of the other mode are left at their defaults. */
export function buildRequest(form) {
  const { username, password, ...rest } = form
  const request = { ...rest, url: form.url.trim(), application_name: form.application_name.trim() || hostOf(form.url.trim()), description: form.description.trim(), credentials: { username: username.trim(), password } }
  for (const name of LISTS) request[name] = splitList(form[name])
  for (const name of ['max_pages', 'max_depth', 'timeout_seconds']) request[name] = form[name] === '' || Number.isNaN(Number(form[name])) ? DEFAULT_FORM[name] : Number(form[name])
  if (form.workflow_mode === 'autonomous') {
    for (const [name] of EXPLORATORY_ONLY) request[name] = false
    Object.assign(request, { description: '', business_rules: [], user_roles: [], browser_names: ['chromium'], parallel_browsers: false })
  } else {
    for (const [name, need] of EXPLORATORY_ONLY) if (missingFor(need, form)) request[name] = false
    request.excluded_paths = []
    if (form.browser_names.length < 2) request.parallel_browsers = false
  }
  if (!isProduction(form)) request.allow_production = false
  return request
}

/** The form for a stored request. The server removes sign-in data before it stores a run, so none is carried over. */
export function formOf(request, defaults = {}) {
  const form = { ...DEFAULT_FORM, ...defaults }
  for (const name of Object.keys(DEFAULT_FORM)) {
    const value = request?.[name]
    if (value === undefined || value === null || name === 'username' || name === 'password') continue
    form[name] = LISTS.includes(name) ? [].concat(value).join('\n') : value
  }
  if (!ENVIRONMENTS.includes(form.environment)) form.environment = 'QA'
  // Permission to touch production or to change data is given for one run, not inherited from an old one.
  return { ...form, allow_production: false, allow_mutations: false }
}

export function problemsOf(form, limits) {
  const problems = {}
  try {
    const { protocol } = new URL(form.url.trim())
    if (!['http:', 'https:'].includes(protocol)) problems.url = 'The address must start with http:// or https://.'
  } catch {
    problems.url = form.url.trim() ? 'This is not a complete address. Example: https://staging.example.com' : 'Enter the address of the website.'
  }
  if (isProduction(form) && !form.allow_production) problems.allow_production = 'The server refuses production targets until you confirm this.'
  for (const [name, { min, max }] of Object.entries(limits)) {
    const value = Number(form[name])
    if (form[name] === '' || !Number.isInteger(value) || value < min || value > max) problems[name] = `Enter a whole number from ${min} to ${max.toLocaleString()}.`
  }
  if (Boolean(form.username.trim()) !== Boolean(form.password)) problems[form.password ? 'username' : 'password'] = 'Signing in needs both a user name and a password.'
  if (form.workflow_mode === 'exploratory' && !form.browser_names.length) problems.browser_names = 'Choose at least one browser.'
  return problems
}

/** What the run will do and what it will not do, in plain words. ``tone`` marks what deserves a second look. */
export function planOf(form) {
  const autonomous = form.workflow_mode === 'autonomous'
  const signIn = Boolean(form.username && form.password)
  const does = []
  const never = []
  if (autonomous) never.push('pay, delete records or end an account')
  else if (!form.allow_mutations) never.push('delete records or press buttons whose effect is unknown')
  else never.push('pay, end an account or delete records that it did not create')
  if (autonomous) {
    does.push({ text: `Explore up to ${form.max_pages} pages, ${form.max_depth} links deep, for at most ${Math.round(Number(form.timeout_seconds) / 60) || 1} min.` })
    does.push({ text: 'Recognise what the website can do and derive scenarios from it.' })
    does.push({ text: 'Carry them out, recover from failed steps where that is safe, and repeat failures to confirm them.' })
  } else {
    const browsers = BROWSERS.filter(([id]) => form.browser_names.includes(id)).map(([, name]) => name)
    does.push({ text: `Visit up to ${form.max_pages} pages, ${form.max_depth} links deep, in ${browsers.join(', ') || 'no browser'}.` })
    const checks = CHECKS.flatMap(group => group.items).filter(([name, , , need]) => form[name] && !missingFor(need, form)).map(([, label]) => label.toLowerCase())
    does.push({ text: `Run the standard checks${checks.length ? ` and ${checks.length} more: ${checks.join(', ')}` : ''}.` })
    does.push({ text: 'Report each finding once, without confirming it by repetition.' })
  }
  if (signIn) does.push({ text: 'Sign in with the test account.' })
  const where = isProduction(form) ? ' on a production system' : ''
  if (form.allow_mutations && autonomous) does.push({ text: `Send forms with test data${where}. Records can be created or changed.`, tone: 'warn' })
  else if (form.allow_mutations) does.push({ text: `Send forms with test data${where}, press up to three buttons on each page that look harmless, and create, change and delete a record of its own.`, tone: 'warn' })
  else if (!autonomous && maySubmit(form)) does.push({ text: 'Send forms and use the cart with test data, because the address is local.', tone: 'warn' })
  else never.unshift('send forms that change data')
  if (!autonomous && form.allow_active_security_probes && form.security_authorized) does.push({ text: 'Enter harmless attack patterns into fields.', tone: 'warn' })
  if (!signIn) never.push('open pages behind a sign-in')
  never.push('leave this website')
  return { does, never }
}
