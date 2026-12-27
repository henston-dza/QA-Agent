# Universal Website Adaptability — Implementation Report

**Project:** Autonomous AI Software Testing Agent, working tree based on v0.3.0
**Date:** 2026-12-23
**Baseline for comparison:** a frozen copy of the v0.3.0 working tree, taken before the first change

## Summary

Given one URL, the autonomous mode now explores the website, derives test scenarios from what it finds, executes them all, repeats failures, and reports defects with evidence. In v0.3.0 it read one page and executed one workflow.

| Measured on controlled websites | v0.3.0 | Now |
| :--- | :--- | :--- |
| 9 development sites: pages found | 7 of 26 | 26 of 26 |
| 9 development sites: planted defects found | 0 of 9 | 8 of 9 read-only, 9 of 9 with permission to submit forms |
| 7 held-out sites, **first run**: pages found | 7 of 21 | 17 of 21 |
| 7 held-out sites, **first run**: planted defects found | 0 of 9 | 5 of 9 |
| 7 held-out sites, **first run**: wrongly confirmed defects | 1 | 1 |
| 7 held-out sites, after fixing what the first run showed: planted defects found | – | 9 of 9 |

**How to read these numbers.** The development sites grew together with the engine, so their results are optimistic. The held-out sites were written after the engine, in styles it had not seen. Their *first run* is the best available estimate for an unfamiliar website. The run after the fixes is not an independent measurement any more.

The engine is **not** universally compatible. It was measured on 16 small websites and on this project's own dashboard. Section 13 lists what it cannot do.

---

## 1. Original architecture assessment

v0.3.0 had a solid execution core: DAG workflows with validation, a step engine with a safety gate, lock fencing and quarantine, a strategy registry with ranking and budgets, SQLite persistence and many report formats. The parts before and after that core were thin:

```
URL → one HTML snapshot → capability profile → N workflows → first valid one → engine → report
```

The exploratory mode is a separate, older pipeline (crawler, optional LLM planner, audits). It works and was kept.

## 2. Existing capabilities discovered

- `CapabilityDiscoveryEngine`, `WorkflowSynthesizer`, `SynthesizedWorkflow.validate_dag()`
- `WorkflowExecutionEngine` with `TransitionVerifier`, `WorkflowRuntimeSafetyGate`, `WorkflowNetworkInterceptor`
- `MultiStrategyOrchestrator` with five recovery strategies, revision history and hard budgets
- Quarantine for actions with an uncertain outcome, HMAC audit log, lock fencing
- FastAPI server, React dashboard, CLI, Docker setup, 966 tests

All of these are still present.

## 3. Limitations identified

Each point was confirmed by running or reading v0.3.0.

| Area | Finding |
| :--- | :--- |
| Discovery | Only the raw HTML of the start page was read. Pages behind links, menus or scripts were not seen. |
| Scenarios | Only the first valid workflow was executed. There were no negative scenarios. |
| Interaction | Selector replacement compared the similarity of texts, not their meaning. |
| Waiting | Several fixed sleeps; `is_visible(timeout=…)` was used as if it waited, which it does not. |
| Recovery | Strategies were ranked but had little effect in live runs. "Settling" dispatched the failed step again. A failed postcondition never reached the assessment. |
| Defects | Every failed step became a bug. A page with a console error, an uncaught exception, an HTTP 500 and a broken link was reported as "completed" with 0 findings. |
| Reports | Test cases of failed steps could be shown as passed. |
| Network | Passive resources from CDNs were blocked, which broke pages. Redirect chains and pop-ups were not checked at every hop. |
| Operation | No background runs, progress or cancellation. |

## 4. Architecture changes

```
URL → SiteExplorer ──► SiteModel ──► ScenarioGenerator ──► ScenarioRunner ──► DefectClassifier ──► report, database, dashboard
        │  ▲                                                   │
        │  └── sign-in with supplied credentials               ├─ existing engine and orchestrator, one workflow per scenario
        └── PageAnalyzer, readiness check, safe probing        ├─ RecoveryAnalyzer before any recovery strategy
                                                               └─ repetition of failures in a fresh session
```

- `SiteTestPipeline` coordinates the stages within one time budget and is called by the existing `execute_autonomous_run()`.
- The existing engine, orchestrator, quarantine and persistence execute the new scenarios. They were extended, not replaced.
- No database migration: the detailed results are stored in the existing `adaptive_telemetry_json` column, defects also as findings.
- Existing endpoints, request fields and response fields are unchanged. New endpoints were added next to them.
- No new dependency, no hosted AI service and no LLM call was added.

## 5. New modules implemented

