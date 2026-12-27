import { cloneElement, useId } from 'react'
import Icon from './Icon'

/** Label, hint and error around one control. The control receives id and ARIA attributes. */
export function Field({ label, hint, error, optional = false, children, className = '' }) {
  const id = useId()
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ')
  return (
    <div className={`field ${error ? 'field-invalid' : ''} ${className}`}>
      <label className="field-label" htmlFor={id}>
        {label}
        {optional && <span className="field-optional">Optional</span>}
      </label>
      {cloneElement(children, { id, 'aria-describedby': described || undefined, 'aria-invalid': error ? true : undefined })}
      {hint && <p className="field-hint" id={`${id}-hint`}>{hint}</p>}
      {error && <p className="field-error" id={`${id}-error`}><Icon name="alert" size={14} />{error}</p>}
    </div>
  )
}

export function TextInput({ className = '', mono = false, ...rest }) {
  return <input className={`input ${mono ? 'mono' : ''} ${className}`} {...rest} />
}

export function TextArea({ className = '', mono = false, rows = 3, ...rest }) {
  return <textarea className={`input textarea ${mono ? 'mono' : ''} ${className}`} rows={rows} {...rest} />
}

/** ``options`` are ``[value, label]`` pairs. */
export function Select({ options, className = '', ...rest }) {
  return (
    <span className={`select ${className}`}>
      <select className="input" {...rest}>
        {options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <Icon name="chevron-down" size={14} />
    </span>
  )
}

export function SearchInput({ label, value, onChange, placeholder, className = '' }) {
  return (
    <span className={`search ${className}`}>
      <Icon name="search" size={15} />
      <input type="search" className="input" aria-label={label} placeholder={placeholder || label} value={value} onChange={event => onChange(event.target.value)} />
    </span>
  )
}

/** An on/off setting with its explanation; the whole row is the target. */
export function Switch({ label, description, checked, onChange, tone = '', disabled = false }) {
  const id = useId()
  return (
    <label className={`switch ${tone ? `switch-${tone}` : ''} ${disabled ? 'is-disabled' : ''}`}>
      <input type="checkbox" role="switch" checked={checked} disabled={disabled} onChange={event => onChange(event.target.checked)} aria-describedby={description ? id : undefined} />
      <span className="switch-track" aria-hidden="true" />
      <span className="switch-text">
        <span className="switch-label">{label}</span>
        {description && <span className="switch-description" id={id}>{description}</span>}
      </span>
    </label>
  )
}

/** Mutually exclusive short options. ``options`` are ``[value, label, icon?]``. */
export function Segmented({ label, value, onChange, options, className = '' }) {
  const name = useId()
  return (
    <div className={`segmented ${className}`} role="radiogroup" aria-label={label}>
      {options.map(([option, text, icon]) => (
        <label key={option} className={value === option ? 'is-active' : ''}>
          <input type="radio" name={name} value={option} checked={value === option} onChange={() => onChange(option)} />
          {icon && <Icon name={icon} size={15} />}
          <span>{text}</span>
        </label>
      ))}
    </div>
  )
}

/** Filter chips that show how many entries they stand for. ``options`` are ``[value, label, count]``. */
export function FilterChips({ label, value, onChange, options }) {
  return (
    <div className="chips" role="group" aria-label={label}>
      {options.map(([option, text, count]) => (
        <button key={option} type="button" className="chip" aria-pressed={value === option} onClick={() => onChange(option)}>
          {text}
          {count !== undefined && <span className="chip-count num">{count.toLocaleString()}</span>}
        </button>
      ))}
    </div>
  )
}
