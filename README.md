<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="frontend/public/brand/hinsho-logo-on-dark.svg">
    <img src="frontend/public/brand/hinsho-logo-on-light.svg" alt="HINSHO" height="44">
  </picture>
</p>

# HINSHO – Autonomous AI Software Testing Platform

*Autonomous Intelligence. Adaptive Testing.*

An enterprise-grade autonomous software testing platform with universal website capability discovery, domain-agnostic workflow synthesis, DAG-based Playwright browser automation, and closed-loop multi-strategy adaptive recovery.

---

## 1. Overview, Stack & Architecture

Traditional scripted UI tests break whenever DOM selectors drift, while basic website crawlers cannot synthesize goal-oriented workflows or recover safely from runtime obstructions. **HINSHO** inspects live web applications, discovers interactive capabilities without hardcoded schemas, synthesizes DAG-validated workflows, executes them in Playwright Chromium with runtime safety gates, and generates multi-format reports and visual evidence.

> [!NOTE]
> HINSHO is the name of the product. Technical identifiers keep their earlier form so that existing installations, scripts and integrations go on working: the Python package `qa_agent`, the command `qa-agent`, the environment variables `QA_*`, the API routes, the database and the container names.

### Technology Stack

- **Backend:** Python 3.11+ (`3.12` verified), FastAPI, Uvicorn
- **Browser Automation:** Playwright (Chromium)
- **Database:** SQLite (`WAL` mode enabled, 14 tables)
- **Frontend:** React 18, React Router, Vite
- **Containerization:** Docker, Docker Compose v2+

### Core Features

- **Website Understanding:** Explores the site from one URL and models every page it opens: roles, accessible names, labels, forms, tables, lists, dialogs, menus, frames of the same site and shadow DOM. Pages are classified by weighted evidence; `unknown` is a valid answer.
- **Capability Discovery:** Presses only controls that are recognisably harmless to learn what they reveal, follows multi-step forms with synthetic data without submitting them, and records where each capability was seen.
- **Scenario Generation:** Derives positive and negative scenarios (navigation, validation, search, sign-in, dialogs, tabs, pagination, sorting, error handling, session) from what was actually found. Each one is a validated DAG with preconditions, expected results and a risk classification.
- **Evidence-Based Recovery:** The 5 recovery strategies (dynamic settling, selector substitution, obstruction handling, alternative navigation, alternative step) act only after an analysis of why a step failed, and count as successful only when the original expectation is met.
- **Defect Classification:** Separates confirmed and suspected defects from test, environment and policy problems. A defect is confirmed only when it was observed repeatedly or the site itself reported the wrong result.
- **Background Runs:** Runs can be started, followed and cancelled from the dashboard or the API.
- **Safety-First Runtime Safety Gate:** Non-read-only mutations are blocked unless `allow_mutations=True` is explicitly authorized. Destructive routes (`/delete`, `/drop`, `/purge`) and SSRF/metadata/private-network targets are automatically intercepted. Payments, orders, deletions and new passwords stay blocked at the network even with that permission.
- **Uncertain-Action Permanent Quarantine:** Ambiguous post-dispatch timeouts transition to `QUARANTINED` status and are never automatically replayed.
- **Lock Ownership Fencing:** Step-level execution lock verification in SQLite guarantees that stale controllers lose dispatch privileges upon lease expiration.
- **HMAC-SHA256 Audit Security:** Maintenance lock takeovers are recorded with keyed cryptographic fingerprints using `QA_AUDIT_HMAC_KEY`. Raw secrets are never stored or logged.
- **Web Interface:** Overview of all runs with trends, guided start of a test, live view of a running test, website discovery, scenarios with their workflow, adaptive execution, a list of defects across all runs, reports, schedules and settings. Dark and light theme, usable from a phone to a wide screen. Every figure comes from the stored runs.
- **Multi-Format Export Suite:** Automatically produces HTML reports, JSON summaries, Allure bundles, JUnit XML, Excel spreadsheets, CSV data, and PDF exports. The HTML report makes no outside requests. Downloaded, it is one file with its screenshots inside, which can be passed on and read offline.

### Execution Modes

