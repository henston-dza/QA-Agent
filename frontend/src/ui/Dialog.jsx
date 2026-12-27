import { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from 'react'
import { Button, IconButton } from './Button'

/** A modal dialog. The browser keeps the focus inside, closes on Escape and returns the focus. ``data-autofocus`` marks the control that is focused first. */
export default function Dialog({ open, onClose, title, description, children, footer, size = 'md', className = '' }) {
  const ref = useRef(null)
  const id = useId()

  useEffect(() => {
    const dialog = ref.current
    if (open && !dialog.open) {
      dialog.showModal()
      dialog.querySelector('[data-autofocus]')?.focus()
    }
    if (!open && dialog.open) dialog.close()
  }, [open])

  return (
    <dialog
      ref={ref}
      className={`dialog dialog-${size} ${className}`}
      aria-labelledby={title ? `${id}-title` : undefined}
      aria-describedby={description ? `${id}-text` : undefined}
      onCancel={event => { event.preventDefault(); onClose() }}
      onClick={event => event.target === ref.current && onClose()}
    >
      {open && (
        <div className="dialog-box">
          {title && (
            <header className="dialog-head">
              <div>
                <h2 id={`${id}-title`}>{title}</h2>
                {description && <p id={`${id}-text`}>{description}</p>}
              </div>
              <IconButton label="Close" icon="close" onClick={onClose} />
            </header>
          )}
          <div className="dialog-body">{children}</div>
          {footer && <footer className="dialog-foot">{footer}</footer>}
        </div>
      )}
    </dialog>
  )
}

const ConfirmContext = createContext(null)

/** ``const confirm = useConfirm(); if (await confirm({ title, body, action, danger })) …`` */
export const useConfirm = () => useContext(ConfirmContext)

export function ConfirmProvider({ children }) {
  const [request, setRequest] = useState(null)
  const confirm = useCallback(options => new Promise(resolve => setRequest({ ...options, resolve })), [])
  const answer = value => {
    request?.resolve(value)
    setRequest(null)
  }
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Dialog
        open={request !== null}
        onClose={() => answer(false)}
        title={request?.title}
        size="sm"
        footer={
          <>
            <Button onClick={() => answer(false)} data-autofocus>{request?.dismiss || 'Cancel'}</Button>
            <Button variant={request?.danger ? 'danger' : 'primary'} onClick={() => answer(true)}>{request?.action}</Button>
          </>
        }
      >
        <p className="secondary">{request?.body}</p>
      </Dialog>
    </ConfirmContext.Provider>
  )
}
