import { BrowserRouter, Routes, Route, NavLink } from 'react-router-dom'
import { useEffect, useState } from 'react'
import Dashboard from './components/Dashboard'
import RunDetail from './components/RunDetail'
import Schedule from './components/Schedule'

const IconDashboard = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="3" width="7" height="7" rx="1.5"></rect>
    <rect x="14" y="3" width="7" height="7" rx="1.5"></rect>
    <rect x="14" y="14" width="7" height="7" rx="1.5"></rect>
    <rect x="3" y="14" width="7" height="7" rx="1.5"></rect>
  </svg>
)

const IconActivity = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
    <polyline points="14 2 14 8 20 8"></polyline>
    <line x1="16" y1="13" x2="8" y2="13"></line>
    <line x1="16" y1="17" x2="8" y2="17"></line>
    <polyline points="10 9 9 9 8 9"></polyline>
  </svg>
)

const IconSchedule = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect>
    <line x1="16" y1="2" x2="16" y2="6"></line>
    <line x1="8" y1="2" x2="8" y2="6"></line>
    <line x1="3" y1="10" x2="21" y2="10"></line>
    <rect x="8" y="14" width="3" height="3" rx="0.5"></rect>
  </svg>
)

const IconSettings = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <line x1="4" y1="21" x2="4" y2="14"></line>
    <line x1="4" y1="10" x2="4" y2="3"></line>
    <line x1="12" y1="21" x2="12" y2="12"></line>
    <line x1="12" y1="8" x2="12" y2="3"></line>
    <line x1="20" y1="21" x2="20" y2="16"></line>
    <line x1="20" y1="12" x2="20" y2="3"></line>
    <line x1="1" y1="14" x2="7" y2="14"></line>
    <line x1="9" y1="8" x2="15" y2="8"></line>
    <line x1="17" y1="16" x2="23" y2="16"></line>
  </svg>
)

function Sidebar() {
  const [isDark, setIsDark] = useState(() => {
    return localStorage.getItem('theme') !== 'light'
  })

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', isDark ? 'dark' : 'light')
    localStorage.setItem('theme', isDark ? 'dark' : 'light')
  }, [isDark])

  return (
    <aside className="sidebar">
      <div className="sidebar-logo">
        <div className="logo-icon"></div>
        <span>Wise QA</span>
      </div>

      <nav className="sidebar-nav">
        <NavLink to="/" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`} end>
          <span style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', width: '24px' }}><IconDashboard /></span> Dashboard
        </NavLink>
        <NavLink to="/activity" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
          <span style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', width: '24px' }}><IconActivity /></span> Activity
        </NavLink>
        <NavLink to="/schedule" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
          <span style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', width: '24px' }}><IconSchedule /></span> Schedule
        </NavLink>
        <NavLink to="/settings" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
          <span style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', width: '24px' }}><IconSettings /></span> Settings
        </NavLink>
      </nav>

      <div className="sidebar-footer">
        <div className="theme-toggle-container">
          <span>Light</span>
          <label className="toggle-switch">
            <input 
              type="checkbox" 
              checked={isDark} 
              onChange={() => setIsDark(!isDark)} 
            />
            <span className="toggle-slider"></span>
          </label>
          <span style={{ fontWeight: isDark ? 600 : 400 }}>Dark</span>
        </div>
      </div>
    </aside>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <div className="shell">
        <Sidebar />
        <main className="main">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/activity" element={<Dashboard showOnlyTable={true} />} />
            <Route path="/runs/:runId" element={<RunDetail />} />
            <Route path="/schedule" element={<Schedule />} />
            <Route path="/settings" element={<div style={{ padding: '2rem' }}><h2>Settings</h2><p>Configure model settings and API keys.</p></div>} />
          </Routes>
        </main>
      </div>
    </BrowserRouter>
  )
}
