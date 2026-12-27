# HINSHO — System Architecture

**Document Version:** 1.3 (Security hardening)  
**Status:** Describes the current working tree; measurements are in [UNIVERSAL_WEBSITE_ADAPTABILITY_IMPLEMENTATION_REPORT.md](UNIVERSAL_WEBSITE_ADAPTABILITY_IMPLEMENTATION_REPORT.md), the security review in [HINSHO_SECURITY_HARDENING_AND_RELEASE_READINESS_REPORT.md](HINSHO_SECURITY_HARDENING_AND_RELEASE_READINESS_REPORT.md)  
**Primary Database Backend:** SQLite (Verified Baseline: 14 tables with WAL mode via `QA_AGENT_DB_URL`)  
**Secondary Database Backend:** PostgreSQL (Explicitly UNVERIFIED)

---

## 1. High-Level Architecture Overview

**HINSHO** (technical name `qa_agent`) is an autonomous AI software testing platform that explores a website from one URL, derives test scenarios as Directed Acyclic Graphs (DAGs) from what it finds, executes them using live Playwright browser automation, verifies observable results, recovers from failures on the basis of an analysis, and separates defects of the site from problems of the test.

```
                      ┌───────────────────────────────────────────────┐
                      │              User / Client Layer              │
                      │  Web interface (React)   │  CLI (qa-agent)    │
                      └──────────────────────┬────────────────────────┘
                                             │ HTTP / CLI
                                             ▼
                      ┌───────────────────────────────────────────────┐
                      │          FastAPI Server & API Routes          │
                      │  /api/runs  │  /api/workflows/autonomous      │
                      │  Concurrency Semaphore Guard (max=2)         │
                      └──────────────────────┬────────────────────────┘
                                             │
                                             ▼
                      ┌───────────────────────────────────────────────┐
                      │         Autonomous Execution Service          │
                      │        (qa_agent/logic/autonomous_service)     │
                      └───────┬───────────────────────────────┬───────┘
                              │                               │
                ┌─────────────▼─────────────┐   ┌─────────────▼─────────────┐
                │ Site Exploration          │   │ Scenario Generation       │
                │ SiteExplorer, PageAnalyzer│   │ ScenarioGenerator         │
                │ SiteModel, Capabilities   │   │ SynthesizedWorkflow (DAG) │
                └─────────────┬─────────────┘   └─────────────┬─────────────┘
                              │                               │
                              └───────────────┬───────────────┘
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │        Multi-Strategy Orchestrator            │
                      │      (qa_agent/logic/multi_strategy_orch)     │
                      │  - StrategyRegistry & StrategyRanker          │
                      │  - Sequential Fallback Loop                   │
                      │  - Hard Execution & Planning Budgets          │
                      └───────┬───────────────────────────────┬───────┘
                              │                               │
                ┌─────────────▼─────────────┐   ┌─────────────▼─────────────┐
                │ Workflow Execution Engine │   │ Runtime State Assessment  │
                │ WorkflowExecutionEngine   │   │ RuntimeStateAssessment    │
                │ PlaywrightActionDispatcher│   │ TransitionVerifier        │
                │ Runtime Safety Gate       │   │ Deviation Detection       │
                └─────────────┬─────────────┘   └─────────────┬─────────────┘
                              │                               │
                              └───────────────┬───────────────┘
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │       Persistence & Reporting Layer           │
                      │  - SQLite 14 Tables (WAL mode enabled)        │
                      │  - Execution Lock Fencing & HMAC Audit Log    │
                      │  - HTML, JSON, JUnit, Excel, Allure, PDF      │
                      └───────────────────────────────────────────────┘
```

---

## 2. Core Architectural Components

### 2.1 Site Exploration and Understanding
`SiteTestPipeline` (`qa_agent/logic/site_test_pipeline.py`) runs the stages explore → sign in → generate → execute → verify within one time budget (`timeout_seconds`; exploration may use 40 %).