1. **Autonomous Mode (`workflow_mode="autonomous"`):**
   - **Pipeline:** Site Exploration → Page and Capability Model → Optional Sign-In and Exploration Behind It → Scenario Generation → DAG Validation → Execution of All Scenarios with Adaptive Recovery → Repetition of Failures in a Fresh Session → Defect Classification → Report → SQLite Persistence.
   - **Behavior Note:** Works by rules and observation and does **not** invoke an LLM or any other hosted service. `timeout_seconds` (default 300) is the budget of the whole run; what did not fit is listed as not run.
2. **Exploratory Mode (`workflow_mode="exploratory"`, Legacy):**
   - **Pipeline:** Browser Crawling (`PlaywrightBrowser`) → AI/Heuristic Planning → Passive/Active Security, Accessibility, Performance & Visual Baseline Audits → Functional Execution → Coverage Analysis → Evidence & Report Generation.
   - **Behavior Note:** Uses configured LLM providers (`AI_PROVIDER`) or the local `HeuristicReasoner` fallback for test planning, finding enrichment, and `/api/runs/{run_id}/chat`.

### Repository Structure

- `qa_agent/core/`: Data models (`models.py`), SQLite persistence & HMAC lock auditing (`database.py`), questions about stored runs (`run_queries.py`), product identity (`brand.py`), environment config (`env.py`), redaction, URL validation.
- `qa_agent/browsering/`: Playwright browser crawler (`browser.py`), functional step executor (`functional_executor.py`), and the autonomous mode's site exploration: page analysis (`page_probe.py`, `page_analyzer.py`), explorer (`site_explorer.py`), readiness check (`interactivity.py`), element resolution (`element_resolver.py`), isolated sessions (`sessions.py`).
- `qa_agent/logic/`: Autonomous pipeline (`autonomous_service.py`, `site_test_pipeline.py`, `scenario_generator.py`, `scenario_runner.py`, `observable_conditions.py`, `recovery_analysis.py`, `live_recovery.py`, `defect_classifier.py`, `network_guard.py`, `run_control.py`, `capability_discovery.py`, `workflow_execution_engine.py`, `runtime_state_assessment.py`, `adaptive_workflow_planner.py`, `adaptive_execution_controller.py`, `workflow_recovery_manager.py`, `multi_strategy_orchestrator.py`), safety/SSRF guards (`safety.py`), exploratory planner/reasoner/coverage (`planner.py`, `reasoning.py`, `coverage.py`).
- `qa_agent/orchestration/`: Unified run entrypoint (`agent.py`).
- `qa_agent/testing/`: Exploratory audit checks (a11y, API, authz, load, performance, visual diff, security probes).
- `qa_agent/exports/`: FastAPI server (`server.py`), multi-format report generator (`reporting.py`, with `html_report.py` and `pdf_report.py` for the two documents), history, chat, scheduler, integrations.
- `frontend/`: React + Vite interface: `src/pages/` (one file per screen), `src/features/` (what the screens are made of), `src/ui/` and `src/charts/` (design system), `src/styles/` (tokens and styles), `public/` (logo files and icons), and the production bundle (`dist/`).
- `tests/`: Pytest suites (`2139` tests), controlled HTML archetype fixtures (`tests/fixtures/html/`), and 16 small websites with known content and planted defects (`controlled_sites.py`, `held_out_sites.py`).
- `scripts/benchmark_controlled_sites.py`: Measures the autonomous mode against those websites. `scripts/generate_brand_assets.py` writes the logo files from `qa_agent/core/brand.py`.
- `docs/`: Architecture (`ARCHITECTURE.md`), traceability, recovery, and release readiness reports.
- `Dockerfile`, `compose.yaml`, `.env.example`, `.env.docker.example`: Container and environment configuration.

---

## 2. Installation & Quick Start

Two officially supported installation methods are provided:

---

### Option 1: Install from Source

#### Prerequisites
- Python 3.11+ (`3.12` verified cleanly with all dependencies)
- Node.js 20+ and npm (required to build the web interface from a fresh repository clone)

#### Installation

```powershell
# 1. Clone the repository and enter workspace
cd "D:\Autonomous AI Software Testing Agent"

# 2. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\Activate.ps1

# 3. Install Python dependencies and package in editable mode
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e .

# 4. Install Playwright Chromium browser binary
python -m playwright install chromium

# 5. Install frontend dependencies and build the React production bundle
npm ci --prefix frontend
npm run build --prefix frontend

# 6. Create your local environment file (optional)
cp .env.example .env

# 7. Start HINSHO: the API server with its web interface
python -m qa_agent serve --port 8080
```

