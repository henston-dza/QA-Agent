# HINSHO: Branding and Premium UI/UX Report

**Product:** HINSHO – Autonomous AI Software Testing Platform (technical name `qa_agent`, version 0.3.0)
**Date:** 23 December 2026
**Scope:** identity, web interface, reports, and the connection of both to the existing engine. Nothing was staged, committed, tagged or published.

Status words used in this report:

- **IMPLEMENTED AND VERIFIED** – built, and shown to work by an automated test or by a measurement in a real browser.
- **IMPLEMENTED BUT NOT FULLY VERIFIED** – built, but one part could not be checked here. The part is named.
- **PARTIALLY IMPLEMENTED** – some of what was asked for is missing. The missing part is named.
- **NOT IMPLEMENTED** – deliberately left out. The reason is given.

---

## 1. Executive summary

The web interface was replaced as a whole, not restyled: a new application shell, ten screens plus the page of a single run in two forms (live and finished), a design system of 40 components and 8 chart parts, and a new identity that also covers the reports, notifications, command line, API description and documents.

What changed for a person who uses the product:

- **One place to see the state of everything.** The overview shows runs, success rate, defects, coverage, durations and trends for a chosen period, all calculated from the stored runs.
- **A running test can be followed.** Stage, page, scenario, step, results and recoveries come from the engine while it works. The exploratory mode now reports its current page as well.
- **Defects are not mixed up.** Confirmed defects, suspected defects, unverified findings and inconclusive observations have their own words, icons and filters everywhere.
- **Recovery is told truthfully.** Successful, unsuccessful, refused for safety and not attempted are four different results.
- **It works on a phone**, with its own navigation and with tables that turn into records.

The Universal Website Adaptability engine, the tables of the database, all existing API routes and all export formats keep their function. The only changes in behaviour are the corrections in section 9.4. No dependency was added.

**About the old name.** The assignment names the old identity "Nexora". This name does not exist anywhere in the product; it occurs only in earlier audit documents that state its absence. The names that were visible before, "QA Agent", "Autonomous QA" and "Autonomous AI Software Testing Agent", were replaced.

**Faults found on the way.** While connecting the interface, several faults of the existing server code came to light, two of them serious. They are corrected and covered by tests; see section 9.4.

---

## 2. HINSHO brand identity

| Part | Decision |
| :--- | :--- |
| Name | HINSHO |
| Description | Autonomous AI Software Testing Platform |
| Tagline | Autonomous Intelligence. Adaptive Testing. |
| Symbol | Two offset pillars joined by a rising, stepped path: together an H. The left pillar stands for the state before a test, the right one for the state that was reached and checked, the path for the workflow between them. |
| Lettering | Drawn for this name with the same stroke width and the same cut corners as the symbol. It is geometry, not a font, so it looks the same everywhere. |
| Accent | One teal (`#5fd0d8` on dark, `#0a6c7b` on light). Red, amber and green are never used as brand colours because they carry results. |
| Surfaces | Near-black neutrals in the dark theme, which is the primary one; cool white and grey in the light theme. |
| Language | Short sentences, plain words, no exaggeration. A button says what it does; an error says what happened and what helps. |

A remark without influence on the design: HINSHO reads like the Japanese 品証 (*hinshō*), the usual short form of "quality assurance".

**The pillar as a theme.** The shape of the symbol returns where the product shows results: every run has a row of pillars, one for each scenario, coloured by its outcome. The same picture appears on the overview, in the live view, on the page of a run, in the HTML report and in the PDF. It makes a run recognisable at a glance and is a chart at the same time, with a text alternative.

Status: **IMPLEMENTED AND VERIFIED**

---

## 3. Branding changes

| Place | Change | Status |
| :--- | :--- | :--- |
| Application logo, sidebar, header on small screens | HINSHO logo; the symbol alone when the sidebar is collapsed | IMPLEMENTED AND VERIFIED |
| Browser title and icon | "Overview · HINSHO" and so on for each screen; SVG and ICO icon, icon for home screens | IMPLEMENTED AND VERIFIED |
| Loading screen | Symbol with name, shown before the application has loaded, in the chosen theme | IMPLEMENTED AND VERIFIED |
| Sign-in | The product has no user accounts. The screen that asks for the access key of a protected server carries the identity | IMPLEMENTED AND VERIFIED |
| Messages in the interface | Notifications, errors, confirmations and empty states were rewritten in one voice | IMPLEMENTED AND VERIFIED |
| HTML report | New page with logo, contents, results and evidence; light and dark; made for printing as well | IMPLEMENTED AND VERIFIED |
| PDF | New document with header, footer, figures and tables | IMPLEMENTED AND VERIFIED |
| Excel, Allure | Title and creator; heading row in the colours of the product | IMPLEMENTED AND VERIFIED |
| Slack, Teams, webhook, e-mail | Product name; the e-mail has a new layout | IMPLEMENTED BUT NOT FULLY VERIFIED: content and escaping are tested, nothing was sent to a real service |
| Command line and API | `qa-agent --help`, start messages of the server, title and summary of the OpenAPI description | IMPLEMENTED AND VERIFIED |
| README, architecture, notices, comments in the example settings | Product name, logo, description of the new interface | IMPLEMENTED AND VERIFIED |

