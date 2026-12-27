import { BrowserRouter, Route, Routes } from 'react-router'
import { ActiveRunsProvider } from './layout/ActiveRuns'
import AppShell from './layout/AppShell'
import AccessGate from './layout/LockScreen'
import { PageProvider } from './layout/PageContext'
import { ThemeProvider } from './lib/theme'
import Adaptive from './pages/Adaptive'
import Bugs from './pages/Bugs'
import Discovery from './pages/Discovery'
import NewTest from './pages/NewTest'
import NotFound from './pages/NotFound'
import Overview from './pages/Overview'
import Reports from './pages/Reports'
import RunDetail from './pages/RunDetail'
import Scenarios from './pages/Scenarios'
import Schedules from './pages/Schedules'
import Settings from './pages/Settings'
import TestRuns from './pages/TestRuns'
import { ConfirmProvider, ToastProvider } from './ui'

export default function App() {
  return (
    <BrowserRouter>
      <ThemeProvider>
        <ToastProvider>
          <ConfirmProvider>
            <AccessGate>
              <ActiveRunsProvider>
                <PageProvider>
                  <AppShell>
                    <Routes>
                      <Route path="/" element={<Overview />} />
                      <Route path="/new" element={<NewTest />} />
                      <Route path="/runs" element={<TestRuns />} />
                      <Route path="/runs/:runId" element={<RunDetail />} />
                      <Route path="/schedule" element={<Schedules />} />
                      <Route path="/discovery" element={<Discovery />} />
                      <Route path="/scenarios" element={<Scenarios />} />
                      <Route path="/adaptive" element={<Adaptive />} />
                      <Route path="/bugs" element={<Bugs />} />
                      <Route path="/reports" element={<Reports />} />
                      <Route path="/settings" element={<Settings />} />
                      {/* The address of the list of runs before HINSHO; bookmarks keep working. */}
                      <Route path="/activity" element={<TestRuns />} />
                      <Route path="*" element={<NotFound />} />
                    </Routes>
                  </AppShell>
                </PageProvider>
              </ActiveRunsProvider>
            </AccessGate>
          </ConfirmProvider>
        </ToastProvider>
      </ThemeProvider>
    </BrowserRouter>
  )
}