| Module | Responsibility |
| :--- | :--- |
| `browsering/page_probe.py` | Scripts that read a page: roles, accessible names, relations, forms, collections, dialogs, rendering and accessibility facts, open shadow roots. Page-defined names cannot break them. |
| `browsering/page_analyzer.py` | Builds `PageUnderstanding` with ranked locators (role and name first), waits for the page to settle by DOM mutations and open requests, reuses the analysis of unchanged pages, and adopts up to 3 visible frames of the same origin. |
| `browsering/site_explorer.py` | Visits pages breadth-first (at most 2 per route template), presses only safe controls to learn what they reveal, follows form steps with synthetic data, and checks remaining links over HTTP. |
| `browsering/screenshots.py` | Repeats a screenshot once when Chromium could not capture it; used by both modes. |
| `browsering/interactivity.py` | Asks the browser whether anything listens to a control yet, so that pages which are still hydrating are not mistaken for broken ones. |
| `logic/element_semantics.py` | Purpose and risk (`safe`, `uncertain`, `mutating`, `prohibited`) of elements, fields and forms. |
| `logic/page_classifier.py` | Page types from weighted evidence with a minimum score. |
| `logic/site_capabilities.py` | Capabilities with place and evidence; also enriches the existing `ApplicationCapabilityProfile` of `CapabilityDiscoveryEngine`. |

**Output:** `SiteModel` (`qa_agent/core/site_models.py`).

### 2.2 Scenario Generation, Workflow Synthesis & DAG Validation
- **Modules:** `qa_agent/logic/scenario_generator.py`, `scenario_workflow.py`, `form_data.py`, `workflow_consistency.py`
- **Role:** Every rule needs evidence from the site model, so nothing is tested that was not found. A scenario holds objective, preconditions, steps, expected results, risk and polarity; its workflow opens whatever hides the element first (menus, dialogs, form steps, sign-in).
- **Consistency:** Workflows with unknown or disabled elements, missing openers or contradictory conditions are rejected with a reason; equivalent ones are created once, and of controls that are exactly alike only three are tested.
- **`WorkflowSynthesizer`** (`workflow_synthesizer.py`) remains available with its tests, but the autonomous service no longer uses it.
- **DAG Invariant:** Every `SynthesizedWorkflow` must pass deterministic DAG validation (`validate_dag()`), ensuring topological order, cycle-free dependencies, and complete prerequisite chains.
- **Execution:** `ScenarioRunner` executes all scenarios in order of priority, each from a blank document. A failure is repeated once in a fresh session without haste; if it does not recur, the result is inconclusive.

### 2.3 Workflow Execution Engine & Runtime Safety Gate
- **Module:** `qa_agent/logic/workflow_execution_engine.py`
- **Classes:** `WorkflowExecutionEngine`, `PlaywrightActionDispatcher`, `WorkflowRuntimeSafetyGate`
- **Role:** Dispatches browser actions (click, fill, goto, select, hover, press, wait) against real Playwright pages.
- **Element Resolution:** `ElementResolver` compares the element found with the one observed during exploration. Another meaning, or an ambiguous match, stops the step before the click.
- **Network Guard:** `qa_agent/logic/network_guard.py` judges every request, redirect, pop-up and WebSocket. Without `allow_mutations`, only reads pass; a sign-in with supplied credentials may send a counted number of same-origin POSTs. With it, requests that announce a payment, a deletion or a new password (method, address, `_method`, GraphQL operation) are still refused unless the tester asked for exactly that by name (`SIGN_IN`, `SIGN_OUT`, `DELETION`, `NEW_PASSWORD`). Both modes and all functional checks start the browser and open their pages through `qa_agent/browsering/sessions.py`, which turns on Chromium's sandbox where the system offers one and attaches this guard.
- **What the Guard Adds to Playwright's Routing:** Chromium asks before every redirect it follows itself (DevTools protocol). WebSocket messages are judged by the operation they name (Socket.IO, Phoenix, SignalR, Action Cable, Meteor, GraphQL, JSON). Functions whose requests pass no routing are taken from the page (`SharedWorker`, `WebSocketStream`, `WebRTC`, `WebTransport`, `fetchLater`), and so are preloading rules. Whatever a website reports because of that is marked as caused by the guard, not as a defect.
- **Safety Policy:**
  - Mutation Gate: Consequential actions (form submit, data modification) require explicit `allow_mutations=True`, production systems also `allow_production=True`. `QA_MUTATION_TARGETS` limits the permission to named test systems.
  - Exploratory Controls: `qa_agent/browsering/permitted_controls.py` picks the forms and buttons that the exploratory checks may use, and finds the controls of a record that the check created itself.
  - Dangerous Route Blocking: Intercepts destructive routes (e.g. `/delete`, `/drop`, `/purge`).
  - Uncertain Action Quarantine: Ambiguous post-dispatch timeouts transition to `QUARANTINED` status and prohibit replay.

