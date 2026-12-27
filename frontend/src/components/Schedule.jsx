import { useEffect, useState } from 'react'

export default function Schedule() {
  const [schedules, setSchedules] = useState([])
  const [name, setName] = useState('Nightly QA')
  const [minutes, setMinutes] = useState(1440)
  const [request, setRequest] = useState('{\n  "url": "",\n  "application_name": "Scheduled QA Run",\n  "environment": "QA"\n}')
  const [message, setMessage] = useState('')
  const load = async () => {
    try { const response = await fetch('/api/schedules'); setSchedules(await response.json()) }
    catch { setMessage('Unable to load schedules. Check the QA API key and server.') }
  }
  useEffect(() => { load() }, [])
  const create = async event => {
    event.preventDefault()
    try {
      const response = await fetch('/api/schedules', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, every_minutes: Number(minutes), request: JSON.parse(request) }) })
      if (!response.ok) throw new Error(await response.text())
      setMessage('Schedule created.'); await load()
    } catch (error) { setMessage(`Unable to create schedule: ${error.message}`) }
  }
  const remove = async id => { await fetch(`/api/schedules/${id}`, { method: 'DELETE' }); await load() }
  return <section className="request-panel">
    <div className="request-panel__copy"><div className="section-kicker">Automation</div><h2>Scheduled QA runs</h2><p>Schedules execute only the explicit request JSON you approve. Minimum interval: five minutes.</p>{message && <div className="status-message">{message}</div>}</div>
    <form className="request-form" onSubmit={create}>
      <label className="form-field"><span>Name</span><input value={name} onChange={e => setName(e.target.value)} required /></label>
      <label className="form-field"><span>Every minutes</span><input type="number" min="5" value={minutes} onChange={e => setMinutes(e.target.value)} required /></label>
      <label className="form-field form-field--wide"><span>Approved request JSON</span><textarea rows="8" value={request} onChange={e => setRequest(e.target.value)} required /></label>
      <button className="btn btn-primary">Create schedule</button>
      {schedules.map(item => <div key={item.id} className="status-message">{item.name} — every {item.every_minutes} min <button className="btn btn-ghost" type="button" onClick={() => remove(item.id)}>Remove</button></div>)}
    </form>
  </section>
}