**Kept on purpose**, so that existing installations go on working: the package `qa_agent`, the command `qa-agent`, the package names in `pyproject.toml` and `package.json`, all `QA_*` variables, API routes, database, container and service names, the user agent `Autonomous-QA-Agent/1.0`, and the keys of the JSON, JUnit, CSV and webhook formats.

**Old names that remain, outside the product:** the pipeline files `.github/workflows/*.yml`, `.gitlab-ci.yml` and `Jenkinsfile` (deployment configuration was not to be touched without need), `PROBLEM_STATEMENT_TEXT.txt`, the path of the folder in the README, the content of test pages, and earlier reports in `docs/`, which describe the state of their time. Four scripts in `scratch/` look for the old heading and are outdated: `test_phase_7_3_8_1_acceptance.py`, `verify_fresh_source_install.py`, `verify_phase_7_3_8_2_system.py`, `verify_phase_7_3_10_docker_audit.py`.

`tests/test_branding.py` follows the imports of the application and fails when one of the old names appears in a loaded module, the package, the start page, the documents or a generated report.

---

## 4. Logo and asset details

One file holds the geometry and the colours: `qa_agent/core/brand.py`. `scripts/generate_brand_assets.py` writes the files from it, and a test compares them with the component of the interface, so the versions cannot drift apart.

| File in `frontend/public/` | Use |
| :--- | :--- |
| `brand/hinsho-logo-on-dark.svg`, `brand/hinsho-logo-on-light.svg` | Primary logo for dark and light backgrounds |
| `brand/hinsho-mark-on-dark.svg`, `brand/hinsho-mark-on-light.svg` | Symbol alone |
| `brand/hinsho-icon.svg`, `brand/hinsho-icon-512.png` | Symbol on its tile, for app lists and profiles |
| `favicon.svg`, `favicon.ico` (16, 32, 48) | Browser tab. A simplified drawing with heavier strokes keeps the symbol clear at 16 pixels |
| `apple-touch-icon.png` (180) | Home screen of a phone |

Status: **IMPLEMENTED AND VERIFIED** (geometry, sizes and references are tested; looked at in the sizes 16 to 512)

---

## 5. Design system

**Tokens** (`frontend/src/styles/tokens.css`): 7 text sizes, 3 weights (400, 500, 600), 9 distances from 4 to 56 pixels, 5 radii, 3 control heights, 3 levels of shadow, 2 durations, and the colours of both themes. Every colour and every weight in the components comes from these names, and so do 83 of 90 text sizes; the others belong to small screens and chart marks. Distances between parts follow the scale, while the inner dimensions of small components, such as the padding of a button, are set in the component.

**Colour.** Three groups that never mix: neutrals for structure, the accent for interaction, status colours for results. A status always has an icon and a word as well.

| Check | Dark | Light |
| :--- | :--- | :--- |
| Text on every surface, at least 4.5:1 | lowest 5.01 | lowest 4.86 |
| Text on tinted surfaces, at least 4.5:1 | lowest 4.56 | lowest 4.51 |
| Bars, dots and icons, at least 3:1 | lowest 3.29 | lowest 3.04 |
| Borders of input fields, at least 3:1 | lowest 3.20 | lowest 3.24 |
| Status colours with colour blindness (ΔE ≥ 8) | 9.0 | 8.3 |

The values were calculated for all combinations of the tokens; the last line comes from the palette check for deuteranopia and protanopia.

**Layout.** Related figures share one surface that is divided by fine lines ("board") instead of standing in separate cards. This keeps dense information calm and avoids the look of a generic admin template.

**Motion.** 120 and 180 milliseconds for a change of state; a bar takes up to half a second to reach a new value. Only the signs for loading and for a running test move continuously. With reduced motion in the system settings, all animation is off.

