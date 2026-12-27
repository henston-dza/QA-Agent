import { useMemo, useState } from 'react'
import { useLocation, useNavigate } from 'react-router'
import { post } from '../api/client'
import { useApi } from '../api/useApi'
import { BROWSERS, buildRequest, CHECKS, DEFAULT_FORM, DEFAULTS_KEY, ENVIRONMENTS, FALLBACK_LIMITS, formOf, isLocal, missingFor, planOf, problemsOf } from '../features/newtest/request'
import { useActiveRuns } from '../layout/ActiveRuns'
import { PageHeader } from '../layout/PageContext'
import { hostOf, plural } from '../lib/format'
import { readStored, useMedia } from '../lib/storage'
import { Button, CopyButton, Field, Icon, Notice, Panel, Select, Switch, Tag, TextArea, TextInput, useToast } from '../ui'

const MODES = [
  {
    id: 'autonomous', icon: 'adaptive', title: 'Autonomous', tag: 'Recommended',
    text: 'Understands the website, derives its own scenarios and carries them out step by step. Recovers from failed steps where that is safe and repeats failures before it calls them a defect.',
    fit: 'For finding out whether the functions of a website work.',
  },
  {
    id: 'exploratory', icon: 'discovery', title: 'Exploratory',
    text: 'Visits pages with one or more browsers and runs a wide set of fixed checks: security headers, accessibility, performance, links and forms. Reports what it sees once.',
    fit: 'For a broad audit, or for checking several browsers.',
  },
]

/** Bring the first field with a problem into view. */
function showFirstProblem(form) {
  window.requestAnimationFrame(() => form.querySelector('[aria-invalid="true"], [data-invalid="true"] input')?.focus())
}

function RunPlan({ form, problems, submitting, error, tried }) {
  const { does, never } = planOf(form)
  const { runs } = useActiveRuns()
  const host = form.url.trim() && !problems.url ? hostOf(form.url.trim()) : ''
  const production = form.environment === 'Production'
  const count = Object.keys(problems).length
  return (
    <aside className="run-plan" aria-label="What this test will do">
      <Panel title="This test will">
        <p className="run-plan-target truncate">{host || <span className="muted">Enter an address</span>}</p>
        <p className="run-plan-tags">
          <Tag icon={form.workflow_mode === 'autonomous' ? 'adaptive' : 'discovery'}>{form.workflow_mode === 'autonomous' ? 'Autonomous' : 'Exploratory'}</Tag>
          <Tag>{form.environment}</Tag>
          {host && isLocal(form.url) && <Tag>Local address</Tag>}
        </p>
        <ul className="plan-does">
          {does.map(entry => <li key={entry.text} className={entry.tone === 'warn' ? 'is-warn' : ''}><Icon name={entry.tone === 'warn' ? 'alert' : 'check'} size={15} /><span>{entry.text}</span></li>)}
        </ul>
        <h3>It will not</h3>
        <ul className="plan-never">{never.map(text => <li key={text}><Icon name="shield" size={15} /><span>{text}</span></li>)}</ul>
        {production && form.allow_mutations && <Notice tone="fail" title="Changes on a production system">Real customers and records can be affected, and changes cannot be taken back. Use a test system whenever there is one.</Notice>}
        <Button type="submit" variant="primary" size="lg" icon="play" loading={submitting} className="btn-block">{submitting ? 'Starting' : 'Start test'}</Button>
        {tried && count > 0 && <p className="field-error" role="alert"><Icon name="alert" size={14} />{count === 1 ? 'One entry needs' : `${count} entries need`} your attention.</p>}
        {error && <Notice tone="fail" title="The test did not start">{error}</Notice>}
        {runs.length > 0 && <p className="muted small">{plural(runs.length, 'test')} {runs.length === 1 ? 'is' : 'are'} running. Yours waits when no slot is free.</p>}
      </Panel>
    </aside>
  )
}

