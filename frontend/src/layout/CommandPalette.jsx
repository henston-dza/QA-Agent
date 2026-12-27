import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { query as toQuery } from '../api/client'
import { useApi } from '../api/useApi'
import { formatRelative, nameOf } from '../lib/format'
import { RUN_STATUS } from '../lib/status'
import { useDelayed } from '../lib/useDelayed'
import { Dialog, Icon } from '../ui'
import { ALL_PAGES } from './nav'

/** Search over pages and stored runs. */
export default function CommandPalette({ open, onClose }) {
  return <Dialog open={open} onClose={onClose} className="palette" size="md">{open && <Palette onClose={onClose} />}</Dialog>
}

function Palette({ onClose }) {
  const [text, setText] = useState('')
  const [index, setIndex] = useState(0)
  const [openFirst, setOpenFirst] = useState(false)
  const navigate = useNavigate()
  const list = useRef(null)
  const search = useDelayed(text.trim())
  const runs = useApi(`/api/runs${toQuery({ q: search, sort: 'started_at', limit: 6 })}`, { paged: true, keep: true })
  const searching = search !== text.trim() || runs.stale

  const entries = useMemo(() => {
    const needle = text.trim().toLowerCase()
    // The runs still shown were found for an earlier text. Only those that also match the present one stay.
    const matches = run => !searching || `${nameOf(run)} ${run.url} ${run.run_id}`.toLowerCase().includes(needle)
    const pages = ALL_PAGES.filter(page => page.label.toLowerCase().includes(needle)).map(page => ({ id: page.to, to: page.to, icon: page.icon, title: page.label, group: 'Pages' }))
    const found = (runs.data?.items || []).filter(matches).map(run => ({
      id: run.run_id, to: `/runs/${run.run_id}`, icon: RUN_STATUS[run.status]?.icon || 'page', title: nameOf(run),
      note: `${RUN_STATUS[run.status]?.label || run.status} · ${formatRelative(run.started_at || run.created_at)}`, group: needle ? 'Test runs' : 'Recent test runs',
    }))
    return [...pages, ...found]
  }, [text, runs.data, searching])

  useEffect(() => setIndex(0), [text])
  // In braces: newer browsers return a promise here, and React would take whatever an effect returns for its clean-up function.
  useEffect(() => { list.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' }) }, [index])

  const go = entry => {
    if (!entry) return
    onClose()
    navigate(entry.to)
  }

  // Enter was pressed before the answer arrived.
  useEffect(() => {
    if (!openFirst || searching) return
    setOpenFirst(false)
    go(entries[0])
  }, [openFirst, searching, entries])

  function onKeyDown(event) {
    if (event.key === 'ArrowDown') setIndex(value => (value + 1) % Math.max(1, entries.length))
    else if (event.key === 'ArrowUp') setIndex(value => (value - 1 + entries.length) % Math.max(1, entries.length))
    else if (event.key === 'Enter') entries[index] ? go(entries[index]) : setOpenFirst(searching)
    else return
    event.preventDefault()
  }

  return (
    <div className="palette-box">
      <div className="palette-input">
        <Icon name="search" size={18} />
        <input autoFocus type="text" value={text} onChange={event => { setText(event.target.value); setOpenFirst(false) }} onKeyDown={onKeyDown} placeholder="Search pages and test runs" aria-label="Search pages and test runs" role="combobox" aria-expanded="true" aria-controls="palette-list" aria-activedescendant={entries[index] ? `palette-${index}` : undefined} autoComplete="off" spellCheck="false" />
        <span className="kbd">Esc</span>
      </div>
      <div id="palette-list" role="listbox" aria-label="Results" className="palette-list" ref={list}>
        {entries.map((entry, i) => (
          <div key={entry.id} role="presentation">
            {entry.group !== entries[i - 1]?.group && <p className="palette-group" aria-hidden="true">{entry.group}</p>}
            <div id={`palette-${i}`} role="option" aria-selected={i === index} className="palette-entry" onPointerMove={() => setIndex(i)} onClick={() => go(entry)}>
              <Icon name={entry.icon} />
              <span className="truncate">{entry.title}</span>
              {entry.note && <span className="muted xsmall push">{entry.note}</span>}
            </div>
          </div>
        ))}
        {runs.error && !searching
          ? <p className="palette-empty" role="status">The test runs could not be searched. {runs.error.message}</p>
          : !entries.length && <p className="palette-empty" role="status">{searching ? 'Searching' : `Nothing matches “${text}”.`}</p>}
      </div>
    </div>
  )
}