### 2.4 State Intelligence & Runtime State Assessment
- **Modules:** `qa_agent/logic/state_intelligence.py`, `qa_agent/logic/runtime_state_assessment.py`, `qa_agent/logic/transition_verifier.py`
- **Classes:** `RuntimeStateAssessment`, `TransitionVerifier`
- **Role:** Verifies structural and visual transitions after each action. Classifies runtime deviations into 6 canonical categories:
  1. `UNEXPECTED_ERROR`
  2. `ROUTE_MISMATCH`
  3. `ELEMENT_UNAVAILABLE`
  4. `STALE_ELEMENT`
  5. `NETWORK_FAILURE`
  6. `MUTATION_DISALLOWED`

### 2.5 Multi-Strategy Adaptive Orchestrator
- **Module:** `qa_agent/logic/multi_strategy_orchestrator.py`
- **Classes:** `MultiStrategyOrchestrator`, `StrategyRanker`, `StrategyRegistry`
- **Role:** Manages the closed-loop recovery lifecycle when deviations occur.
- **Registered Strategies (`StrategyId`):**
  1. `dynamic_settling` (`DynamicSettlingStrategy`) — passive wait/observation without repeating uncertain actions.
  2. `selector_substitution` (`SelectorSubstitutionStrategy`) — verified equivalent selector replacement from `ApplicationCapabilityProfile`.
  3. `ephemeral_obstruction_mitigation` (`ModalDismissalStrategy`) — safe dismissal of verified non-consent modal obstructions.
  4. `alternative_navigation_path` (`AlternativeNavigationStrategy`) — rerouting via discovered application routes.
  5. `alternative_step_fallback` (`AlternativeStepFallbackStrategy`) — safe equivalent action/step fallback within budget.
- **Before a strategy acts (autonomous mode):** `RecoveryAnalyzer` (`recovery_analysis.py`) records what failed, why, and which strategies the evidence supports. The variants in `live_recovery.py` change nothing when the evidence is missing. Recovery counts only when the original postconditions hold against the baseline recorded before the action.
- **Mathematical Ranking Score (`StrategyRanker.rank_candidates`):**
  $$\text{Score} = 0.35 \cdot \text{Benefit} + 0.30 \cdot \text{Confidence} - 0.20 \cdot \text{RiskPenalty} - 0.15 \cdot \text{CostPenalty} - 0.25 \cdot \text{HistoryPenalty}$$
  where `RiskPenalty` is `0.0` (low), `0.4` (medium), or `0.8` (high); `CostPenalty = min(1.0, estimated_cost / 3.0)`; and `HistoryPenalty = 0.3 * prior_attempt_count`.

### 2.6 Defect Classification
- **Module:** `qa_agent/logic/defect_classifier.py`
- **Categories:** functional, navigation, form validation, broken link, UI rendering, JavaScript error, console error, network failure, unexpected state, accessibility.
- **Rule:** One observation makes a suspicion; confirmation needs a repetition or an explicit wrong answer of the site. Test failures, environment problems, policy limits and inconclusive results are reported apart from defects.

### 2.7 Persistence, Lock Fencing, and HMAC Audit Security
- **Module:** `qa_agent/core/database.py`
- **Role:** 
  - Manages durable persistence across **14** SQLite tables (`runs`, `findings`, `pages`, `test_cases`, `test_execution_attempts`, `test_prioritization_history`, `workflow_executions`, `workflow_step_executions`, `workflow_revisions`, `workflow_replanning_decisions`, `workflow_recovery_attempts`, `workflow_adaptive_state`, `workflow_orchestrations`, `execution_lock_audit_log`) configured via `QA_AGENT_DB_URL`.
  - Step-level lock fencing (`verify_execution_lock`) and CAS atomic lease takeover.
  - HMAC-SHA256 audit fingerprinting via `QA_AUDIT_HMAC_KEY` (minimum 32 characters / 256 bits).
  - Raw secrets are never logged or stored in database tables.
  - Write-Ahead Logging (WAL) and 5000ms busy timeout for robust concurrency.

