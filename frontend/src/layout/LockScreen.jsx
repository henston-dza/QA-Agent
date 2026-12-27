import { useEffect, useState } from 'react'
import { get, LOCKED_EVENT, setApiKey } from '../api/client'
import { Logo, TAGLINE } from '../brand/Logo'
import { Button, Field, TextInput } from '../ui'

/** Shown when the server is protected with ``QA_API_KEY`` and the dashboard has no valid key yet. */
export default function AccessGate({ children }) {
  const [locked, setLocked] = useState(false)
  const [session, setSession] = useState(0)

  useEffect(() => {
    const lock = () => setLocked(true)
    window.addEventListener(LOCKED_EVENT, lock)
    return () => window.removeEventListener(LOCKED_EVENT, lock)
  }, [])

  if (locked) return <LockScreen onUnlock={() => { setSession(value => value + 1); setLocked(false) }} />
  return <div key={session} className="gate">{children}</div>
}

function LockScreen({ onUnlock }) {
  const [key, setKey] = useState('')
  const [error, setError] = useState('')
  const [checking, setChecking] = useState(false)

  useEffect(() => {
    document.title = 'Access key · HINSHO'
  }, [])

  async function submit(event) {
    event.preventDefault()
    setChecking(true)
    setError('')
    setApiKey(key.trim())
    try {
      await get('/api/active-runs')
      onUnlock()
    } catch (problem) {
      setApiKey('')
      setError(problem.status === 401 ? 'This key is not accepted. Check it for typing errors.' : problem.message)
      setChecking(false)
    }
  }

  return (
    <main className="lock">
      <form className="lock-box" onSubmit={submit}>
        <Logo height={30} />
        <div>
          <h1>Access key required</h1>
          <p className="secondary">This server is protected. Enter the key that its operator set as <code>QA_API_KEY</code>.</p>
        </div>
        <Field label="Access key" error={error}>
          <TextInput type="password" autoComplete="off" autoFocus required value={key} onChange={event => setKey(event.target.value)} />
        </Field>
        <Button type="submit" variant="primary" size="lg" loading={checking} disabled={!key.trim()}>Continue</Button>
        <p className="muted small">The key stays in this browser tab and is forgotten when you close it.</p>
      </form>
      <p className="lock-tagline">{TAGLINE}</p>
    </main>
  )
}