Open your browser to `http://127.0.0.1:8080` (HINSHO), `http://127.0.0.1:8080/docs` (OpenAPI docs), or `http://127.0.0.1:8080/health` (health check).

> [!TIP]
> On managed Windows environments where execution under `%LOCALAPPDATA%\ms-playwright` is restricted, install Playwright beside the Python package:
> ```powershell
> $env:PLAYWRIGHT_BROWSERS_PATH = "0"
> python -m playwright install chromium
> ```

---

### Option 2: Install with Docker

Docker installation bundles the Python 3.12 runtime, FastAPI backend, compiled React frontend, Playwright Python package, matching Chromium headless shell, OS libraries, and SQLite into a single non-root container. **No Python, Node.js, npm, or Playwright installation is required on your host machine.**

#### Prerequisites
- Docker Desktop (Windows / macOS) or Docker Engine with Docker Compose v2+ (Linux)

#### Quick Start

```bash
# 1. Copy the Docker environment template
cp .env.docker.example .env

# 2. Edit .env to set optional AI keys or distinct CSPRNG security secrets (optional for local runs)

# 3. Build and start the container
docker compose up --build -d
```

Open your browser to:
- **HINSHO:** `http://127.0.0.1:8080`
- **Interactive OpenAPI Docs:** `http://127.0.0.1:8080/docs`
- **Health Endpoint:** `http://127.0.0.1:8080/health`

#### Docker Lifecycle Commands

| Task | Command |
| :--- | :--- |
| **Start / Build** | `docker compose up --build -d` |
| **Check health & status** | `docker compose ps` and `curl http://127.0.0.1:8080/health` |
| **Graceful shutdown (preserves data)** | `docker compose down`. A running test finishes its current action and is stored as cancelled, for which it has up to 30 seconds |
| **View live logs** | `docker compose logs -f qa-agent` |
| **Rebuild image cleanly** | `docker compose build --no-cache && docker compose up -d` |
| **Update application** | `git pull && docker compose up --build -d` |

> [!WARNING]
> **Never** use `docker compose down -v` for normal shutdown—it permanently destroys the `qa_agent_data` and `qa_agent_artifacts` named volumes containing your SQLite database, reports, and screenshots. Use `docker compose down` or `docker compose stop` to preserve data.

#### Docker Architecture & Persistent Volumes

- **Multi-Stage Build (`Dockerfile`):** Stage 1 (`node:20-alpine`) runs `npm ci && npm run build` to produce `frontend/dist`. Stage 2 (`python:3.12-slim`) installs `requirements.txt`, installs `qa_agent`, runs `playwright install-deps chromium` and `playwright install chromium` so Python Playwright and Chromium revisions match, and runs as unprivileged user `qaagent` (`UID 10001`).
- **Named Volumes (`compose.yaml`):**
  - `qa_agent_data` -> `/app/data`: Stores SQLite database (`qa_agent_runs.sqlite`) and WAL files (`-wal`, `-shm`).
  - `qa_agent_artifacts` -> `/app/artifacts`: Stores HTML/JSON/PDF/XLSX/JUnit/Allure reports, screenshots, videos, HAR traces, schedules, and visual baselines (`QA_BASELINE_DIR=/app/artifacts/baseline`).
- Stopping, removing, and recreating containers via `docker compose down && docker compose up -d` preserves all SQLite runs, orchestration history, reports, and screenshots.

#### Accessing Local Host Websites from Docker (`localhost` vs `host.docker.internal`)

> [!IMPORTANT]
> Inside the container, `http://localhost:<port>` refers to the **container itself**, not your host machine.
>
> For defense-in-depth, access to `host.docker.internal` / `gateway.docker.internal` is **disabled (fail-closed) by default**.
>
> To test a specific application running on your host machine:
> 1. Ensure your host target app binds to `0.0.0.0` (or the Docker bridge IP), not exclusively `127.0.0.1`.
> 2. Explicitly allowlist **only** that host and port in `.env`:
>    `QA_ALLOWED_HOST_TARGETS=host.docker.internal:<port>`
>    and apply it with `docker compose up -d`.
> 3. Submit **`http://host.docker.internal:<port>/`** as the application URL in HINSHO or through the API.

