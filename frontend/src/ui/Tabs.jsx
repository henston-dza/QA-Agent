import { useEffect, useRef } from 'react'
import Icon from './Icon'

/** ``tabs``: ``[{ id, label, icon?, count? }]``. Arrow keys, Home and End move between them. */
export function Tabs({ tabs, value, onChange, label }) {
  const list = useRef(null)

  useEffect(() => {
    const selected = list.current?.querySelector('[aria-selected="true"]')
    if (selected && list.current.scrollWidth > list.current.clientWidth) {
      list.current.scrollTo({ left: selected.offsetLeft - list.current.clientWidth / 2 + selected.offsetWidth / 2 })
    }
  }, [value])

  function onKeyDown(event) {
    const index = tabs.findIndex(tab => event.target.id === `tab-${tab.id}`)
    const next = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1 }[event.key]
    if (next === undefined) return
    event.preventDefault()
    const target = tabs[(next + tabs.length) % tabs.length]
    onChange(target.id)
    list.current.querySelector(`#tab-${target.id}`)?.focus()
  }

  // On a Mac, Safari does not focus a button that is clicked; without focus the arrow keys would have no effect.
  const select = (event, id) => { event.currentTarget.focus(); onChange(id) }

  return (
    <div className="tabs" role="tablist" aria-label={label} ref={list} onKeyDown={onKeyDown}>
      {tabs.map(tab => (
        <button key={tab.id} id={`tab-${tab.id}`} type="button" role="tab" aria-selected={value === tab.id} aria-controls={`panel-${tab.id}`} tabIndex={value === tab.id ? 0 : -1} className="tab" onClick={event => select(event, tab.id)}>
          {tab.icon && <Icon name={tab.icon} size={15} />}
          {tab.label}
          {tab.count !== undefined && <span className="tab-count num">{tab.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function TabPanel({ id, children }) {
  return <div id={`panel-${id}`} role="tabpanel" aria-labelledby={`tab-${id}`} tabIndex={-1} className="tab-panel" key={id}>{children}</div>
}
