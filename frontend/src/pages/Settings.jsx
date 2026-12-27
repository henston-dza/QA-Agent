import { useState } from 'react'
import { del, getApiKey, LOCKED_EVENT, setApiKey } from '../api/client'
import { useApi } from '../api/useApi'
import { Logo, PRODUCT_DESCRIPTION, TAGLINE } from '../brand/Logo'
import { DEFAULT_FORM, DEFAULTABLE, DEFAULTS_KEY, ENVIRONMENTS, FALLBACK_LIMITS } from '../features/newtest/request'
import { forgetRuns } from '../features/runs/useRun'
import { PageHeader } from '../layout/PageContext'
import { formatNumber, plural } from '../lib/format'
import { useStored } from '../lib/storage'
import { useTheme } from '../lib/theme'
import { Button, CopyButton, ErrorState, Field, KeyValue, LoadingBlock, Panel, Segmented, Select, Switch, Tag, TextInput, useConfirm, useToast } from '../ui'

const THEMES = [['dark', 'Dark', 'moon'], ['light', 'Light', 'sun'], ['system', 'System', 'monitor']]

function Section({ id, title, description, children }) {
  return (
    <section className="setting" aria-labelledby={id}>
      <div><h2 id={id}>{title}</h2><p className="muted small">{description}</p></div>
      <div className="stack">{children}</div>
    </section>
  )
}

function Appearance() {
  const { choice, choose } = useTheme()
  return (
    <Section id="appearance" title="Appearance" description="Kept in this browser.">
      <Panel>
        <div className="setting-row">
          <span><strong>Theme</strong><span className="muted small">Dark is made for long monitoring sessions, light for bright rooms.</span></span>
          <Segmented label="Theme" value={choice} onChange={choose} options={THEMES} />
        </div>
      </Panel>
    </Section>
  )
}

function TestDefaults({ limits }) {
  const [stored, store] = useStored(DEFAULTS_KEY, {})
  const values = { ...Object.fromEntries(DEFAULTABLE.map(name => [name, DEFAULT_FORM[name]])), ...stored }
  const set = changes => store({ ...stored, ...changes })
  const number = (name, label, hint) => {
    const { min, max } = limits[name]
    const value = values[name]
    const wrong = value === '' || !Number.isInteger(Number(value)) || Number(value) < min || Number(value) > max
    return <Field label={label} hint={wrong ? '' : hint} error={wrong ? `Enter a whole number from ${min} to ${max.toLocaleString()}.` : ''}><TextInput type="number" inputMode="numeric" min={min} max={max} value={value} onChange={event => set({ [name]: event.target.value === '' ? '' : Number(event.target.value) })} /></Field>
  }
  return (
    <Section id="defaults" title="Testing preferences" description="The starting point of New Test in this browser. Every test can still be changed before it starts.">
      <Panel>
        <div className="form-grid">
          <Field label="Kind of test"><Select value={values.workflow_mode} onChange={event => set({ workflow_mode: event.target.value })} options={[['autonomous', 'Autonomous'], ['exploratory', 'Exploratory']]} /></Field>
          <Field label="Environment"><Select value={values.environment} onChange={event => set({ environment: event.target.value })} options={ENVIRONMENTS.filter(name => name !== 'Production').map(name => [name, name])} /></Field>
          {number('max_pages', 'Pages at most')}
          {number('max_depth', 'Links deep', '0 tests only the first page')}
          {number('timeout_seconds', 'Time limit in seconds', 'Autonomous tests only')}
        </div>
        <div className="switches"><Switch label="Run without a window" description="Turn off to watch the browser on the computer that runs the server." checked={values.headless} onChange={value => set({ headless: value })} /></div>
        {Object.keys(stored).length > 0 && <Button size="sm" icon="refresh" onClick={() => store({})}>Back to the standard values</Button>}
      </Panel>
    </Section>
  )
}

function Security({ system }) {
  const [key, setKey] = useState(getApiKey)
  const required = system.access_key_required
  function forget() {
    setApiKey('')
    setKey('')
    if (required) window.dispatchEvent(new Event(LOCKED_EVENT))
  }
  return (
    <Section id="security" title="Security" description="Protection of this server and of the websites it tests.">
      <Panel>
        <div className="setting-row">
          <span>
            <strong>Access key</strong>
            <span className="muted small">{required ? 'This server only answers requests with the right key. This browser tab knows it until you close the tab.' : 'Not required. Everyone who can reach this server can start tests and read results. The operator can set QA_API_KEY to change that.'}</span>
          </span>
          {required ? <Button icon="lock" onClick={forget} disabled={!key}>Lock this tab</Button> : <Tag icon="alert">Open access</Tag>}
        </div>
        <div className="setting-row">
          <span><strong>Private networks and cloud metadata</strong><span className="muted small">Addresses inside a private network and the metadata services of cloud providers cannot be tested or reached by a redirect. This computer itself can be tested.</span></span>
          <Tag icon="shield">Always blocked</Tag>
        </div>
        <div className="setting-row">
          <span><strong>Host computer of a container</strong><span className="muted small">Only the listed addresses may be tested. <code>QA_ALLOWED_HOST_TARGETS</code></span></span>
          <span className="tags">{system.allowed_host_targets.length ? system.allowed_host_targets.map(target => <Tag key={target} mono>{target}</Tag>) : <Tag icon="shield">None allowed</Tag>}</span>
        </div>
        <div className="setting-row">
          <span><strong>Websites where data may be changed</strong><span className="muted small">{system.mutation_targets.length ? 'The server refuses the permission to change data for every other website. This computer itself is always included.' : 'The person who starts a run decides, and says whether the website is a test system. The operator can limit it to a list.'} <code>QA_MUTATION_TARGETS</code></span></span>
          <span className="tags">{system.mutation_targets.length ? system.mutation_targets.map(target => <Tag key={target} mono>{target}</Tag>) : <Tag icon="alert">Decided for each run</Tag>}</span>
        </div>
      </Panel>
    </Section>
  )
}

