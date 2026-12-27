import { useEffect, useRef, useState } from 'react'
import { post } from '../../api/client'
import { useApi } from '../../api/useApi'
import { Mark } from '../../brand/Logo'
import { Button, Icon, Spinner } from '../../ui'
import { runPath } from './useRun'

const SUGGESTIONS = [
  'What are the most critical findings?',
  'How can I improve the accessibility score?',
  'What security issues were found?',
  'Summarise the performance metrics',
  'Are there any CSRF vulnerabilities?',
  'What WCAG level does the app achieve?',
]

/** Questions about one run, answered by the server from the stored result. */
export default function Questions({ runId }) {
  const [messages, setMessages] = useState([])
  const [text, setText] = useState('')
  const [waiting, setWaiting] = useState(false)
  const { data: system } = useApi('/api/system')
  const end = useRef(null)

  useEffect(() => {
    if (messages.length) end.current?.scrollIntoView({ block: 'nearest' })
  }, [messages, waiting])

  async function ask(question) {
    const trimmed = question.trim()
    if (!trimmed || waiting) return
    setText('')
    setMessages(list => [...list, { from: 'person', text: trimmed }])
    setWaiting(true)
    try {
      const { answer } = await post(`${runPath(runId)}/chat`, { question: trimmed })
      setMessages(list => [...list, { from: 'hinsho', text: answer || 'There is no answer to this question in the result.' }])
    } catch (error) {
      setMessages(list => [...list, { from: 'error', text: error.message }])
    } finally {
      setWaiting(false)
    }
  }

  return (
    <div className="questions">
      <div className="questions-log" role="log" aria-label="Questions and answers">
        {!messages.length && (
          <div className="questions-start">
            <Mark size={34} />
            <p className="empty-title">Ask about this run</p>
            <p className="secondary">
              Answers come from the stored result{system?.reasoning ? (system.reasoning.mode === 'model' ? ' and the model that is configured on the server.' : ' and are found by rules, without a language model.') : '.'}
            </p>
          </div>
        )}
        {messages.map((message, i) => (
          <div key={i} className={`message message-${message.from}`}>
            {message.from !== 'person' && <span className="message-mark" aria-hidden="true">{message.from === 'error' ? <Icon name="alert" size={16} /> : <Mark size={18} />}</span>}
            <p><span className="sr-only">{message.from === 'person' ? 'You: ' : 'Answer: '}</span>{message.text}</p>
          </div>
        ))}
        {waiting && <p className="message-wait muted"><Spinner size={14} /> Looking through the result</p>}
        <div ref={end} />
      </div>
      <div className="questions-ideas">
        {SUGGESTIONS.map(question => <button key={question} type="button" className="chip" disabled={waiting} onClick={() => ask(question)}>{question}</button>)}
      </div>
      <form className="questions-form" onSubmit={event => { event.preventDefault(); ask(text) }}>
        <input className="input" value={text} onChange={event => setText(event.target.value)} aria-label="Your question" placeholder="Ask about defects, performance or accessibility" />
        <Button type="submit" variant="primary" icon="chat" disabled={!text.trim() || waiting}>Ask</Button>
      </form>
    </div>
  )
}
