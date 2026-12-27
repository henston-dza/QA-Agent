import { plural } from '../../lib/format'

/** Groups of controls as a tester thinks of them. The first group whose test applies takes the control. */
const LINK = ['link']
const BUTTON = ['button']
const FIELD = ['textbox', 'searchbox', 'combobox', 'listbox', 'checkbox', 'radio', 'spinbutton', 'slider', 'switch', 'textarea', 'input', 'select', 'file']

export const GROUPS = [
  { id: 'tab', label: 'Tabs', one: 'tab', icon: 'tab', test: e => e.role === 'tab' || e.purpose === 'tab' },
  { id: 'menu', label: 'Menus', one: 'menu', icon: 'list', test: e => ['menu', 'menuitem', 'menubar', 'menuitemradio', 'menuitemcheckbox'].includes(e.role) || e.purpose === 'menu' },
  { id: 'dialog', label: 'Dialog controls', one: 'dialog control', icon: 'dialog', test: e => ['dialog_open', 'dismiss'].includes(e.purpose) },
  { id: 'input', label: 'Inputs', one: 'input', icon: 'input', test: e => FIELD.includes(e.role) },
  { id: 'link', label: 'Links', one: 'link', icon: 'link', test: e => LINK.includes(e.role) },
  { id: 'button', label: 'Buttons', one: 'button', icon: 'button', test: e => BUTTON.includes(e.role) },
  { id: 'other', label: 'Other', one: 'other control', icon: 'more', test: () => true },
]

export const groupOf = element => GROUPS.find(group => group.test(element)).id

/** Every listed control of the website with the page it is on. */
export const elementsOf = site => site.pages.flatMap((page, index) => page.elements.map(element => ({ ...element, group: groupOf(element), page, key: `${index}-${element.id}` })))

export function countGroups(elements) {
  const counts = Object.fromEntries(GROUPS.map(group => [group.id, 0]))
  for (const element of elements) counts[element.group] += 1
  return counts
}

/** ``25 links, 5 buttons, 2 inputs``: the largest groups first. */
export function groupText(counts, most = GROUPS.length) {
  return GROUPS.filter(group => counts[group.id]).sort((a, b) => counts[b.id] - counts[a.id]).slice(0, most).map(group => plural(counts[group.id], group.one)).join(', ')
}

export const RISK = {
  safe: { label: 'Safe', icon: 'check', tone: 'neutral', hint: 'Looks, navigates or changes the view. HINSHO uses it freely.' },
  uncertain: { label: 'Uncertain', icon: 'question-circle', tone: 'warn', hint: 'Its effect cannot be told from the interface, so it needs permission to change data.' },
  mutating: { label: 'Changes data', icon: 'alert', tone: 'warn', hint: 'Only used when changes to test data are allowed.' },
  prohibited: { label: 'Never used', icon: 'lock', tone: 'fail', hint: 'Payment, deletion or the end of a session. HINSHO never does this by itself.' },
}