export default function NewTest() {
  const location = useLocation()
  const navigate = useNavigate()
  const toast = useToast()
  const { reload } = useActiveRuns()
  const defaults = useMemo(() => ({ ...DEFAULT_FORM, ...readStored(DEFAULTS_KEY, {}) }), [])
  const repeated = location.state?.request
  const [form, setForm] = useState(() => (repeated ? formOf(repeated, defaults) : { ...defaults, url: location.state?.url || '' }))
  const [tried, setTried] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  // On a phone the focus would open the keyboard over the page.
  const keyboard = useMedia('(pointer: fine)')
  const { data: system } = useApi('/api/system')
  const limits = system?.limits || FALLBACK_LIMITS

  const autonomous = form.workflow_mode === 'autonomous'
  const production = form.environment === 'Production'
  const problems = problemsOf(form, limits)
  const shown = tried ? problems : {}
  const set = changes => { setForm(current => ({ ...current, ...changes })); setError('') }
  const text = name => ({ value: form[name], onChange: event => set({ [name]: event.target.value }) })
  const number = name => ({ type: 'number', inputMode: 'numeric', min: limits[name].min, max: limits[name].max, ...text(name) })
  const withoutPassword = () => JSON.stringify({ ...buildRequest(form), credentials: { username: form.username.trim(), password: '' } }, null, 2)

  function repeat(event) {
    setTried(true)
    if (Object.keys(problems).length) return showFirstProblem(event.currentTarget.form)
    const { credentials: _, ...request } = buildRequest(form)
    return navigate('/schedule', { state: { request } })
  }

  async function submit(event) {
    event.preventDefault()
    setTried(true)
    if (Object.keys(problems).length) return showFirstProblem(event.currentTarget)
    setSubmitting(true)
    setError('')
    try {
      const { run_id: runId } = await post('/api/runs/start', buildRequest(form))
      set({ password: '' })
      reload()
      navigate(`/runs/${runId}`)
    } catch (problem) {
      setError(problem.message)
      setSubmitting(false)
    }
    return undefined
  }

  return (
    <form className="new-test" onSubmit={submit} noValidate>
      <PageHeader
        title="New Test"
        description="Give HINSHO an address and say what it may do there. It works out the rest."
        actions={
          <>
            <CopyButton iconOnly={false} size="md" label="Copy as JSON" text={withoutPassword} />
            <Button icon="schedule" onClick={repeat}>Schedule</Button>
            <Button icon="refresh" onClick={() => { setForm(defaults); setTried(false); setError(''); toast.info('The form is back at your defaults.') }}>Reset</Button>
          </>
        }
      />
      {repeated && <Notice title={`Settings of the test of ${hostOf(repeated.url)}`}>Sign-in data and permissions are not carried over. Enter them again if this test needs them.</Notice>}

      <div className="new-test-layout">
        <div className="stack-loose">
          <Panel title="Website">
            <div className="form-grid">
              <Field label="Application URL" error={shown.url} className="span-2">
                <TextInput type="url" inputMode="url" autoComplete="url" autoFocus={!repeated && keyboard} required placeholder="https://staging.example.com" {...text('url')} />
              </Field>
              <Field label="Name" optional hint="Shown in lists and reports. The host name is used when this is empty."><TextInput placeholder={hostOf(form.url) || 'Customer portal'} {...text('application_name')} /></Field>
              <Field label="Environment" hint={production ? 'Production needs an extra permission below.' : 'Prefer a test system over the live website.'}>
                <Select options={ENVIRONMENTS.map(name => [name, name])} value={form.environment} onChange={event => set({ environment: event.target.value, allow_production: false })} />
              </Field>
            </div>
          </Panel>

          <Panel title="Kind of test">
            <div className="mode-cards" role="radiogroup" aria-label="Kind of test">
              {MODES.map(mode => (
                <label key={mode.id} className={`mode-card ${form.workflow_mode === mode.id ? 'is-active' : ''}`}>
                  <input type="radio" name="workflow_mode" value={mode.id} checked={form.workflow_mode === mode.id} onChange={() => set({ workflow_mode: mode.id })} />
                  <span className="mode-card-head"><Icon name={mode.icon} size={18} /><strong>{mode.title}</strong>{mode.tag && <Tag>{mode.tag}</Tag>}</span>
                  <span className="secondary">{mode.text}</span>
                  <span className="muted small">{mode.fit}</span>
                </label>
              ))}
            </div>
          </Panel>

          <Panel title="Instructions" description={autonomous ? 'All optional. HINSHO tests these topics first.' : 'All optional. They become test cases and help to rate findings.'}>
            <div className="form-grid">
              <Field label="Test priorities" hint="One per line, for example: checkout"><TextArea placeholder={'checkout\nsearch'} {...text('test_priorities')} /></Field>
              <Field label="Expected workflows" hint="What a visitor must be able to do"><TextArea placeholder={'Find a product\nAsk for a quote'} {...text('expected_workflows')} /></Field>
              {!autonomous && (
                <>
                  <Field label="Business rules" hint="One per line"><TextArea placeholder="A transfer fails without sufficient funds" {...text('business_rules')} /></Field>
                  <Field label="User roles" hint="One per line"><TextArea placeholder={'Customer\nAdministrator'} {...text('user_roles')} /></Field>
                  <Field label="Description" className="span-2" hint="What the application is for"><TextArea rows={2} {...text('description')} /></Field>
                </>
              )}
            </div>
          </Panel>

          <Panel title="Test account" description="Optional. Use an account that exists only for testing. The password is never stored or shown in reports.">
            <div className="form-grid">
              <Field label="User name" error={shown.username}><TextInput autoComplete="off" spellCheck="false" {...text('username')} /></Field>
              <Field label="Password" error={shown.password}><TextInput type="password" autoComplete="new-password" {...text('password')} /></Field>
            </div>
          </Panel>

          <Panel title="Permissions and safety">
            <div className="switches">
              <Switch
                tone="warn"
                label="Allow changes to test data"
                description={autonomous
                  ? 'Off: forms that would save something are recognised, but not sent. On: they are sent with test values. Payments and deletions stay off either way.'
                  : 'Off: nothing is changed, except on a local address, where forms and the cart are used with test data. On: records are created, changed and deleted, and buttons are pressed without knowing their effect.'}
                checked={form.allow_mutations}
                onChange={value => set({ allow_mutations: value })}
              />
              {production && (
                <div data-invalid={shown.allow_production ? true : undefined}>
                  <Switch tone="warn" label="Allow this production system" description="I am permitted to test this live website, and I know that visitors use it at the same time." checked={form.allow_production} onChange={value => set({ allow_production: value })} />
                  {shown.allow_production && <p className="field-error"><Icon name="alert" size={14} />{shown.allow_production}</p>}
                </div>
              )}
            </div>
            {autonomous && <Field label="Do not open" optional hint="One path per line. A star stands for anything, for example /reports/*"><TextArea mono rows={2} placeholder={'/admin\n/reports/*'} {...text('excluded_paths')} /></Field>}
            <Notice tone="safe" title="Always in force">Addresses in private networks and internal cloud services are refused. HINSHO stays on the website and does not follow links to other sites.</Notice>
          </Panel>

          <Panel title="Scope">
            <div className="form-grid form-grid-3">
              <Field label="Pages at most" error={shown.max_pages}><TextInput {...number('max_pages')} /></Field>
              <Field label="Links deep" error={shown.max_depth} hint={shown.max_depth ? '' : '0 tests only the first page'}><TextInput {...number('max_depth')} /></Field>
              {autonomous && <Field label="Time limit in seconds" error={shown.timeout_seconds} hint={shown.timeout_seconds ? '' : 'What was found until then is kept'}><TextInput {...number('timeout_seconds')} /></Field>}
            </div>
            {!autonomous && (
              <fieldset className="choice" data-invalid={shown.browser_names ? true : undefined}>
                <legend className="field-label">Browsers</legend>
                <div className="chips">
                  {BROWSERS.map(([id, label]) => (
                    <button key={id} type="button" className="chip" aria-pressed={form.browser_names.includes(id)} onClick={() => set({ browser_names: form.browser_names.includes(id) ? form.browser_names.filter(name => name !== id) : [...form.browser_names, id] })}>{label}</button>
                  ))}
                </div>
                <p className="field-hint">Each browser must be installed on the server.</p>
                {shown.browser_names && <p className="field-error"><Icon name="alert" size={14} />{shown.browser_names}</p>}
              </fieldset>
            )}
            <div className="switches">
              <Switch label="Run without a window" description="Turn off to watch the browser on the computer that runs the server." checked={form.headless} onChange={value => set({ headless: value })} />
              {!autonomous && form.browser_names.length > 1 && <Switch label="Browsers at the same time" description="Faster, but needs more memory." checked={form.parallel_browsers} onChange={value => set({ parallel_browsers: value })} />}
            </div>
          </Panel>

          {!autonomous && (
            <Panel title="Additional checks" description="Links, page errors, load times and accessibility are always checked.">
              <div className="check-groups">
                {CHECKS.map(group => (
                  <fieldset key={group.title}>
                    <legend>{group.title}</legend>
                    <div className="switches">
                      {group.items.map(([name, label, description, need]) => {
                        const missing = missingFor(need, form)
                        return <Switch key={name} label={label} description={missing ? `${description} ${missing}` : description} disabled={Boolean(missing)} checked={form[name] && !missing} tone={need === 'security' ? 'warn' : ''} onChange={value => set({ [name]: value })} />
                      })}
                    </div>
                  </fieldset>
                ))}
              </div>
            </Panel>
          )}
        </div>
        <RunPlan form={form} problems={problems} submitting={submitting} error={error} tried={tried} />
      </div>
    </form>
  )
}