| Requirement | Modules |
| :--- | :--- |
| A, G — understanding, structure and position | `browsering/page_probe.py`, `browsering/page_analyzer.py`, `logic/page_classifier.py`, `core/site_models.py` |
| B — capability discovery | `browsering/site_explorer.py`, `logic/element_semantics.py`, `logic/site_capabilities.py` |
| C — scenarios | `logic/scenario_generator.py`, `logic/form_data.py` |
| D — workflows | `logic/scenario_workflow.py`, `logic/workflow_consistency.py` |
| E — interaction | `browsering/element_resolver.py`, `browsering/interactivity.py`, `browsering/sessions.py`, `browsering/screenshots.py` |
| F, H — recovery and state | `logic/recovery_analysis.py`, `logic/live_recovery.py`, `logic/application_state.py`, `logic/overlay_policy.py`, `logic/observable_conditions.py` |
| I — defects | `logic/defect_classifier.py` |
| J — reports | `logic/site_results.py`, `exports/site_report.py` |
| Execution and operation | `logic/site_test_pipeline.py`, `logic/scenario_runner.py`, `logic/run_control.py`, `exports/background_runs.py`, `logic/network_guard.py` |
| Dashboard | `RunProgress.jsx`, `SiteTestViews.jsx`, `artifacts.js` |

`docs/ARCHITECTURE.md` describes how they work together.

## 6. Existing modules improved

| Module | Change |
| :--- | :--- |
| `workflow_execution_engine.py` | Element registry and resolver, observable conditions with a baseline from before the action, readiness check before clicks, settling by DOM mutations instead of sleeps |
| `multi_strategy_orchestrator.py` | Optional analysis before recovery; log of what was tried and why |
| `autonomous_service.py` | Uses the new pipeline; same result contract |
| `safety.py`, `models.py` | `excluded_paths` |
| `reporting.py` | Site-test sections; failed steps no longer shown as passed; screenshots addressed relative to the report |
| `server.py` | Background runs, progress, cancellation; validation of `run_id`; screenshots in reports served over HTTP |
| `adaptive_engine.py`, `functional_executor.py`, `agent.py` | Cancellation between tests in the exploratory mode |
| `browser.py` | One failed screenshot no longer ends the whole exploratory crawl: this error is repeated once |
| `Dashboard.jsx`, `RunDetail.jsx`, `App.jsx`, `FindingsTable.jsx`, `index.css` | Run options, live progress, cancellation, result tabs, not-found page, labelled search boxes |

`WorkflowSynthesizer` is no longer used by the autonomous service. It was kept with its tests.

## 7. Files created and modified

**Created — source:** the 28 Python modules of section 5 under `qa_agent/`, `frontend/src/artifacts.js`, `frontend/src/components/RunProgress.jsx`, `frontend/src/components/SiteTestViews.jsx`, `scripts/benchmark_controlled_sites.py`

**Created — tests:** `controlled_sites.py`, `held_out_sites.py`, `site_exploration.py`, and the suites `test_site_understanding.py`, `test_scenario_generation.py`, `test_site_recovery.py`, `test_defect_classification.py`, `test_network_guard.py`, `test_autonomous_site_test.py`, `test_background_runs_api.py`, `test_unfamiliar_sites.py`, `test_report_evidence.py`

**Created — documentation:** this report

