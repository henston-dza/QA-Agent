import { useState } from 'react'
import { useLocation, useNavigate } from 'react-router'
import { del, post } from '../api/client'
import { useApi } from '../api/useApi'
import { DEFAULT_FORM, DEFAULTS_KEY, buildRequest, ENVIRONMENTS, FALLBACK_LIMITS, formOf, problemsOf } from '../features/newtest/request'
import { PageHeader } from '../layout/PageContext'
import { formatDateTime, formatRelative, hostOf, parseTime } from '../lib/format'
import { readStored } from '../lib/storage'
import { Button, Dialog, EmptyState, ErrorState, Field, Icon, IconButton, LoadingBlock, ModeBadge, Notice, Panel, Segmented, Select, Switch, Table, Tag, TextArea, TextInput, Tooltip, useConfirm, useToast } from '../ui'

const UNITS = [['1', 'minutes'], ['60', 'hours'], ['1440', 'days']]
const MINIMUM = 5

/** ``90`` → ``Every 90 minutes``, ``1440`` → ``Every day`` */
function intervalText(minutes) {
  const [size, name] = [...UNITS].reverse().find(([value]) => minutes % Number(value) === 0)
  const amount = minutes / Number(size)
  return amount === 1 ? `Every ${name.slice(0, -1)}` : `Every ${amount.toLocaleString()} ${name}`
}

function CreateDialog({ open, onClose, onCreated, start }) {
  const toast = useToast()
  const [view, setView] = useState('fields')
  const [name, setName] = useState('')
  const [amount, setAmount] = useState('1')
  const [unit, setUnit] = useState('1440')
  const [form, setForm] = useState(() => ({ ...(start ? formOf(start, DEFAULT_FORM) : { ...DEFAULT_FORM, ...readStored(DEFAULTS_KEY, {}) }), headless: true }))
  const [json, setJson] = useState('')
  const [tried, setTried] = useState(false)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const { data: system } = useApi('/api/system', { enabled: open })
  const set = changes => { setForm(current => ({ ...current, ...changes })); setError('') }

  const minutes = Number(amount) * Number(unit)
  const { url, max_pages: maxPages, max_depth: maxDepth, allow_production: permission } = problemsOf(form, system?.limits || FALLBACK_LIMITS)
  const problems = {
    ...(Number.isInteger(minutes) && minutes >= MINIMUM ? {} : { interval: `At least ${MINIMUM} minutes, in whole minutes.` }),
    ...(view === 'fields' ? { url, maxPages, maxDepth, permission } : {}),
  }
  const shown = tried ? problems : {}

  function change(next) {
    // The fields are the starting point of the JSON text; the text is what is sent while it is shown.
    if (next === 'json') setJson(JSON.stringify(buildRequest(form), null, 2))
    setView(next)
    setError('')
  }

  async function submit(event) {
    event.preventDefault()
    setTried(true)
    if (Object.values(problems).some(Boolean)) return
    let request
    try {
      request = view === 'json' ? JSON.parse(json) : buildRequest(form)
    } catch (problem) {
      setError(`This is not valid JSON: ${problem.message}`)
      return
    }
    setSaving(true)
    try {
      await post('/api/schedules', { name: name.trim() || request.application_name || hostOf(request.url), every_minutes: minutes, request })
      toast.success('The schedule was created.')
      onCreated()
    } catch (problem) {
      setError(problem.message)
    }
    setSaving(false)
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="New schedule"
      description="The same test, repeated while this server is running."
      size="lg"
      footer={<><Button onClick={onClose}>Cancel</Button><Button type="submit" form="schedule-form" variant="primary" loading={saving}>Create schedule</Button></>}
    >
      <form id="schedule-form" className="stack" onSubmit={submit} noValidate>
        {start && <Notice title={`Settings of the test of ${hostOf(start.url)}`}>Sign-in data and permissions are not carried over. The JSON view shows and changes all options.</Notice>}
        <div className="form-grid">
          <Field label="Name" optional><TextInput placeholder={hostOf(form.url) || 'Nightly test'} value={name} onChange={event => setName(event.target.value)} /></Field>
          <div className="interval">
            <Field label="Repeat every" error={shown.interval}><TextInput type="number" min="1" inputMode="numeric" value={amount} onChange={event => setAmount(event.target.value)} /></Field>
            <Select aria-label="Unit" value={unit} onChange={event => setUnit(event.target.value)} options={UNITS} />
          </div>
        </div>
        <div className="row-between row"><h3>What to test</h3><Segmented label="Enter the test as" value={view} onChange={change} options={[['fields', 'Fields'], ['json', 'JSON']]} /></div>
        {view === 'fields' ? (
          <div className="form-grid">
            <Field label="Application URL" error={shown.url} className="span-2"><TextInput type="url" inputMode="url" placeholder="https://staging.example.com" value={form.url} onChange={event => set({ url: event.target.value })} /></Field>
            <Field label="Kind of test"><Select value={form.workflow_mode} onChange={event => set({ workflow_mode: event.target.value })} options={[['autonomous', 'Autonomous'], ['exploratory', 'Exploratory']]} /></Field>
            <Field label="Environment"><Select value={form.environment} onChange={event => set({ environment: event.target.value, allow_production: false })} options={ENVIRONMENTS.map(name => [name, name])} /></Field>
            <Field label="Pages at most" error={shown.maxPages}><TextInput type="number" inputMode="numeric" value={form.max_pages} onChange={event => set({ max_pages: event.target.value })} /></Field>
            <Field label="Links deep" error={shown.maxDepth}><TextInput type="number" inputMode="numeric" value={form.max_depth} onChange={event => set({ max_depth: event.target.value })} /></Field>
            {form.environment === 'Production' && (
              <div className="span-2" data-invalid={shown.permission ? true : undefined}>
                <Switch tone="warn" label="Allow this production system" description="I am permitted to test this live website each time the schedule starts it." checked={form.allow_production} onChange={value => set({ allow_production: value })} />
                {shown.permission && <p className="field-error"><Icon name="alert" size={14} />{shown.permission}</p>}
              </div>
            )}
          </div>
        ) : (
          <>
            <Field label="Test request" hint="All options of a test. New Test offers this text under “Copy as JSON”."><TextArea mono rows={14} spellCheck="false" value={json} onChange={event => { setJson(event.target.value); setError('') }} /></Field>
            <Notice tone="warn" title="Do not enter a real password here">Schedules are kept in a readable file on the server, including a password in this text. Use an account that exists only for testing.</Notice>
          </>
        )}
        {error && <Notice tone="fail" title="The schedule was not created">{error}</Notice>}
      </form>
    </Dialog>
  )
}