**Charts.** Hand-written SVG without a library: stacked columns, lines with area, bar lists, meters, the pillars. One axis, thin grid lines, direct labels where they help, a tooltip that also follows the arrow keys, and a table with the same values for every chart.

Status: **IMPLEMENTED AND VERIFIED**

---

## 6. Screens redesigned

| Screen | Address | What it shows and does | Source | Status |
| :--- | :--- | :--- | :--- | :--- |
| Overview | `/` | Test runs, success rate, completed, failed, confirmed and suspected defects, findings, websites, coverage, recoveries, accessibility; execution history, severities, durations, activity per website, recent runs. Periods 30 days, 90 days, all time, with the change against the period before | `/api/insights`, `/api/runs` | IMPLEMENTED AND VERIFIED |
| New Test | `/new` | Address, kind of test with the difference explained, scope, priorities, test account, checks, permissions. A summary says in plain words what the run will do and what it will never do, and changes with each option. Warnings for production and for permission to change data | `/api/system`, `POST /api/runs/start` | IMPLEMENTED AND VERIFIED |
| Test in progress | `/runs/{id}` | Stages with their real durations, current scenario, step, page and activity, results as pillars, recoveries, evidence files, event log; stop with confirmation | `/api/runs/{id}/progress`, `/cancel` | IMPLEMENTED AND VERIFIED |
| Result of a run | `/runs/{id}` | Autonomous: overview, pages and capabilities, scenarios, defects, recovery, screenshots, accessibility, questions. Exploratory: overview, findings, test cases, coverage, screenshots, structure, accessibility, questions. Report, nine downloads, repeat, delete | `/api/runs/{id}` and its parts | IMPLEMENTED AND VERIFIED |
| Test Runs | `/runs` | All runs with search, filters by status, mode and website, sorting, pages | `/api/runs` | IMPLEMENTED AND VERIFIED |
| Schedules | `/schedule` | Repeated tests: create, see, remove | `/api/schedules` | IMPLEMENTED AND VERIFIED |
| Website Discovery | `/discovery` | Pages with type and evidence, elements by kind, forms, capabilities, map of the links | stored result of the run | IMPLEMENTED AND VERIFIED |
| Test Scenarios | `/scenarios` | Scenarios with category, outcome and reason; workflow with steps, dependencies, side branches, checks and evidence | stored result of the run | IMPLEMENTED AND VERIFIED |
| Adaptive Execution | `/adaptive` | Each failed step: what failed, why, whether a retry was safe, chosen strategy, outcome; success of each strategy; history of the orchestrator | stored result, `/api/workflows/…/orchestration`, `/revisions` | IMPLEMENTED AND VERIFIED |
| Bugs | `/bugs` | Defects and findings of all runs, first and last seen, still there or gone; filters by certainty, severity, website and state; detail with steps, expected, actual and evidence | `/api/defects` | IMPLEMENTED AND VERIFIED |
| Reports | `/reports` | Summary of a run, comparison with the previous run of the same website, all exports | `/api/runs/{id}/comparison`, report routes | IMPLEMENTED AND VERIFIED |
| Settings | `/settings` | Theme, starting values for new tests, access key, setup of the server (read only), delete all runs | `/api/system`, browser storage | IMPLEMENTED AND VERIFIED |
| Access key | any | Shown when the server is protected and the key is missing | `/api/active-runs` | IMPLEMENTED AND VERIFIED |

**The shell** has a sidebar with groups that can be collapsed, a header with breadcrumbs, search over pages and runs (`Ctrl K`), theme switch, an indicator for running tests, and the main action.

**Left out because the backend has nothing behind it:**

| Asked for | Status | Reason |
| :--- | :--- | :--- |
| User profile | NOT IMPLEMENTED | There are no user accounts. Settings shows whether an access key is in use, and can lock the tab |
| List of notifications | PARTIALLY IMPLEMENTED | The server stores none. The indicator shows running tests on every screen, and a message appears when one ends |
| Stages "Analysing pages" and "Discovering capabilities" | PARTIALLY IMPLEMENTED | The engine does both while it explores and reports no separate stages. Pages and capabilities are counted live instead. "Analysing failure" and "Attempting recovery" appear as activity while scenarios are carried out |
| Settings for execution on the server | PARTIALLY IMPLEMENTED | Limits and security settings come from environment variables. They are shown, and cannot be changed from the browser on purpose |

---

## 7. New reusable components

