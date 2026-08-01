import { useState, useRef, useEffect } from 'react'

export default function ChatInterface({ runId }) {
  const [messages, setMessages] = useState([
    { role: 'agent', text: `Hi! I'm your QA Agent assistant. Ask me anything about run **${runId}** — findings, metrics, recommendations, or how to fix specific issues.` }
  ])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const bottomRef = useRef(null)

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const send = async () => {
    const q = input.trim()
    if (!q || loading) return
    setInput('')
    setMessages(prev => [...prev, { role: 'user', text: q }])
    setLoading(true)
    try {
      const res = await fetch(`/api/runs/${runId}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q })
      })
      const data = await res.json()
      setMessages(prev => [...prev, { role: 'agent', text: data.answer || 'No response.' }])
    } catch {
      setMessages(prev => [...prev, { role: 'agent', text: '⚠ Could not reach the QA Agent API. Make sure the server is running with FastAPI.' }])
    } finally {
      setLoading(false)
    }
  }

  const QUICK = [
    'What are the most critical findings?',
    'How can I improve the accessibility score?',
    'What security issues were found?',
    'Summarise the performance metrics',
    'Are there any CSRF vulnerabilities?',
    'What WCAG level does the app achieve?',
  ]

  return (
    <div>
      {/* Quick prompts */}
      <div style={{ display: 'flex', gap: '.5rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
        {QUICK.map(q => (
          <button
            key={q}
            className="btn btn-ghost"
            style={{ fontSize: '.8rem', padding: '.35rem .75rem' }}
            onClick={() => { setInput(q); setTimeout(send, 0) }}
          >
            {q}
          </button>
        ))}
      </div>

      <div className="chat-box">
        <div className="chat-messages" id="chat-messages">
          {messages.map((m, i) => (
            <div key={i} className={`chat-msg ${m.role}`}>
              {m.text.split('\n').map((line, j) => (
                <span key={j}>{line}{j < m.text.split('\n').length - 1 ? <br /> : null}</span>
              ))}
            </div>
          ))}
          {loading && (
            <div className="chat-msg agent" style={{ opacity: 0.6 }}>
              <span style={{ display: 'inline-block', animation: 'spin .7s linear infinite', marginRight: '.5rem' }}>⟳</span>
              Thinking…
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        <div className="chat-input-row">
          <input
            className="chat-input"
            id="chat-input"
            name="chat-input"
            type="text"
            placeholder="Ask about this run…"
            value={input}
            onChange={e => setInput(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && send()}
            disabled={loading}
          />
          <button
            className="btn btn-primary"
            id="chat-send"
            onClick={send}
            disabled={loading || !input.trim()}
            style={{ minWidth: '70px' }}
          >
            Send
          </button>
        </div>
      </div>
    </div>
  )
}