export default function Schedules() {
  const navigate = useNavigate()
  const start = useLocation().state?.request
  const [creating, setCreating] = useState(Boolean(start))
  const { data, error, loading, reload } = useApi('/api/schedules', { interval: 60000 })
  const confirm = useConfirm()
  const toast = useToast()

  async function remove(schedule) {
    if (!await confirm({ title: 'Remove this schedule?', body: `“${schedule.name}” is not repeated any more. Results of earlier runs stay.`, action: 'Remove schedule', danger: true })) return
    try {
      await del(`/api/schedules/${encodeURIComponent(schedule.id)}`)
      toast.success('The schedule was removed.')
    } catch (problem) {
      toast.error(problem.message)
    }
    reload()
  }
  function close() {
    setCreating(false)
    // Otherwise the dialog would open again when the page is loaded again.
    if (start) navigate('/schedule', { replace: true, state: null })
  }
  const create = <Button variant="primary" icon="add" onClick={() => setCreating(true)}>New schedule</Button>

  return (
    <>
      <PageHeader title="Schedules" description="Tests that repeat on their own while this server is running. A result appears under Test Runs when the test has finished." actions={data?.length > 0 && create} />
      <Panel flush aria-label="Schedules">
        {error && !data ? <ErrorState error={error} onRetry={reload} />
          : loading ? <LoadingBlock label="Loading schedules" lines={5} />
          : data.length ? (
            <Table
              caption="Schedules"
              rows={data}
              rowKey={row => row.id}
              columns={[
                { key: 'name', label: 'Name', className: 'cell-main', render: row => <><strong>{row.name}</strong><span className="cell-note truncate">{hostOf(row.request?.url)}</span></> },
                { key: 'mode', label: 'Mode', render: row => <ModeBadge mode={row.request?.workflow_mode || 'exploratory'} /> },
                { key: 'interval', label: 'Repeats', render: row => intervalText(Number(row.every_minutes)) },
                { key: 'next', label: 'Next start', render: row => (row.enabled === false ? <span className="muted">Paused</span> : <Tooltip label={formatDateTime(row.next_run)}><span>{parseTime(row.next_run) <= new Date() ? 'In a moment' : formatRelative(row.next_run)}</span></Tooltip>) },
                { key: 'options', label: 'Permissions', render: row => <span className="tags">{row.request?.allow_mutations && <Tag icon="alert">Changes data</Tag>}{row.request?.environment === 'Production' && <Tag icon="alert">Production</Tag>}{row.request?.credentials?.username && <Tag icon="key">Test account</Tag>}{!row.request?.allow_mutations && row.request?.environment !== 'Production' && !row.request?.credentials?.username && <span className="muted">None</span>}</span> },
                { key: 'actions', label: 'Actions', hideLabel: true, align: 'right', className: 'cell-actions', render: row => <IconButton size="sm" icon="trash" label={`Remove ${row.name}`} onClick={() => remove(row)} /> },
              ]}
            />
          ) : <EmptyState icon="schedule" title="No schedules" action={create}>Repeat a test every night, or every few hours, to notice when something breaks.</EmptyState>}
      </Panel>
      {creating && <CreateDialog open start={start} onClose={close} onCreated={() => { close(); reload() }} />}
    </>
  )
}