- **Controls and layout** (`frontend/src/ui/`): Button, IconButton, Spinner, Field, TextInput, TextArea, Select, SearchInput, Segmented, FilterChips, Switch, Menu, Tabs, TabPanel, Dialog, confirmation dialog, Tooltip, Toast, Panel, KeyValue, Stat, Table, Pagination, Entry, CopyButton, PageLink, Icon (one set, drawn for this product).
- **States:** EmptyState, ErrorState with "Try again", LoadingBlock, Skeleton, Notice.
- **Meaning:** Badge, Tag, RunStatus, ModeBadge, OutcomeBadge, ClassificationBadge, RecoveryBadge, Severity. All words, icons and tones of the backend states are in one file, `lib/status.js`.
- **Charts** (`frontend/src/charts/`): ChartFrame with legend and table view, StackedColumns, LineChart, BarList, Meter, OutcomeBar, Pillars.
- **Shell** (`frontend/src/layout/`): AppShell, CommandPalette, ActiveRuns, access screen, PageBoundary (an error on one page does not take the application down).
- **Data** (`frontend/src/api/`): one client with access key and readable errors, and one hook for loading, refreshing, repeating and following.

Status: **IMPLEMENTED AND VERIFIED**

---

## 8. Responsive improvements

| Width | Behaviour |
| :--- | :--- |
| above 1100 px | Sidebar open, can be collapsed; two- and three-column layouts |
| 761 to 1100 px | Sidebar as a narrow rail with tooltips; layouts lose columns before they become tight |
| up to 760 px | Bar at the bottom with the four main screens and a drawer for the rest; dialogs use the full width; larger touch targets |

- Tables decide by their **own** width, not by that of the window, when they turn into records with labels.
- Charts reduce the number of their labels instead of shrinking the text.
- The live view puts what happens now first and the log last.
- A number and its unit never end up on two lines.

**Accessibility.** One main heading per screen, a link to skip the navigation, visible focus, full use by keyboard, names for all controls, dialogs that keep the focus and give it back, status messages for screen readers, and support for reduced motion. In the high-contrast mode of the system, what is chosen gets the selection colour of the system, and marks whose colour has a meaning keep it.

| Part | Status |
| :--- | :--- |
| Layouts from 320 to 2560 pixels | IMPLEMENTED AND VERIFIED: measured at 29 widths, see section 16 |
| Use on a real phone | IMPLEMENTED BUT NOT FULLY VERIFIED: touch and screen size were emulated in the browser, no device was available |
| Keyboard, contrast, reduced motion, high-contrast mode | IMPLEMENTED AND VERIFIED |
| Screen readers | IMPLEMENTED BUT NOT FULLY VERIFIED: names, roles and messages are tested, no screen reader was used |

---

## 9. Backend integrations

### 9.1 New endpoints

All of them only read, use the existing tables, and need the access key when one is set. They were necessary because the old routes delivered single runs only: trends, defects across runs and filters would otherwise have meant loading every stored run into the browser.

| Endpoint | Purpose |
| :--- | :--- |
| `GET /api/insights?days=` | Totals, trends, severities, websites of a period |
| `GET /api/defects` | Defects across all runs |
| `GET /api/runs/{id}/comparison` | New, remaining and gone findings compared with the previous run |
| `GET /api/system` | Version, limits and setup, without secrets |

`GET /api/runs` accepts `limit`, `offset`, `q`, `status`, `mode`, `site`, `sort` and `order`. Without `limit` it answers as before.

### 9.2 Live progress

`GET /api/runs/{id}/progress` got additional fields: application name, current page, scenario, step and activity, all scenarios with their outcome, capabilities, number of evidence files, durations of the stages, and a log of recoveries. The engine calls small reporting hooks; its decisions are not affected.

### 9.3 What the interface never does

It shows no number that was not delivered. A missing value is a dash or a word, never a zero, and when a request fails, the screen says so instead of showing figures. A failure in a running test is called a possible defect, because the engine decides only after repeating it.

### 9.4 Faults that were found and corrected