- `compose.yaml` configures `extra_hosts: ["host.docker.internal:host-gateway"]` without enabling `network_mode: host`.
- **Platform Notes:** Works natively on Docker Desktop (Windows/macOS) and Docker Engine 20.10+ on Linux. Host firewall rules (Windows Defender / `ufw`) must permit inbound traffic from the container bridge subnet to the host target port.
- **Security Preserved:** Allowlisting one host port does **not** expose other host ports, private RFC1918/CGNAT IPs, DNS-rebound internal targets, cloud metadata endpoints (`169.254.169.254`, `::ffff:169.254.169.254`, integer/hex IP literals, `metadata.google.internal`), host admin routes (`/admin`, `/actuator`, `/metrics`, `/phpmyadmin`, etc.), or 3xx HTTP redirects to restricted destinations. Redirect chains are inspected via Playwright before Chromium follows them.

#### Backup and Restore (Persistent Data Safety)

> [!CAUTION]
> Stopping and recreating containers with `docker compose down && docker compose up -d` preserves data.
> Running **`docker compose down -v`** permanently deletes the `qa_agent_data` and `qa_agent_artifacts` volumes!

**Docker Named Volume Backup** (stop the container first so SQLite WAL state is quiescent):

```bash
docker compose stop
docker run --rm -v qa_agent_data:/data -v "${PWD}/backups:/backup" alpine \
  tar czf /backup/qa_agent_data_$(date +%Y%m%d_%H%M%S).tar.gz -C /data .
docker run --rm -v qa_agent_artifacts:/artifacts -v "${PWD}/backups:/backup" alpine \
  tar czf /backup/qa_agent_artifacts_$(date +%Y%m%d_%H%M%S).tar.gz -C /artifacts .
docker compose up -d
```

**Docker Named Volume Restore:**

```bash
docker compose stop
docker run --rm -v qa_agent_data:/data -v "${PWD}/backups:/backup" alpine \
  sh -c "rm -rf /data/* && tar xzf /backup/<data_backup>.tar.gz -C /data"
docker run --rm -v qa_agent_artifacts:/artifacts -v "${PWD}/backups:/backup" alpine \
  sh -c "rm -rf /artifacts/* && tar xzf /backup/<artifacts_backup>.tar.gz -C /artifacts"
docker compose up -d
```

**Source Installation SQLite Backup:**

```powershell
# With server stopped, create a consistent SQLite backup copy (include -wal/-shm if present, or use sqlite3 .backup):
.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('qa_agent_runs.sqlite'); dst=sqlite3.connect('qa_agent_runs.backup.sqlite'); src.backup(dst); dst.close(); src.close()"
```

#### Container Security Model

- Runs strictly as non-root `qaagent` (`uid=10001`) with `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`.
- Runs Chromium in its own sandbox only where the system allows unprivileged user namespaces. Docker's default seccomp profile does not, so in this container tested websites run without that sandbox, and HINSHO says so once in the log. The container is the boundary then: unprivileged user, no capabilities, no new privileges, Docker's seccomp filter. Do not mount folders of the host into it beyond the two volumes.
- Allocates `shm_size: "1gb"` and `init: true` so Chromium does not crash on `/dev/shm` exhaustion or leak zombie child processes.
- Port `8080` binds exclusively to `127.0.0.1` on the host (`127.0.0.1:${QA_PORT:-8080}:8080`).
- `.dockerignore` prevents `.env`, `.git`, `.venv`, dev SQLite files, and `artifacts/` from entering the image layers.

#### Docker Troubleshooting & Known Limitations

- **Chromium Startup Crashes / Bus Errors:** Ensure `shm_size: "1gb"` remains configured in `compose.yaml`. 
- **"This system offers no sandbox for Chromium" in the log:** Not an error, tests run normally. Chromium could not create its sandbox, which is usual in containers and on some Linux systems (AppArmor restrictions of user namespaces). With a seccomp profile that allows user namespaces, Chromium uses its sandbox in the container too; that opens a part of the kernel to the container which Docker keeps closed otherwise, so decide which of the two you prefer.
- **Port Conflict on `8080`:** Set `QA_PORT=8081` in `.env`, then restart with `docker compose up -d`.
- **HTTP `403` From the API:** A server without an access key answers only under local names and accepts changes only from its own pages. Set `QA_API_KEY`, or list the public address in `QA_CORS_ORIGINS`.
- **HINSHO Asks for an Access Key:** `QA_API_KEY` is set in `.env`. Enter that key; the browser tab keeps it until it is closed. Leave `QA_API_KEY` blank for single-user local access. There are no user accounts: everyone with the key may do everything, so multi-user deployments should place an authenticating reverse proxy or BFF session layer in front of the app. Never embed the key into frontend bundles.
- **Known Limitations:** `QA_MAX_CONCURRENT_RUNS` enforces an in-process `asyncio.Semaphore` inside the single container worker (not global multi-container coordination). SQLite (14 tables, WAL mode) is the sole verified database backend; PostgreSQL remains **UNVERIFIED**. Only headless Chromium execution is supported inside the container (`QA_AGENT_HEADLESS=true`).

