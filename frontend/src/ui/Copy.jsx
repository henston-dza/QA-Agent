import { useState } from 'react'
import { Button, IconButton } from './Button'
import { useToast } from './Toast'

export function CopyButton({ text, label = 'Copy', iconOnly = true, size = 'sm' }) {
  const [copied, setCopied] = useState(false)
  const toast = useToast()
  async function copy() {
    try {
      await navigator.clipboard.writeText(typeof text === 'function' ? text() : text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      toast.error('The browser did not allow copying. Select the text and copy it yourself.')
    }
  }
  const props = { size, icon: copied ? 'check' : 'copy', onClick: copy }
  return iconOnly ? <IconButton label={copied ? 'Copied' : label} {...props} /> : <Button {...props}>{copied ? 'Copied' : label}</Button>
}