| Fault, present before this work | Effect | Now |
| :--- | :--- | :--- |
| `DELETE /api/runs/{id}` accepted `..` in encoded form | **A request could have deleted the parent of the results folder, on Windows any folder** | Only valid run numbers are accepted, and only a direct subfolder of the results folder can be removed |
| `DELETE /api/runs` ignored `QA_OUTPUT_DIR` and emptied every subfolder of `./artifacts` | **Other folders, for example visual baselines, would have been lost** | Only folders of stored runs are removed. Baselines, schedules and running tests stay |
| Exploratory runs sent some forms and pressed buttons without permission, on production systems too | Data on the tested website could have been changed | The same rule as for all other tests applies: allowed on local test systems, elsewhere only with permission. A note in the result says that checks were skipped |
| On a new installation the scheduler ended at the start, and saving a schedule failed | Scheduled tests never ran until a restart | Works from the beginning |
| "Stop" during the exploration of an exploratory run took effect only after all pages | Long wait | Takes effect after the current page |
| The comparison with the previous run used the latest run of any website | Wrong statement in the report | Same website, same mode |
| Text of a tested website could make the JUnit file invalid, and reached e-mails without escaping | Broken import, foreign content in e-mails | Cleaned and escaped |
| E-mail, Slack and Teams failed for runs without an accessibility score | No message | "N/A" |

---

## 10. Existing functionality preserved

| Function | Evidence | Status |
| :--- | :--- | :--- |
| Autonomous testing, exploration, capabilities, scenarios, workflows, recovery, classification, evidence | existing test suites of the engine, unchanged | IMPLEMENTED AND VERIFIED |
| Exploratory testing | existing test suites; real runs from the interface | IMPLEMENTED AND VERIFIED |
| Background runs, progress, cancellation | `test_background_runs_api.py`, `test_run_progress.py` | IMPLEMENTED AND VERIFIED |
| Reports and exports: HTML, PDF, Excel, JSON, JUnit, CSV (3), Allure | all nine downloads for both kinds of run in the browser; `test_reports.py` | IMPLEMENTED AND VERIFIED |
| Access key, protection against forbidden addresses, permissions | existing security tests | IMPLEMENTED AND VERIFIED |
| Database | no change to tables or columns; stored runs of earlier versions are shown | IMPLEMENTED AND VERIFIED |
| Schedules, questions about a run, delete, repeat, copy as JSON | `test_dashboard.py`, `test_run_history.py`, browser checks | IMPLEMENTED AND VERIFIED |

Every field and address that the old screens used was compared with the new ones. Three items of the old dashboard were not carried over: a curve that was drawn into the page and showed no data, a "Web Score with AI" card that named a score but showed none (the accessibility score itself is now on the overview), and a button that filled the form with an invented bank.

---

## 11. Files created

**Interface, `frontend/src/`** (96 files, about 6,200 lines of JavaScript and 5,150 lines of CSS)

| Folder | Files | Purpose |
| :--- | :--- | :--- |
| `api/` | `client.js`, `useApi.js` | Requests with access key and readable errors; loading, repeating, following |
| `brand/` | `Logo.jsx` | Symbol and lettering |
| `charts/` | `Bars.jsx`, `ChartFrame.jsx`, `LineChart.jsx`, `Readout.jsx`, `StackedColumns.jsx`, `index.js`, `scale.js`, `usePointer.js` | Charts with legend, reading aid and table |
| `features/defects/` | `DefectDetail.jsx`, `DefectDialog.jsx`, `DefectList.jsx`, `FindingDetail.jsx`, `FindingsList.jsx` | Defects and findings |
| `features/evidence/` | `FindingEvidence.jsx`, `Gallery.jsx`, `Screenshot.jsx`, `artifacts.js` | Pictures and files of a run |
| `features/exploratory/` | `CoverageView.jsx`, `TestCases.jsx` | Results of exploratory runs |
| `features/live/` | `Lifecycle.jsx`, `LiveRun.jsx`, `useProgress.js` | Test in progress |
| `features/newtest/` | `request.js` | Options of a new test, and what they mean in words |
| `features/recovery/` | `OrchestrationView.jsx`, `RecoveryView.jsx` | Recovery and its strategies |
| `features/runs/` | `AccessibilityView.jsx`, `Comparison.jsx`, `Questions.jsx`, `RunOverview.jsx`, `RunPicker.jsx`, `RunsTable.jsx`, `actions.jsx`, `exports.js`, `useRun.js` | Parts of a run that several screens use |
| `features/scenarios/` | `ScenarioList.jsx`, `Workflow.jsx`, `steps.js` | Scenarios and their workflows |
| `features/site/` | `BasicSite.jsx`, `Capabilities.jsx`, `ElementExplorer.jsx`, `PageExplorer.jsx`, `SiteExplorer.jsx`, `Structure.jsx`, `elements.js` | What was found on the website |
| `layout/` | `ActiveRuns.jsx`, `AppShell.jsx`, `CommandPalette.jsx`, `LockScreen.jsx`, `PageBoundary.jsx`, `PageContext.jsx`, `nav.js` | Application shell |
| `lib/` | `format.js`, `status.js`, `storage.js`, `theme.jsx`, `useDelayed.js`, `useWidth.js` | Numbers and times, words for states, settings of the browser |
| `pages/` | `Adaptive.jsx`, `Bugs.jsx`, `Discovery.jsx`, `NewTest.jsx`, `NotFound.jsx`, `Overview.jsx`, `Reports.jsx`, `RunDetail.jsx`, `Scenarios.jsx`, `Schedules.jsx`, `Settings.jsx`, `TestRuns.jsx` | One file per screen |
| `styles/` | `tokens.css`, `base.css`, `ui.css`, `layout.css`, `charts.css`, `pages.css`, `contrast.css`, `index.css` | Design system |
| `ui/` | `Badge.jsx`, `Button.jsx`, `Copy.jsx`, `Dialog.jsx`, `Entry.jsx`, `Field.jsx`, `Icon.jsx`, `Menu.jsx`, `PageLink.jsx`, `Panel.jsx`, `States.jsx`, `Table.jsx`, `Tabs.jsx`, `Toast.jsx`, `Tooltip.jsx`, `index.js` | Components |

