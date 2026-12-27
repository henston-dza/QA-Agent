import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react'
import { IconButton } from './Button'
import Icon from './Icon'

const ToastContext = createContext(null)

/** ``const toast = useToast(); toast.success('Run deleted'); toast.error('…')`` */
export const useToast = () => useContext(ToastContext)

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([])
  const next = useRef(1)
  const dismiss = useCallback(id => setToasts(list => list.filter(toast => toast.id !== id)), [])
  const add = useCallback((tone, text) => {
    const id = next.current++
    setToasts(list => [...list.slice(-3), { id, tone, text }])
    // An error stays until it is read; everything else leaves by itself.
    if (tone !== 'error') window.setTimeout(() => dismiss(id), 5000)
  }, [dismiss])
  const value = useMemo(() => ({ success: text => add('success', text), info: text => add('info', text), error: text => add('error', text) }), [add])

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="toasts" role="region" aria-label="Notifications" aria-live="polite">
        {toasts.map(toast => (
          <div key={toast.id} className={`toast toast-${toast.tone}`} role={toast.tone === 'error' ? 'alert' : 'status'}>
            <Icon name={{ success: 'check-circle', error: 'x-circle', info: 'info' }[toast.tone]} size={18} />
            <p>{toast.text}</p>
            <IconButton label="Dismiss" icon="close" size="sm" onClick={() => dismiss(toast.id)} />
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}