### 2.8 Addresses, Secrets and the Server
- **Addresses:** `logic/safety.py` holds the only rule for addresses (`permitted_addresses`). The browser guard applies it, and so does `logic/guarded_http.py`, through which every request passes that HINSHO sends without a browser: it judges each redirect, connects only to an address that was judged immediately before, drops credentials when the origin changes, and limits size and time. The configured AI provider is the only exception.
- **Secrets:** `RunRequest.secrets()` knows every confidential value of a test. `RunResult.forget_secrets()` removes them before a report or the database is written, `browsering/recordings.py` from HAR files and traces, `traceback_for_log` from the log. Tokens in addresses are removed everywhere.
- **Server:** `exports/http_protection.py` limits the size of requests, sets the security headers, and protects a server without an access key from foreign websites (`Host` and `Origin`). `exports/background_runs.py` checks every request to start a test, whether it comes from the interface, the API or a schedule, and ignores or refuses locations on the server.
- **Running Tests:** A run in progress cannot be deleted or replaced. Shutting the server down asks running tests to stop and stores what they have.

### 2.9 Reports and Web Interface
- **Reports:** `qa_agent/exports/reporting.py` writes every format of a run. The two documents have their own modules: `html_report.py` (with `site_report.py`, `report_page.py` and `flow_graph.py`) and `pdf_report.py`. The HTML report contains its styles, logo and graph and makes no outside requests.
- **Questions about stored runs:** `qa_agent/core/run_queries.py` answers lists, totals and trends, defects across runs, and comparisons from the existing tables. It reads only and needs no additional tables.
- **Web interface:** React and Vite in `frontend/`. `src/pages/` holds one file per screen, `src/features/` the parts they are made of, `src/ui/` and `src/charts/` the design system, `src/styles/tokens.css` every colour, size and distance. `src/api/client.js` is the only place that talks to the server.
- **Live view:** `RunControl` (`run_control.py`) reports stage, page, scenario, step, results and recovery of a running test; the interface shows only what it reports.
- **Identity:** `qa_agent/core/brand.py` holds name, colours and the geometry of the logo. `scripts/generate_brand_assets.py` writes the files in `frontend/public/` from it.

---

## 3. Supported Execution Modes

| Mode | Trigger | Pipeline Description | Output Artifacts |
| :--- | :--- | :--- | :--- |
| **Autonomous Workflow Testing** | `workflow_mode="autonomous"` or `--autonomous` | Site exploration → scenario generation → DAG validation → execution of all scenarios with adaptive recovery → repetition of failures → defect classification (no LLM invocation). | HTML, JSON, Allure, JUnit, SQLite orchestration and revision history. |
| **Exploratory Audit** | `workflow_mode="exploratory"` (Default) | Legacy Phase 1–5 pipeline (uses configured LLM via `AI_PROVIDER` or `HeuristicReasoner` fallback): Broad web crawling, accessibility scoring, passive security checks, baseline pixel visual comparison. | HTML, JSON, Allure, JUnit, visual comparison diffs. |

---

## 4. Concurrency and Resource Model

- **Browser Concurrency:** Guarded at the FastAPI server level via an in-process `asyncio.Semaphore(max_concurrent)`. Rapid inbound requests queue gracefully rather than exhausting browser memory.
- **Background Runs:** `POST /api/runs/start` queues at most `QA_MAX_QUEUED_RUNS` runs behind the same semaphore. `RunControl` (`run_control.py`) carries progress and cancellation. A cancelled run stops between actions, never within one, and stores what it has. The registry lives in memory.
- **Sequential Step Integrity:** Within any single workflow execution, Playwright actions are strictly sequential. Parallel browser dispatch within a single execution is prohibited.
- **SQLite Concurrency:** SQLite file connections operate under `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;`.