**Identity, `frontend/public/`** (9 files): see section 4.

**Server and scripts**

| File | Purpose |
| :--- | :--- |
| `qa_agent/core/brand.py` | Name, texts, geometry and colours of the identity |
| `qa_agent/core/run_queries.py` | Questions about all stored runs: totals, trends, defects, filters |
| `qa_agent/core/wording.py` | Numbers with the right form of their noun |
| `qa_agent/exports/html_report.py`, `qa_agent/exports/report_page.py` | Content and page of the HTML report |
| `qa_agent/exports/pdf_report.py` | PDF |
| `qa_agent/exports/flow_graph.py` | Drawing of the connections between pages in the HTML report |
| `qa_agent/exports/system_info.py` | Setup of the server for the settings page, without secrets |
| `scripts/generate_brand_assets.py` | Writes the logo and icon files |

**Tests and documents:** `tests/test_dashboard.py`, `test_run_history.py`, `test_reports.py`, `test_branding.py`, `test_run_progress.py`, `test_notifications.py`, `test_exploratory_permissions.py`, their helpers `dashboard_server.py` and `stored_runs.py`, and this report.

---

## 12. Files modified

The list shows what this work changed. The working tree already contained other uncommitted changes before; they were kept.

| File | Change |
| :--- | :--- |
| `frontend/index.html`, `frontend/src/main.jsx`, `frontend/src/App.jsx` | Start page with identity, theme and loading screen; styles; routes of the new screens |
| `frontend/dist/index.html` | Result of the production build |
| `qa_agent/exports/server.py` | Read-only endpoints and filters of section 9.1, strict run numbers, HTML report as a download with its pictures, name in the API description |
| `qa_agent/core/database.py` | Deleting removes only what belongs to stored runs |
| `qa_agent/logic/run_control.py`, `qa_agent/exports/background_runs.py`, `qa_agent/core/site_models.py` | Additional progress fields, limits, stopping a waiting run, steps of a workflow |
| `qa_agent/logic/site_test_pipeline.py`, `scenario_runner.py`, `site_results.py`, `recovery_analysis.py`, `multi_strategy_orchestrator.py`, `workflow_execution_engine.py`; `qa_agent/browsering/site_explorer.py`, `browser.py`, `screenshots.py`; `qa_agent/orchestration/agent.py` | Small hooks that report scenario, step, page, recovery and evidence to the live view, and an earlier reaction to "Stop". The decisions of the engine are unchanged |
| `qa_agent/logic/application_state.py`, `defect_classifier.py`, `observable_conditions.py`, `scenario_generator.py`; `qa_agent/testing/visual.py` | Wording of messages only |
| `qa_agent/testing/functional.py` | Forms are used only with permission (section 9.4) |
| `qa_agent/exports/reporting.py`, `site_report.py`, `history.py`, `integrations.py`, `scheduler.py` | Identity in reports and messages, corrections of section 9.4 |
| `qa_agent/cli.py`, `qa_agent/__init__.py` | Product name |
| `README.md`, `THIRD_PARTY_NOTICES.md`, `docs/ARCHITECTURE.md`, `pyproject.toml`, `requirements.txt`, `.env.example`, `.env.docker.example` | Product name; README and architecture also describe the new interface |
| `tests/test_background_runs_api.py` | Three new tests; the browser test uses the new screens |
| `tests/test_phase_7_3_6_1_closure.py` | The browser test `test_react_dashboard_browser_verification` uses the new screens. All its checks were kept |