function Execution({ system }) {
  const range = name => `${formatNumber(system.limits[name].min)} to ${formatNumber(system.limits[name].max)}`
  return (
    <Section id="execution" title="Execution" description="Set by the operator with environment variables when the server starts. They can be read here, not changed.">
      <Panel>
        <KeyValue
          items={[
            ['Tests at the same time', <>{formatNumber(system.max_concurrent_runs)} <code className="muted">QA_MAX_CONCURRENT_RUNS</code></>],
            ['Tests that may wait', <>{formatNumber(system.max_queued_runs)} <code className="muted">QA_MAX_QUEUED_RUNS</code></>],
            ['Pages in one test', range('max_pages')],
            ['Links deep', range('max_depth')],
            ['Time limit', `${range('timeout_seconds')} seconds`],
            ['Storage', system.storage],
            ['Test planning', system.reasoning.mode === 'model' ? `Autonomous tests: built-in rules. Exploratory tests may also ask ${system.reasoning.model || 'a model'} (${system.reasoning.provider}).` : 'Built-in rules. No external service is asked.'],
          ]}
        />
      </Panel>
    </Section>
  )
}

function Api({ system }) {
  const base = `${window.location.origin}/api`
  const example = `curl ${system.access_key_required ? '-H "x-qa-api-key: $QA_API_KEY" ' : ''}"${base}/runs?limit=5"`
  return (
    <Section id="api" title="API" description="Everything in this application is also available to other programs.">
      <Panel>
        <div className="address"><span className="muted">Address</span><div className="example"><code>{base}</code><CopyButton text={base} label="Copy address" /></div></div>
        <div className="address"><span className="muted">Example{system.access_key_required ? ', with the access key in a header' : ', no access key required'}</span><div className="example"><code>{example}</code><CopyButton text={example} label="Copy example" /></div></div>
        <Button icon="external" href="/docs" target="_blank" rel="noreferrer">API documentation</Button>
      </Panel>
    </Section>
  )
}

function StoredData() {
  const confirm = useConfirm()
  const toast = useToast()
  const { data, error, reload } = useApi('/api/runs?limit=1', { paged: true })
  const count = data?.total
  const stored = count !== undefined ? `${plural(count, 'run')} with findings, screenshots and reports.` : error ? `The stored runs could not be counted. ${error.message}` : 'Counting stored runs'
  async function clear() {
    if (!await confirm({ title: 'Delete all test runs?', body: `${plural(count, 'run')} with all findings, screenshots and reports ${count === 1 ? 'is' : 'are'} deleted from this server. A test that is waiting or running has to be stopped first. This cannot be undone.`, action: 'Delete everything', danger: true })) return
    try {
      await del('/api/runs')
      forgetRuns()
      toast.success('All test runs were deleted.')
    } catch (problem) {
      toast.error(problem.message)
    }
    reload()
  }
  return (
    <Section id="data" title="Stored data" description="Results stay on this server until someone deletes them.">
      <Panel>
        <div className="setting-row">
          <span><strong>Test runs</strong><span className="muted small">{stored}</span></span>
          <Button variant="danger" icon="trash" disabled={!count} onClick={clear}>Delete all runs</Button>
        </div>
      </Panel>
    </Section>
  )
}

function About({ system }) {
  return (
    <Section id="about" title="About" description="What is running here.">
      <Panel>
        <div className="about"><Logo height={30} /><p>{PRODUCT_DESCRIPTION}</p><p className="muted">{TAGLINE}</p><p className="muted small">Version {system.version}</p></div>
      </Panel>
    </Section>
  )
}

export default function Settings() {
  const { data: system, error, loading, reload } = useApi('/api/system')
  return (
    <>
      <PageHeader title="Settings" description="Your preferences in this browser, and how this server is set up." />
      <div className="settings">
        <Appearance />
        <TestDefaults limits={system?.limits || FALLBACK_LIMITS} />
        {error ? <ErrorState error={error} onRetry={reload} title="The settings of the server could not be loaded" /> : loading ? <LoadingBlock label="Loading the settings of the server" height={260} /> : <><Security system={system} /><Execution system={system} /><Api system={system} /></>}
        <StoredData />
        {system && <About system={system} />}
      </div>
    </>
  )
}
