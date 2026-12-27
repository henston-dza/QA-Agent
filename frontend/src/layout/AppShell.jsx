import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, useLocation } from 'react-router'
import { useApi } from '../api/useApi'
import { Logo, Mark, PRODUCT_NAME } from '../brand/Logo'
import { useMedia, useStored } from '../lib/storage'
import { useTheme } from '../lib/theme'
import { Button, Icon, IconButton, Tooltip } from '../ui'
import { ActiveRunsButton } from './ActiveRuns'
import CommandPalette from './CommandPalette'
import { NAV, SETTINGS } from './nav'
import PageBoundary from './PageBoundary'
import { useCrumbs } from './PageContext'

const IS_MAC = /Mac|iPhone|iPad/.test(window.navigator.platform)

function NavItem({ item, rail }) {
  return (
    <Tooltip label={item.label} side="right" disabled={!rail}>
      <NavLink to={item.to} end={item.end} className="nav-item" aria-label={rail ? item.label : undefined}>
        <Icon name={item.icon} size={18} />
        <span className="nav-label">{item.label}</span>
      </NavLink>
    </Tooltip>
  )
}

function Navigation({ rail = false }) {
  return (
    <nav className="nav" aria-label="Main">
      {NAV.map(group => (
        <div key={group.id} className="nav-group">
          {group.label && <p className="nav-heading">{group.label}</p>}
          {group.items.map(item => <NavItem key={item.to} item={item} rail={rail} />)}
        </div>
      ))}
      <div className="nav-group nav-end">
        <NavItem item={SETTINGS} rail={rail} />
      </div>
    </nav>
  )
}

function ServerState() {
  const { data, error } = useApi('/api/health', { interval: 30000 })
  const label = error ? 'Server not reachable' : data ? `Version ${data.version}` : 'Connecting'
  return (
    <p className="server-state" role="status">
      <span className={`state-dot ${error ? 'is-down' : data ? 'is-up' : ''}`} aria-hidden="true" />
      <span>{label}</span>
    </p>
  )
}

function Sidebar({ collapsed, onToggle }) {
  return (
    <aside className="sidebar" data-collapsed={collapsed || undefined}>
      <div className="sidebar-brand">
        <Link to="/" aria-label={`${PRODUCT_NAME} – Overview`}>
          {collapsed ? <Mark size={30} /> : <Logo height={21} />}
        </Link>
      </div>
      <Navigation rail={collapsed} />
      <div className="sidebar-foot">
        {!collapsed && <ServerState />}
        <IconButton label={collapsed ? 'Expand navigation' : 'Collapse navigation'} icon="sidebar" size="sm" tipSide="right" onClick={onToggle} aria-expanded={!collapsed} />
      </div>
    </aside>
  )
}

/** Navigation on small screens. */
function Drawer({ open, onClose }) {
  const ref = useRef(null)
  useEffect(() => {
    const dialog = ref.current
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
  }, [open])
  return (
    <dialog ref={ref} className="drawer" aria-label="Navigation" onCancel={event => { event.preventDefault(); onClose() }} onClick={event => event.target === ref.current && onClose()}>
      {open && (
        <div className="drawer-box">
          <div className="drawer-head">
            <Logo height={21} />
            <IconButton label="Close navigation" icon="close" onClick={onClose} />
          </div>
          <Navigation />
          <ServerState />
        </div>
      )}
    </dialog>
  )
}

const BOTTOM = [
  { to: '/', label: 'Overview', icon: 'overview', end: true },
  { to: '/runs', label: 'Runs', icon: 'runs' },
  { to: '/new', label: 'New Test', icon: 'add' },
  { to: '/bugs', label: 'Bugs', icon: 'bugs' },
]

function BottomBar({ onMore }) {
  return (
    <nav className="bottombar" aria-label="Quick access">
      {BOTTOM.map(item => (
        <NavLink key={item.to} to={item.to} end={item.end}>
          <Icon name={item.icon} size={20} />
          {item.label}
        </NavLink>
      ))}
      <button type="button" onClick={onMore}>
        <Icon name="menu" size={20} />
        More
      </button>
    </nav>
  )
}

function Topbar({ onSearch }) {
  const { pathname } = useLocation()
  const area = NAV.find(group => group.label && group.items.some(item => pathname === item.to || pathname.startsWith(`${item.to}/`)))
  const crumbs = [...(area ? [[area.label, '']] : []), ...useCrumbs()]
  const { theme, toggle } = useTheme()
  return (
    <header className="topbar">
      <Link to="/" className="topbar-mark" aria-label={`${PRODUCT_NAME} – Overview`}><Logo height={20} /></Link>
      <nav className="crumbs" aria-label="Breadcrumbs">
        <ol>
          {crumbs.map(([label, to], index) => (
            <li key={`${label}-${index}`} className="truncate">
              {to ? <Link to={to}>{label}</Link> : <span aria-current={index === crumbs.length - 1 ? 'page' : undefined}>{label}</span>}
            </li>
          ))}
        </ol>
      </nav>
      <div className="topbar-tools">
        <button type="button" className="search-button" onClick={onSearch} aria-label="Search pages and test runs" aria-keyshortcuts={IS_MAC ? 'Meta+K' : 'Control+K'}>
          <Icon name="search" size={15} />
          <span>Search</span>
          <kbd className="kbd">{IS_MAC ? '⌘' : 'Ctrl'} K</kbd>
        </button>
        <ActiveRunsButton />
        <IconButton label={theme === 'light' ? 'Use dark theme' : 'Use light theme'} icon={theme === 'light' ? 'moon' : 'sun'} tipSide="bottom" onClick={toggle} />
        <Button to="/new" variant="primary" icon="add" className="topbar-new">New Test</Button>
      </div>
    </header>
  )
}

export default function AppShell({ children }) {
  const { pathname } = useLocation()
  // Follows the width of the window until the person decides.
  const [choice, setChoice] = useStored('hinsho.sidebarCollapsed', null)
  const narrow = useMedia('(max-width: 1100px)')
  const collapsed = choice ?? narrow
  const [drawer, setDrawer] = useState(false)
  const [palette, setPalette] = useState(false)
  const main = useRef(null)
  const first = useRef(true)

  useEffect(() => {
    const onKey = event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setPalette(open => !open)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // After a change of page, reading and tabbing continue at its beginning.
  useEffect(() => {
    setDrawer(false)
    if (first.current) {
      first.current = false
      return
    }
    window.scrollTo(0, 0)
    main.current?.focus({ preventScroll: true })
  }, [pathname])

  return (
    <div className="shell" data-collapsed={collapsed || undefined}>
      <a className="skip-link" href="#main">Skip to content</a>
      <Sidebar collapsed={collapsed} onToggle={() => setChoice(!collapsed)} />
      <div className="workspace">
        <Topbar onSearch={() => setPalette(true)} />
        <main id="main" className="content" ref={main} tabIndex={-1}>
          <div className="page" key={pathname}><PageBoundary>{children}</PageBoundary></div>
        </main>
      </div>
      <BottomBar onMore={() => setDrawer(true)} />
      <Drawer open={drawer} onClose={() => setDrawer(false)} />
      <CommandPalette open={palette} onClose={() => setPalette(false)} />
    </div>
  )
}