**Files of the old interface.** Fourteen files are no longer loaded and were left in place, because removing them is not needed for the result: `frontend/src/index.css`, `frontend/src/artifacts.js`, and in `frontend/src/components/` the files `AccessibilityScore.jsx`, `ChatInterface.jsx`, `CoverageView.jsx`, `Dashboard.jsx`, `FindingsTable.jsx`, `FlowGraph.jsx`, `FunctionalTestsView.jsx`, `RunDetail.jsx`, `RunProgress.jsx`, `Schedule.jsx`, `SiteTestViews.jsx`, `WorkflowOrchestrationView.jsx` (together about 4,600 lines). They have no effect on the build.

---

## 13. Dependencies changed

None. This work did not touch `frontend/package.json` and `package-lock.json`, nor the lists of packages in `pyproject.toml` and `requirements.txt`; only the description of the project and a comment changed there. No chart, icon or component library was added, and no hosted AI service was connected.

---

## 14. Build results

| Check | Result | Status |
| :--- | :--- | :--- |
| Production build, `npm run build` (Vite 5.4.21) | Successful, 123 modules, no error and no warning about the interface. Vite prints one notice about the format of its own configuration file, which this work did not change | IMPLEMENTED AND VERIFIED |
| Size | Start page 2.7 kB, styles 67 kB (14 kB compressed), scripts 385 kB (121 kB compressed) | |
| Speed | Content of the overview and of the list of runs visible about 0.4 seconds after opening; answers of the server between 4 and 57 milliseconds. Measured on the development computer with 18 stored runs | |
| Python | All 171 files in `qa_agent`, `tests` and `scripts` compile with 3.14.4 and 3.12.3, and none uses the newer f-string syntax that 3.11, the lowest supported version, rejects | IMPLEMENTED AND VERIFIED |
| TypeScript | Not configured in this project. The interface is written in JavaScript (JSX), as before, so there is nothing to check | |
| Container image | Not built here. `Dockerfile` was not changed by this work; it copies the whole folder `frontend/` and builds the interface itself, so it includes the new files | IMPLEMENTED BUT NOT FULLY VERIFIED |

---

## 15. Test results

| | Collected | Passed | Skipped | Failed |
| :--- | :--- | :--- | :--- | :--- |
| Before this work | 1236 | 1225 | 10 | 1 |
| Now | 1363 | 1352 | 10 | 1 |

All 127 added tests pass, and every test that passed before still passes.

**The failure and the skipped tests existed before.** `test_phase_7_3_6_e2e_validation.py::test_scenario_a_successful_live_website_testing` and the ten tests of `test_live_juice_shop_smoke.py` need the practice shop OWASP Juice Shop on `localhost:3001`, which was not running.

| New tests | Number | What they protect |
| :--- | :--- | :--- |
| `test_run_history.py` | 51 | Totals, trends, filters, defects across runs, comparison, and deleting without touching other files |
| `test_reports.py` | 23 | All report formats: identity, content, escaping, unusual characters |
| `test_dashboard.py` | 21 | The interface in a real browser: every screen at six sizes, keyboard, high-contrast mode, errors of the server, empty installation, access key, schedules, deleting, foreign text |
| `test_branding.py` | 11 | One identity everywhere, no old names, logo files equal to the drawing in the interface |
| `test_run_progress.py` | 8 | Live progress of real runs, limits, stopping |
| `test_notifications.py` | 6 | Slack, Teams, webhook and e-mail: content and escaping |
| `test_exploratory_permissions.py` | 4 | No form is used without permission |
| `test_background_runs_api.py` | 3 more | Fields of the progress, starting several tests at once |

Two existing browser tests were adapted, because the screens they used have been replaced. They check the same facts on the new screens; no check was removed.

**How the suite was run:** in separate copies of the project, so that neither the stored runs nor the results folder of this installation were touched. AI and `QA_*` settings were emptied for it.

---

## 16. Browser validation results

All checks were made against the running application with real test runs: Chromium 149, and where named Firefox 151 and WebKit 26.5. The tested websites were small sites made for this purpose on the same computer. No foreign website was tested.