**Modified:** the modules of section 6, `README.md`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENT_TRACEABILITY.md`, `.env.example`, and the rebuilt `frontend/dist`

No existing test was changed or removed. No file was deleted except build output in `frontend/dist/assets`. Nothing was staged or committed.

## 8. Testing methodology

- **Controlled websites.** Sixteen small websites run on local servers. Each has a manifest of its pages, page types, controls, capabilities and planted defects, and records every request it receives, so that forbidden actions are noticed by the site itself.
- **Development sites (9)** were used while building the engine.
- **Held-out sites (7)** were written afterwards and checked by hand with plain Playwright before the engine saw them.
- **Same measurement for both versions:** `scripts/benchmark_controlled_sites.py --source <copy>` runs v0.3.0 and the current version against the same manifests.
- **Regression:** the full suite, in isolated copies of the project.
- **Own dashboard:** the engine was pointed at this project's production build as a further unseen application.

A scenario verdict is *correct* when the scenario passed, or failed because of a planted defect.

## 9. Website categories tested

| Site | Set | Category |
| :--- | :--- | :--- |
| `brochure_clean`, `brochure_broken` | development | Static multi-page HTML, without and with planted defects |
| `shop` | development | Listing, product pages, search, pagination, cart |
| `hash_spa` | development | Single-page application with hash routes |
| `react_app` | development | React 18 application (UMD build) |
| `portal` | development | Sign-in, dashboard, data table |
| `forms` | development | Complex forms, one with a missing server-side check |
| `widgets` | development | Tabs, accordions, dialogs, menus, infinite scrolling |
| `unstable` | development | Slow, moving and covered controls |
| `library_es` | held-out | Spanish, table layout, unlabelled fields |
| `board_divs` | held-out | Client-rendered, clickable `div`s, no ARIA |
| `nursery_components` | held-out | Web components with shadow DOM, consent bar |
| `notewell_hydrated` | held-out | Server-rendered with late hydration and client-side routing |
| `claim_wizard_de` | held-out | German three-step form with script validation |
| `helpdesk_token` | held-out | Sign-in in two steps, token in local storage |
| `hall_frame` | held-out | Form in a frame of the same origin |
| Own dashboard | unseen | React and Vite production build |

**Not tested:** Vue, Angular, Next.js and Svelte are not installed in this project, and no dependency was added for them. `notewell_hydrated` imitates the late hydration of such frameworks, which is not the same as testing one.

## 10. Test results

### Regression

| | Collected | Passed | Skipped | Failed |
| :--- | :--- | :--- | :--- | :--- |
| v0.3.0 | 966 | 955 | 10 | 1 |
| Now | 1236 | 1225 | 10 | 1 |

All 270 added tests pass. The failing test is the same in both: `test_phase_7_3_6_e2e_validation.py::test_scenario_a_successful_live_website_testing` needs OWASP Juice Shop on `localhost:3001`, which was not running.

### Development sites

Read-only, the default:

| Site | Pages | Page types | Elements | Capabilities | Scenarios run | Correct verdict | Planted defects | False confirmed / suspected | Recovered | Seconds |
|---|---|---|---|---|---|---|---|---|---|---|
| brochure_clean | 3/3 | 3/3 | 4/4 | 3/3 | 13 | 13/13 | 0/0 | 0 / 0 | 0/0 | 22.8 |
| brochure_broken | 3/3 | 3/3 | 2/2 | 3/3 | 13 | 13/13 | 5/5 | 0 / 0 | 0/0 | 25.7 |
| shop | 7/7 | 7/7 | 6/6 | 8/8 | 36 | 36/36 | 1/1 | 0 / 0 | 0/0 | 70.8 |
| hash_spa | 2/2 | 2/2 | 3/3 | 2/2 | 14 | 14/14 | 2/2 | 0 / 0 | 0/0 | 28.9 |
| react_app | 1/1 | 1/1 | 4/4 | 5/5 | 11 | 11/11 | 0/0 | 0 / 0 | 0/0 | 18.7 |
| portal | 5/5 | 4/5 | 3/3 | 5/5 | 21 | 21/21 | 0/0 | 0 / 0 | 0/0 | 30.9 |
| forms | 2/2 | 2/2 | 6/6 | 3/3 | 15 | 15/15 | 0/1 | 0 / 0 | 0/0 | 28.7 |
| widgets | 2/2 | 2/2 | 5/5 | 6/6 | 18 | 18/18 | 0/0 | 0 / 0 | 0/0 | 34.0 |
| unstable | 1/1 | 1/1 | 3/3 | 2/2 | 11 | 11/11 | 0/0 | 0 / 0 | 1/1 | 27.2 |
| **All** | 26/26 (100%) | 25/26 (96%) | 36/36 (100%) | 37/37 (100%) | 152 | 152/152 | 8/9 (89%) | 0 / 0 | 1/1 | 288 |

With `allow_mutations` on the sites that permit it: 161 scenarios, 161 correct verdicts, 9 of 9 planted defects, no wrong defect. The missing defect above can only be seen by submitting a form.

v0.3.0 on the same sites: pages 7/26 (27 %), controls 5/36 (14 %), capabilities 16/37 (43 %), 9 scenarios, planted defects 0/9.

### Held-out sites, first run — the estimate for unfamiliar websites

| | v0.3.0 | First run |
| :--- | :--- | :--- |
| Pages found | 7/21 (33 %) | 17/21 (81 %) |
| Page types recognised | not provided | 9/21 (43 %) |
| Listed controls identified | 1/30 (3 %) | 20/30 (67 %) |
| Capabilities recognised | 6/26 (23 %) | 14/26 (54 %) |
| Scenarios executed | 7 | 70 |
| Correct verdicts | 7/7 | 68/70 |
| Planted defects found | 0/9 | 5/9 (56 %) |
| Wrongly confirmed / suspected defects | 1 / – | 1 / 1 |

The wrongly confirmed defect was serious: a tab was clicked before the page had been hydrated, the repetition was equally hasty, and a healthy control was reported as broken.

### Held-out sites after fixing the causes — not an independent measurement

| Site | Pages | Page types | Elements | Capabilities | Scenarios run | Correct verdict | Planted defects | False confirmed / suspected | Recovered | Seconds |
|---|---|---|---|---|---|---|---|---|---|---|
| library_es | 4/4 | 3/4 | 6/6 | 6/6 | 21 | 21/21 | 2/2 | 0 / 0 | 0/1 | 51.8 |
| board_divs | 3/3 | 0/3 | 3/4 | 2/3 | 7 | 6/7 | 2/2 | 0 / 1 | 0/0 | 28.8 |
| nursery_components | 3/3 | 3/3 | 3/4 | 3/4 | 11 | 11/11 | 1/1 | 0 / 0 | 0/0 | 23.3 |
| notewell_hydrated | 4/4 | 4/4 | 4/4 | 3/3 | 15 | 15/15 | 2/2 | 0 / 0 | 0/0 | 37.8 |
| claim_wizard_de | 2/2 | 2/2 | 5/5 | 4/4 | 13 | 13/13 | 1/1 | 0 / 0 | 0/0 | 47.3 |
| helpdesk_token | 3/3 | 3/3 | 4/4 | 3/3 | 16 | 16/16 | 1/1 | 0 / 0 | 0/0 | 51.8 |
| hall_frame | 2/2 | 2/2 | 3/3 | 3/3 | 8 | 8/8 | 0/0 | 0 / 0 | 0/0 | 15.7 |
| **All** | 21/21 (100%) | 17/21 (81%) | 28/30 (93%) | 24/26 (92%) | 91 | 90/91 | 9/9 (100%) | 0 / 1 | 0/1 | 256 |

What was fixed, without naming any site in the code:

- Before a click, the browser is asked whether anything listens to the control yet. A repetition also gives the page more time.
- Clickable elements without a role are followed when they form a menu.
- Forms that continue in steps, and sign-in that asks for the name first, are followed.
- Visible frames of the same origin belong to the page that shows them.
- A search that leaves the list unchanged is recognised.
- Late script errors are attributed to the page that caused them. Before, the next page was blamed.

What remains wrong there:

- `board_divs`: no page type matches the manifest. One page fails to render because of the planted defect, one holds two short sentences, and the board itself is taken for a listing. The dialog behind "New card" is not opened without permission to change data. For unknown addresses the site shows its start page without a hint; this is reported as a suspicion, although the manifest does not list it as a defect.
- `nursery_components`: the consent bar is declined and not counted as a dialog of the application.
- `library_es`: a read-only table is taken for data management instead of a listing.

### Own dashboard

The first run found three genuine faults in this project: screenshot links in the HTML report answered HTTP 404 when opened from the dashboard, images pointed to local `C:\…` paths, and search boxes had no label. All are fixed and covered by tests. The same run raised two wrong suspicions because a search box was judged by the wrong list, and applied document rules to image files; both causes were fixed. A later run noticed that unknown addresses showed an empty dashboard frame without a hint, which led to a not-found page. In the last run all 26 executed scenarios passed and no defect was reported.

### Recovery

The benchmark contains few situations that need recovery: 1 of 1 on the development sites. On `library_es` one attempt was made and correctly did not succeed, because the search is defective. **A meaningful success rate cannot be derived from this.** The behaviour of each strategy is tested in `test_site_recovery.py` (10 tests), including cases in which recovery must refuse to act.

## 11. Performance measurements

| | v0.3.0 | Now |
| :--- | :--- | :--- |
| Development sites, total | 52 s | 288 s (19 to 71 s per site) |
| Held-out sites, total | 52 s | 256 s (16 to 52 s per site) |
| Own dashboard | – | 59 s |

Measured with several sites at the same time on a 12-core Windows 11 machine. The new version takes longer because it executes 13 to 17 times as many scenarios and explores the site first.

Limits per run: `timeout_seconds` (default 300) in total, 40 % of it for exploration; 40 scenarios; 45 probed controls; 80 checked links; 60 exploration screenshots; two recovery retries per step. Pages with an unchanged signature are not analysed again. Memory use was not measured.

## 12. Security verification

| Control | Evidence |
| :--- | :--- |
| Private, metadata and file targets refused at the API and in the browser | `test_network_guard.py`, `test_background_runs_api.py`, existing security suites |
| Every redirect hop, pop-up and WebSocket checked | `test_network_guard.py` |
| No writes without permission | All sites record the requests they receive: no forbidden request in any stored benchmark run, with and without `allow_mutations` |
| Payment, deletion, account closing and password forms never submitted, not even with permission | `test_unfamiliar_sites.py` (complete runs against neutral addresses), `test_scenario_generation.py`, `test_site_understanding.py` |
| Card numbers, security codes and one-time codes never invented | `test_scenario_generation.py`, `form_data.py` |
| Credentials and session tokens in no report, database or log | Whole output folder searched in `test_autonomous_site_test.py` and `test_unfamiliar_sites.py` |
| Actions with an uncertain outcome quarantined, never repeated | Existing suites and `test_site_recovery.py` |
| Artifacts isolated from other files | `test_report_evidence.py`, existing traversal tests |
| API key enforced on new endpoints | `test_background_runs_api.py` |

**Faults of the new code that its own tests revealed.** All are fixed and have a test: the engine pressed "Delete all bay records" because the button had taken over the id of the expected one; it pressed "Pay now" on an empty form; it invented values for "Security code" and "PIN"; a WebSocket to another origin could stop a whole run; and with `allow_mutations` it submitted a password change and a form named "Close my account", because the rules knew only fixed phrases such as "close account". Forms are now judged by verb and object in several languages, by their fields, and by the surrounding text when the button only says "Confirm". They show which kind of mistake such an engine can make, so use it only where a wrong click does no harm.

No external penetration test was made.

## 13. Known limitations

**Not supported**
- Content drawn on `<canvas>`, closed shadow roots, frames of other origins, scenarios in frames other than forms
- Drag and drop, file uploads, rich-text editors, pop-up windows
- CAPTCHA, multi-factor sign-in, sign-in through another provider
- Vision: positions and sizes are used, pictures are not interpreted

**Weaker than it may seem**
- The protection of forms relies on wording and structure. A harmful form with an unusual text can still be taken for an ordinary one. Use `allow_mutations` only on test systems whose data may be lost.
- Wording rules cover English and common words of Spanish, French, German, Italian and Portuguese. In other languages structure alone decides, and more controls are left alone as uncertain.
- Clickable elements without a role are followed only when they form a menu. A single clickable `div` is listed but not pressed.
- Controls that create something are not pressed without `allow_mutations`, so dialogs behind them stay unknown.
- A page with a click listener on the whole document looks ready before it is. Then only the unhurried repetition protects from a wrong verdict.
- An ignored search remains a suspicion, because the engine infers it from the list on the page.
- Multi-step forms are followed forwards with one set of values; branches are not explored.
- Page types are guesses with evidence, and `unknown` is frequent on unusual pages.
- Progress of background runs is lost when the server restarts.
- The dashboard has no input for `QA_API_KEY`, as before.

**Limits of the measurement**
- Sixteen small sites, all written for this purpose, and one real application. Large production websites, slow networks and bot protection were not tested.
- PostgreSQL remains unverified, as before.

## 14. Remaining work

1. Measure on applications built with Vue, Angular and Next.js, and on larger real applications that you own.
2. Add recovery situations to the controlled sites, so that a success rate becomes meaningful.
3. Write a new held-out set before the next change to the engine; the present one is used up.
4. Compare a run with the last run *of the same website*; the existing comparison takes the last run in the folder.
5. Keep the progress of background runs in the database, which needs a migration.
6. Support uploads with a harmless file, and drag and drop.

## 15. Final implementation status

| Requirement | Status |
| :--- | :--- |
| A. Website understanding | Implemented and verified on the controlled sites; page types are the weakest part |
| B. Capability discovery | Implemented and verified on the controlled sites |
| C. Scenario generation | Implemented and verified. Create, update and delete only in part: creation is tested with `allow_mutations`, records are never deleted |
| D. Workflow synthesis | Implemented and verified |
| E. Interaction engine | Implemented and verified, except uploads, drag and drop, and foreign frames (not implemented) |
| F. Adaptive execution | Implemented; each strategy verified by tests, success rate not established |
| G. Visual and DOM intelligence | Partially implemented: geometry, visibility, covering and screenshots; no interpretation of pictures |
| H. Application state | Implemented and verified |
| I. Defect detection, 10 categories | Implemented and verified for the planted defects |
| J. Reports | Implemented and verified |
| Dashboard | Implemented and verified in a real browser against the real server |
| Background runs, progress, cancellation | Implemented and verified for both modes |
| Exploratory mode | Preserved; regression passes |
| Framework compatibility | React verified; Vue, Angular and Next.js **not verified** |
| "Any website" | **Not achieved and not claimed** |
