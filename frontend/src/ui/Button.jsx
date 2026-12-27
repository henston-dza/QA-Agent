import { forwardRef } from 'react'
import { Link } from 'react-router'
import Icon from './Icon'
import Tooltip from './Tooltip'

export function Spinner({ size = 14 }) {
  return <span className="spinner" style={{ width: size, height: size }} aria-hidden="true" />
}

export const Button = forwardRef(function Button(
  { variant = 'secondary', size = 'md', icon, iconEnd, loading = false, to, href, className = '', disabled = false, type = 'button', children, ...rest },
  ref,
) {
  const classes = `btn btn-${variant} btn-${size} ${className}`
  const content = (
    <>
      {loading ? <Spinner /> : icon && <Icon name={icon} />}
      {children && <span>{children}</span>}
      {iconEnd && <Icon name={iconEnd} />}
    </>
  )
  if (to && !disabled) return <Link ref={ref} to={to} className={classes} {...rest}>{content}</Link>
  if (href && !disabled) return <a ref={ref} href={href} className={classes} {...rest}>{content}</a>
  return <button ref={ref} type={type} className={classes} disabled={disabled || loading} aria-busy={loading || undefined} {...rest}>{content}</button>
})

/** A button that shows only an icon. The label is required: it names the button and appears as its tooltip. */
export const IconButton = forwardRef(function IconButton({ label, icon, size = 'md', variant = 'ghost', tipSide = 'top', className = '', loading = false, ...rest }, ref) {
  return (
    <Tooltip label={label} side={tipSide}>
      <Button ref={ref} variant={variant} size={size} icon={icon} loading={loading} aria-label={label} className={`btn-icon ${className}`} {...rest} />
    </Tooltip>
  )
})