---

## 3. Environment & Security Configuration

Copy the example configuration to `.env`:

```powershell
cp .env.example .env
```

### Cryptographic Key Generation

To generate cryptographically secure 256-bit random keys for maintenance and HMAC auditing:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

> [!IMPORTANT]
> The system enforces a minimum key length of 32 characters. However, a predictable 32-character string has near-zero cryptographic entropy. Always generate production keys using `secrets.token_hex(32)`.

### Key Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `QA_AGENT_DB_URL` | `sqlite:///qa_agent_runs.sqlite` | SQLite database URI (`qa_agent/core/database.py`). Supports `:memory:` for ephemeral sessions. |
| `QA_OUTPUT_DIR` | `artifacts` | Directory where generated reports, screenshots, and schedules are stored (`cli.py`, `server.py`). |
| `QA_BASELINE_DIR` | `baseline` | Directory for visual regression baseline images (`qa_agent/testing/visual.py`). |
| `QA_FRONTEND_DIST` | `frontend/dist` | Optional path override for the compiled React bundle (`server.py`). |
| `QA_MAX_CONCURRENT_RUNS`| `2` | In-process `asyncio.Semaphore` guard for simultaneous browser runs (`server.py`). |
| `QA_MAX_QUEUED_RUNS` | `10` | Background runs that may wait or run at the same time; further ones are answered with HTTP `429` (`background_runs.py`). |
| `QA_CORS_ORIGINS` | `http://localhost:8080` | Comma-separated pages of other servers that may use the API, and public addresses of this server when it has no access key (`server.py`, `http_protection.py`). Its own pages need no entry. `*` permits every website and switches the protection against foreign websites off. |
| `QA_API_KEY` | — | Optional shared secret required via `X-QA-API-Key` header on all `/api/*` calls (`server.py`). The web interface asks for it. Without it, the API answers only under local names and addresses, and refuses changes that come from other websites. |
| `QA_VERIFICATION_DATABASES` | — | Comma-separated database addresses that `database_verifications` of a run may use (`background_runs.py`). Runs started through the server cannot use any other. |
| `QA_MAINTENANCE_KEY` | — | Master authorization secret for forced lock takeover and quarantine recovery (`database.py`). |
| `QA_AUDIT_HMAC_KEY` | — | Dedicated 256-bit HMAC key for immutable audit logging (`database.py`). Must be distinct from `QA_MAINTENANCE_KEY`. |
| `QA_MAINTENANCE_KEY_ID` | `default-operator` | Non-secret credential version identifier for audit attribution (`database.py`). |
| `QA_STRICT_SECURITY_CONFIG`| `0` | Set to `1` or `true` to fail-closed if `QA_AUDIT_HMAC_KEY` is omitted (`database.py`). |
| `QA_ALLOWED_HOST_TARGETS` | — | Comma-separated `host:port` allowlist required for Docker `host.docker.internal` targets (`safety.py`; empty = blocked). |
| `QA_MUTATION_TARGETS` | — | Comma-separated websites where runs may change data, with `*` as wildcard, e.g. `staging.example.com,*.test.example.com` (`safety.py`). The server refuses the permission everywhere else, except on local addresses. Empty: whoever starts a run decides. |
| `AI_PROVIDER` / `AI_MODEL` / `AI_API_KEY` | — | Optional LLM config for exploratory mode & run chat (`env.py`). Supports `openai`, `anthropic`, `google`, `openai_compatible`. |
| `QA_TARGET_URL` | — | Target URL fallback used by CI workflow dispatch (`target_url.py`, `.github/workflows/`). |

*(Note: `headless` execution is configured per `RunRequest` payload and defaults to `true` in `models.py`; `QA_AGENT_HEADLESS` in `.env.docker.example` / `compose.yaml` documents container headless expectation rather than being read directly by Python.)*

### Production Security Checklist

