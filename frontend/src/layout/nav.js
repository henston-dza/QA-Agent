/** The pages of the application, in the order of the work: test, understand, judge. */
export const NAV = [
  {
    id: 'start',
    items: [
      { to: '/', label: 'Overview', icon: 'overview', end: true },
      { to: '/new', label: 'New Test', icon: 'add' },
    ],
  },
  {
    id: 'testing',
    label: 'Testing',
    items: [
      { to: '/runs', label: 'Test Runs', icon: 'runs' },
      { to: '/schedule', label: 'Schedules', icon: 'schedule' },
    ],
  },
  {
    id: 'intelligence',
    label: 'Website intelligence',
    items: [
      { to: '/discovery', label: 'Website Discovery', icon: 'discovery' },
      { to: '/scenarios', label: 'Test Scenarios', icon: 'scenarios' },
      { to: '/adaptive', label: 'Adaptive Execution', icon: 'adaptive' },
    ],
  },
  {
    id: 'quality',
    label: 'Quality',
    items: [
      { to: '/bugs', label: 'Bugs', icon: 'bugs' },
      { to: '/reports', label: 'Reports', icon: 'reports' },
    ],
  },
]

export const SETTINGS = { to: '/settings', label: 'Settings', icon: 'settings' }
export const ALL_PAGES = [...NAV.flatMap(group => group.items), SETTINGS]