---

## 5. Containerized Architecture (Docker)

The application supports single-container deployment via `Dockerfile` (multi-stage build) and `compose.yaml`:

- **Build Isolation:** Stage 1 (`node:20-alpine`) executes `npm ci && npm run build` using `frontend/package-lock.json`. Stage 2 (`python:3.12-slim`) installs Python dependencies, matches Chromium revision to the installed `playwright` wheel, copies `frontend/dist`, and excludes `.env`, `.git`, `.venv`, tests, and local databases via `.dockerignore`.
- **Non-Root Security:** Runs as `qaagent` (`UID 10001`) with `cap_drop: [ALL]`, `no-new-privileges:true`, `init: true`, `shm_size: "1gb"`, and `127.0.0.1` loopback port binding (`127.0.0.1:${QA_PORT:-8080}:8080`). Chromium's own sandbox needs unprivileged user namespaces, which Docker's default seccomp profile does not allow: in the container it is off, HINSHO logs that, and the container is the boundary. Where the system offers it, the sandbox is on. `stop_grace_period: 30s` lets a running test end and be stored.
- **Persistent Storage Volumes:**
  - `qa_agent_data` -> `/app/data` (`QA_AGENT_DB_URL=sqlite:////app/data/qa_agent_runs.sqlite`)
  - `qa_agent_artifacts` -> `/app/artifacts` (`QA_OUTPUT_DIR=/app/artifacts`, `QA_BASELINE_DIR=/app/artifacts/baseline`)
- **Host Networking Bridge & SSRF Boundary:** Uses `extra_hosts: ["host.docker.internal:host-gateway"]` without `network_mode: host`. `validate_network_target_safety()` enforces fail-closed blocking on `host.docker.internal` / `gateway.docker.internal` unless explicitly permitted per exact `host:port` via `QA_ALLOWED_HOST_TARGETS`, blocks host-gateway admin routes (`/admin`, `/actuator`, `/metrics`, `/phpmyadmin`, etc.), filters private RFC1918/CGNAT/ULA and DNS-rebound internal IPs, and blocks cloud metadata endpoints across IPv4, IPv6-mapped, and integer/hex literal forms. `WorkflowNetworkInterceptor` judges every HTTP `3xx` `Location` header before Chromium follows it, and `guarded_urlopen()` does the same for requests without a browser, such as those of the API tests.

---

## 6. Release Scope & Known Limitations

- **Database Support:** SQLite (14 tables, WAL mode via `QA_AGENT_DB_URL`) is fully verified across unit, live Playwright, and Docker persistence tests. **PostgreSQL remains UNVERIFIED.**
- **Concurrency:** `QA_MAX_CONCURRENT_RUNS` coordinates runs within a single process via `asyncio.Semaphore` (not distributed/multi-worker locking).
- **Autonomous Scope:** `<canvas>` content, frames of other origins, drag and drop, uploads, CAPTCHA, multi-factor or third-party sign-in and pop-up windows are not tested. Clickable elements without a role are followed only when they form a menu. Wording rules cover English and common words of Spanish, French, German, Italian and Portuguese; elsewhere structure alone decides.
- **AI Usage:** Autonomous mode does not call external LLMs; optional LLM providers (`OpenAI`, `Anthropic`, `Google`, `openai_compatible`) are invoked by exploratory planning/enrichment and run chat.
- **API Authentication & Dashboard UX:** `POST /api/runs` and `POST /api/workflows/autonomous` validate target URLs upfront (HTTP `400` on unsafe/SSRF/destructive targets) and enforce `X-QA-API-Key` when `QA_API_KEY` is configured. Without a key, `/api/*` answers only under local names and refuses changes sent by other websites. The web interface asks for the key and keeps it in the session storage of the browser tab. There are no user accounts; multi-user deployments should place an authenticating reverse proxy or BFF session layer in front of the UI rather than embedding static keys in frontend assets.
- **Quarantine Policy:** Ambiguous post-dispatch exceptions and timeouts transition to `QUARANTINED` status without automatic replay; operators must inspect and authorize maintenance recovery explicitly.