1. Set a strong `QA_API_KEY` whenever exposing the dashboard/API beyond single-user `127.0.0.1` access (verified in constant time via `hmac.compare_digest`).
2. Generate distinct CSPRNG 256-bit values for `QA_MAINTENANCE_KEY` and `QA_AUDIT_HMAC_KEY`, and enable `QA_STRICT_SECURITY_CONFIG=1`.
3. Keep `QA_ALLOWED_HOST_TARGETS` empty unless actively testing an authorized local service via `host.docker.internal:<port>`.
4. List your isolated test systems in `QA_MUTATION_TARGETS`, so that no run can get permission to change data anywhere else.
5. Put HTTPS in front of the server when it is reached over a network. The access key travels with every request.
6. Use separate test accounts. HINSHO removes the passwords, keys and cookies it knows from reports, logs, database and recordings, but a screenshot shows what the website shows.
7. Restrict who can read the results folder. Schedules keep the credentials of their tests there, because each start needs them.

---

## 4. Running HINSHO

### A. Starting the Server & Web Interface

```powershell
python -m qa_agent serve --port 8080
```

Open your browser to:
- **HINSHO:** `http://localhost:8080`
- **Interactive OpenAPI Docs:** `http://localhost:8080/docs`

| Screen | What it is for |
| :--- | :--- |
| Overview | State of all tests: results, defects, trends, websites, recent activity |
| New Test | Start a test: address, kind of test, options, account, permissions |
| Test Runs | All runs with search, filters and sorting; each run opens with its full result, or live while it is in progress |
| Schedules | Repeat a test at a fixed interval |
| Website Discovery | Pages, elements, capabilities and structure of a tested website |
| Test Scenarios | Scenarios with their steps, dependencies, checks and evidence |
| Adaptive Execution | Failed steps, their analysis and what recovery achieved |
| Bugs | Defects and findings of all runs, separated into confirmed, suspected and unverified |
| Reports | Result of a run, comparison with the previous one, and all exports |
| Settings | Appearance, defaults for new tests, access key, setup of the server |

Press `Ctrl K` (`⌘ K`) to search screens, runs and websites.

---

### B. Command-Line Interface (CLI)

#### 1. Autonomous Workflow Mode (Phase 7 Pipeline)
Explores the site, derives scenarios from what it finds, and executes them with adaptive recovery:

```powershell
python -m qa_agent run request.json --autonomous --output artifacts
# Or explicitly specify workflow mode:
python -m qa_agent run request.json --workflow-mode autonomous --output artifacts
```

#### 2. Exploratory Audit Mode (Legacy Pipeline)
Performs broad application crawling, accessibility scoring, passive security audits, and visual baseline comparison:

```powershell
python -m qa_agent run request.json --output artifacts
# Or explicitly specify workflow mode:
python -m qa_agent run request.json --workflow-mode exploratory --output artifacts
```

#### Example `request.json`
```json
{
  "url": "http://localhost:3000",
  "application_name": "E-Commerce Application",
  "workflow_mode": "autonomous",
  "allow_mutations": false,
  "headless": true,
  "max_pages": 15,
  "excluded_paths": ["/admin"],
  "test_priorities": ["search", "registration form"],
  "timeout_seconds": 300
}
```

`excluded_paths` are never opened. `test_priorities` moves matching scenarios to the front. Forms are submitted with valid data only when `allow_mutations` is `true`; forms recognised as payment, deletion, account closing or password change are never submitted. Recognition relies on wording and structure, so use `allow_mutations` only on test systems whose data may be lost.

#### Testing an API

An exploratory run also tests the operations of an OpenAPI description in JSON format:

```json
{
  "url": "https://staging.example.com",
  "workflow_mode": "exploratory",
  "api_documentation_url": "https://staging.example.com/openapi.json",
  "api_base_url": "https://api.staging.example.com",
  "api_headers": {"Authorization": "Bearer <token of a test account>"},
  "allow_api_mutations": false
}
```

- The description, the servers it names and every redirect are checked before they are contacted. Private networks, cloud metadata and everything other than HTTP and HTTPS are refused. The computer that runs HINSHO is reached only if you entered an address on it.
- `api_headers` and writing requests go only to servers you entered: the website, `api_base_url`, or the host of the description. A server that only the description names gets reading requests without credentials.
- With `allow_api_mutations`, `POST`, `PUT` and `PATCH` are sent. `DELETE` and operations that announce a payment, a deletion or a new password are never sent.