| Check | Result |
| :--- | :--- |
| All 27 screens and tabs in Chromium, in 12 combinations of size (320 to 1920 pixels) and theme | No horizontal overflow, no cut text, no broken picture, no control without a name, no duplicate identifiers, no error in the console, no failed request |
| The same 27 screens in Firefox and WebKit, in 3 sizes each | The same result |
| Search for anything that leaves its frame or lies on other text: 26 screens at 29 widths from 320 to 2560 pixels | No finding after five corrections. The faults were at widths between the usual sizes, for example at 1101 and 320 pixels; two of these widths are now part of the permanent tests |
| A test in progress, watched from start to end at 9 sizes | No finding in 66 looks. Stages, scenario, step, page, results and counters follow the engine |
| Operation in all three browsers: search, tabs, details, download, dialog, theme, filters, warning for production, map of the website | Works, no error in the console |
| Autonomous and exploratory runs, started from the screen | Completed; results, defects, recovery and pictures are shown |
| Stopping | During exploration after 6.5 seconds, a waiting test after 1.3 seconds. What was found until then is kept |
| All nine downloads for both kinds of run; the HTML report saved and opened alone | Files are complete and valid; the report shows all pictures without a connection |
| Use with the keyboard only | Possible everywhere, focus always visible; a dialog returns the focus |
| Reduced motion and high-contrast mode of the system | No movement; everything chosen is visible, in the dark and in the light form |
| Server that fails with every request; empty installation; protected server; 771 stored runs | A clear message with "Try again" and no invented zeros; first steps; question for the key; lists stay usable |

Two examples of what only the look in the browser showed: a problem was called "not seen any more" although no later run had looked for it, and in the high-contrast mode nothing showed which filter was chosen. Both are corrected and covered by tests.

---

## 17. Known limitations

**Of the interface**

1. There are no user accounts and no stored notifications, so there is no profile and no list of notifications (section 6).
2. Runs of earlier versions show what was stored at that time. Fields that did not exist then are left out, not guessed.
3. The font Inter comes from Google Fonts, as before. Without a connection the interface uses the font of the system. The reports load nothing from outside.
4. Lists, filters and totals were checked with up to 771 stored runs. Much longer histories were not measured.

**Of the engine, present before this work and not changed**

5. An exploratory run takes about 100 seconds on every website, because it always carries out the same 25 functional tests, most of which look for the functions of a shop.
6. With permission to change data, an exploratory run presses up to three buttons on each page without knowing their effect, and creates, changes and deletes a record. The screen for new tests says so before the start. Autonomous runs never delete a record and never pay. *Changed since: exploratory runs now press only buttons that look harmless and delete only a record of their own, see the [security hardening report](HINSHO_SECURITY_HARDENING_AND_RELEASE_READINESS_REPORT.md).*
7. One page that answers with "404" makes an exploratory run mark many of its tests with "Target application unavailable".
8. The address of an API description (`api_documentation_url`) is not checked like the address of a website: `qa_agent/testing/api.py` opens it directly, and also the addresses named in it. The field can be given through the API or in a file with a request; the interface does not offer it. See section 18. *Fixed since, see the [security hardening report](HINSHO_SECURITY_HARDENING_AND_RELEASE_READINESS_REPORT.md).*
9. Deleting a run that is still in progress is not refused by the API. The interface does not offer it. *Fixed since, see the [security hardening report](HINSHO_SECURITY_HARDENING_AND_RELEASE_READINESS_REPORT.md).*
10. `tests/test_phase_7_3_6_1_closure.py` writes two pictures into a personal folder outside the project when it is run.

**Not checked, because it was not available here:** a real phone, Safari on an Apple device (its engine, WebKit, was used on Windows), a screen reader, sending to real Slack, Teams and e-mail services, PostgreSQL as the database, and the container image.

---

## 18. Remaining work

Nothing that was asked for and has a function of the backend behind it is open. These points need a decision or a separate task:

1. **Old interface files.** Decide whether the fourteen files named in section 12 are deleted.
2. **Address check for API descriptions.** `qa_agent/testing/api.py` should use the existing check `validate_network_target_safety` for the description, the servers named in it, and every redirect. Proposed as a separate task, because it changes the engine and not the interface. *Done since, see the [security hardening report](HINSHO_SECURITY_HARDENING_AND_RELEASE_READINESS_REPORT.md).*
3. **Before a release:** build the container image once, and look at the interface on a real phone and with a screen reader.

Possible improvements, not needed for this assignment: choose the exploratory tests by what a website offers, which would also shorten these runs; deliver the font with the application; bring the pipeline files and the four outdated scripts in `scratch/` to the new name.