---

## 5. API Endpoints

### Execute Autonomous Workflow (`POST /api/workflows/autonomous`)
Explores a target URL, derives scenarios and executes them, and answers when the run has finished. Invalid, SSRF, cloud-metadata, private-IP, unallowlisted host-gateway, and destructive target URLs are rejected upfront with HTTP `400`:

```bash
curl -X POST http://localhost:8080/api/workflows/autonomous \
  -H "Content-Type: application/json" \
  -d '{"url": "http://localhost:3000", "headless": true}'
```

Response:
```json
{
  "run_id": "run_a1b2c3d4e5f6",
  "execution_id": "exec_9876543210ab",
  "status": "completed",
  "workflow_mode": "autonomous",
  "pages_explored": 7,
  "test_cases": 36,
  "findings": 0,
  "report_url": "/api/runs/run_a1b2c3d4e5f6/report",
  "orchestration_url": "/api/workflows/executions/exec_9876543210ab/orchestration"
}
```

### Start Standard Run (`POST /api/runs`)
Supports both `workflow_mode: "autonomous"` and `workflow_mode: "exploratory"`. Target URLs undergo the same upfront SSRF, host-gateway, and destructive-route validation (returning HTTP `400` on unsafe URLs), and raw request payloads containing credentials are never persisted to package files. Values of the wrong kind or out of range are refused with HTTP `400`, an existing `run_id` with `409`, further runs with `429` when the queue is full, and bodies over 5 MB with `413`. `db_url`, `axe_script_path` and `baseline_dir` name places on the server and are ignored here; the command line uses them:
```bash
curl -X POST http://localhost:8080/api/runs \
  -H "Content-Type: application/json" \
  -d '{"url": "http://localhost:3000", "workflow_mode": "autonomous"}'
```

### Run in the Background (`POST /api/runs/start`)
Takes the same body as `POST /api/runs`, but answers at once with HTTP `202`, the `run_id` and a `progress_url`:

| Endpoint | Purpose |
| :--- | :--- |
| `GET /api/active-runs` | Runs that are waiting or in progress |
| `GET /api/runs/{run_id}/progress` | Stage, counters and recent events |
| `POST /api/runs/{run_id}/cancel` | Stops the run after its current action and keeps the results so far |

Progress is held in memory and is lost when the server restarts; finished results are stored.

### Questions About Stored Runs

| Endpoint | Purpose |
| :--- | :--- |
| `GET /api/runs?limit=…` | Runs with their figures; `offset`, `q`, `status`, `mode`, `site`, `sort` and `order` narrow and arrange them, `X-Total-Count` holds the number of matches |
| `GET /api/insights?days=…` | Totals, trends, severities and websites of a period (`0` = all time), with the period before it |
| `GET /api/defects` | Defects and findings of all runs, with filters and the runs in which each was seen first and last |
| `GET /api/runs/{run_id}/comparison` | What is new, still there or gone since the previous run of the same website in the same mode |
| `GET /api/system` | Version, limits and setup of the server, without secrets |
| `DELETE /api/runs/{run_id}`, `DELETE /api/runs` | Delete one run or all stored runs, with their reports and evidence. Visual baselines, schedules and everything else in the results folder stay. A run in progress has to be cancelled first (HTTP `409`) |

### Query Orchestration History (`GET /api/workflows/executions/{execution_id}/orchestration`)
Retrieves candidate strategy rankings, execution attempts, applied revisions, and quarantine status.

---

## 6. Testing & Quality Assurance

Run the comprehensive regression suite:

```powershell
# Once: install what the tests need in addition (pytest and the HTTP client of the API tests)
pip install -e ".[full,test]"

# Run all test suites
.venv\Scripts\python.exe -m pytest tests/ -q

# Run specific integration tests
.venv\Scripts\python.exe -m pytest tests/test_phase_7_3_8_pipeline_unification.py -v
```

Measure the autonomous mode on the controlled websites. `--held-out` selects the sites that were written after the engine, and `--source` measures another copy of the project for comparison:

```powershell
.venv\Scripts\python.exe scripts/benchmark_controlled_sites.py --jobs 4 --output benchmark.json
```

Build the production bundle of the web interface:

```powershell
npm run build --prefix frontend
```

---

## 7. Known Limitations, Dependencies & Licensing

### Known Limitations
- **Verified Database Backend:** SQLite (14 tables, `WAL` mode, and `5000ms` busy timeout via `QA_AGENT_DB_URL`) is the sole verified persistence backend. **PostgreSQL remains UNVERIFIED** and unsupported for release until live integration testing is completed.
- **Process-Local Concurrency:** `QA_MAX_CONCURRENT_RUNS` enforces an in-process `asyncio.Semaphore` inside a single server worker; multi-worker / multi-container horizontal locking is not provided.
- **Autonomous Mode Scope:** Coverage is always a sample of what was discovered; the report lists what was not tested. Not supported: content drawn on `<canvas>`, frames of other origins, drag and drop, file uploads, CAPTCHA, multi-factor or third-party sign-in, and pop-up windows. Verified on controlled sites only, with React as the only framework actually installed; Vue, Angular and Next.js have not been tested. See [the implementation report](docs/UNIVERSAL_WEBSITE_ADAPTABILITY_IMPLEMENTATION_REPORT.md) for measurements.
- **Permission to Change Data (`allow_mutations`):** Forms are sent with test data, and exploratory runs also press up to three buttons on each page that look harmless and create, change and delete a record of their own. Buttons, forms and requests that announce a payment, a deletion, a new password or the end of the session are left out in both modes. This judgement relies on wording, structure and addresses: an action that announces nothing cannot be recognised. Whether a website is a test system is what the person who starts the run says, unless `QA_MUTATION_TARGETS` lists the permitted ones. Give this permission only for isolated test systems whose data may be lost. Without it, forms are sent only on local addresses that are not marked as production.
- **Limits of the Network Guard:** WebSocket messages are judged by the operation they name; binary messages and messages that name none pass, and so do messages that a web worker of the website sends to its own server. Tested pages have to do without `SharedWorker`, `WebSocketStream`, WebRTC, WebTransport, `fetchLater` and preloading, because their requests cannot be checked. Pictures, styles, scripts and fonts of other public servers are loaded. Firefox and WebKit are checked in advance and recorded afterwards, while Chromium asks before every redirect. With a proxy between HINSHO and the website, names are resolved by the proxy.
- **Secrets in Results:** Known passwords, header values, webhook addresses, cookies and tokens in addresses are removed before anything is stored. A secret that HINSHO does not know and that a website shows as ordinary text cannot be recognised. Results stored by earlier versions may still contain test passwords in the database, HAR files and traces; delete those runs or change the test passwords.
- **LLM Usage:** Autonomous mode operates without invoking an LLM. Optional LLM providers (`AI_PROVIDER`: `openai`, `anthropic`, `google`, `openai_compatible`) and heuristic fallbacks are used by the exploratory pipeline and `/api/runs/{run_id}/chat`.
- **One Shared Access Key:** When `QA_API_KEY` is configured, API endpoints enforce constant-time `X-QA-API-Key` validation and the web interface asks for the key. There are no user accounts or roles; use an authenticating reverse proxy / BFF session architecture for multi-user deployments, and never embed keys into frontend builds.
- **Font of the Web Interface:** Inter is loaded from Google Fonts when there is a connection; without one the font of the system is used. Reports never load anything.
- **Docker Browser Mode & Host Firewall:** Containerized runs support headless Chromium only, and native Linux host-gateway firewall behavior (`ufw`/iptables) has not been live-tested.
- **Host Target Boundary:** Accessing host services from Docker requires explicit per-port opt-in via `QA_ALLOWED_HOST_TARGETS`; admin routes on `host.docker.internal` and arbitrary private/metadata IPs remain blocked.

### Project License & Third-Party Notices
- **Project License:** Released under the [MIT License](LICENSE). The MIT license covers this project's source code and does **not** alter or replace the license terms of third-party dependencies.
- **Third-Party Inventory:** See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the verified Python and frontend dependency license table.
- **Dependency License Summary:** Core Python dependencies use `MIT`, `BSD-3-Clause`, `Apache-2.0`, `MIT-CMU`, and `LGPL-3.0-only` (`fpdf2`); optional `psycopg2-binary` uses `LGPL with exceptions`. Frontend packages use `MIT` (plus `ISC`, `Apache-2.0`, `CC-BY-4.0`, `BSD-3-Clause` in transitive lockfile entries).

---

## 8. Architecture Documentation

For complete architectural specifications, state deviation taxonomy, and DAG scheduler mechanics, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
