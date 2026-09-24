# Nexora QA

A safety-first autonomous web-application testing platform. It uses an OpenAI Responses API reasoning layer when `OPENAI_API_KEY` is configured, and a deterministic local planner otherwise. It explores permitted targets with Playwright, collects evidence, runs authorized audits, and produces portable test reports.

## What is implemented

- Application inventory: pages, links, forms, buttons, inputs, headings, browser console errors, failed requests, and API resource hints
- Risk-based test planning from descriptions, roles, workflows, priorities, and business rules; optional GPT-5.5 planning and bug triage
- Configurable login, semantic locator fallbacks, same-origin exploration, multi-browser runs, and mobile emulation
- When no login credentials are supplied, the agent skips sign-in pages and continues exploring other reachable pages instead of repeatedly trying to fill the login form
- Accessibility baseline checks plus optional axe-core WCAG rule execution
- Browser performance measurements: navigation timing, FCP, LCP, JS heap, and resource counts; opt-in k6 smoke-load tests
- Passive security checks for HTTPS, response headers, and cookie flags; active security actions remain explicitly gated
- API discovery plus authorized GET and OpenAPI contract smoke tests
- Visual screenshots and baseline pixel comparison when Pillow is installed
- Structured bug reports with screenshots, HAR paths, console/network evidence, root cause/fix suggestions, and regression comparison
- HTML dashboard, JSON, JUnit XML, CSV, XLSX, PDF, and Allure-compatible result exports
- GitHub Actions workflow plus explicit webhook adapters for Jira, Slack, or Teams-style publishing

## Safety model

The agent intentionally does not run destructive tests by default. It will not submit forms or alter data unless a target-specific mutation executor is enabled. Security probes require `security_authorized`; active probes require an additional explicit flag. k6 load testing is blocked in production, and production targets require `allow_production`. Keep tests in QA/UAT and use dedicated accounts.

## Advanced approved test contracts

The agent never guesses privileged credentials, workflows, or database schema. Add explicit authorised contracts to a run request when the target supports them:

```json
{
  "api_headers": {"Authorization": "Bearer <test-token>"},
  "role_accounts": [{"role": "admin", "credentials": {"username": "admin@qa.local", "password": "..."}, "api_headers": {"Authorization": "Bearer <admin-token>"}}],
  "workflow_definitions": [{"name": "Create user", "destructive": true, "steps": [{"action": "goto", "url": "https://app.test/users/new"}, {"action": "fill", "selector": "#name", "value": "QA user"}, {"action": "click", "selector": "button[type=submit]"}, {"action": "expect_text", "expected_text": "User created"}]}],
  "database_verifications": [{"connection_url": "sqlite:///C:/qa/app.db", "query": "SELECT status FROM users WHERE name='QA user'", "expected_value": "active"}],
  "baseline_version": "release-1.2",
  "approve_visual_baseline": false
}
```

Database verification accepts only `SELECT` queries. Visual tests compare only against an approved version; set `approve_visual_baseline: true` in a controlled baseline-approval run. The API binds to `127.0.0.1` by default. Set `QA_API_KEY` and send it as `X-QA-API-Key` to protect a shared deployment; set `QA_CORS_ORIGINS` for permitted dashboard origins. Persistent interval schedules are available at `/api/schedules` and through the dashboard’s **Schedule** page.

## Quick start

Install Python 3.11+ and the browser extra, then install a Chromium browser:

```powershell
python -m pip install -r requirements.txt
python -m pip install -e ".[browser,visual]"
python -m playwright install chromium
```

On managed Windows systems where execution under `%LOCALAPPDATA%\\ms-playwright` is blocked, keep the browser cache beside the installed Playwright package:

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = "0"
python -m playwright install chromium
```

Set the same environment variable before running the agent. This does not disable Windows security protections; it places the existing Playwright browser binaries in a writable, permitted location.

If you prefer a minimal setup for local development, the requirements file covers the core Python dependencies; the editable install adds the CLI entry point and browser extras.

Create `request.json`:

```json
{
  "url": "https://your-qa-target.example",
  "application_name": "Example Store",
  "description": "Customers browse products, add them to a cart, and check out.",
  "environment": "QA",
  "expected_workflows": ["Browse products", "Add product to cart"],
  "test_priorities": ["checkout", "authentication"],
  "browser_names": ["chromium", "firefox"],
  "security_authorized": true,
  "max_pages": 12
}
```

For CI-driven autonomous runs (GitHub Actions), configure the repository or environment secret `QA_TARGET_URL`. Manual workflow dispatch can override it with a `target_url` input.

For local execution, set `QA_TARGET_URL` in your local `.env` file (see `.env.example`) or provide the URL directly in `request.json`.

Supported Playwright browsers are currently `chromium`, `firefox`, and `webkit`.

Run a test session:

```powershell
python -m qa_agent run request.json --output artifacts
```

The package also installs a console entry point named `qa-agent`, so `qa-agent run request.json --output artifacts` works the same way after installation. Reports are written under `artifacts/<run-id>/`. Open `report.html` to view the dashboard. Each completed run includes `report.pdf`, `findings.xlsx`, `report.json`, `junit.xml`, and an `allure-results/` directory in addition to the HTML report.

Start the local API (optional):

```powershell
python -m qa_agent serve --port 8080
```

To use OpenAI, set `OPENAI_API_KEY` in your shell before starting the backend, or place it in a project-root `.env` file. Existing shell environment variables take precedence over `.env` values.

Submit a run with `POST /api/runs` using the same JSON body, poll `GET /api/runs/<run-id>`, and open the dashboard at `GET /api/runs/<run-id>/report`.

### Download report artifacts

Download a report format with:

```text
GET /api/runs/<run-id>/report/download?format=<format>
```

Supported formats are `pdf`, `html`, `excel`, `json`, `junit`, and `allure`. The `allure` format returns a ZIP file containing an `allure-results/` directory. If an older run's artifact folder was cleaned up, the server recreates these exports from its persisted run record on the first download.

When running the bundled dashboard, rebuild the frontend after UI changes and restart the API server so it serves the updated `frontend/dist` files:

```powershell
pnpm --dir frontend build
python -m qa_agent serve --port 8080
```

## Project structure

- `qa_agent/cli.py` - CLI entry point for `run`, `serve`, and `chat`
- `qa_agent/orchestration/agent.py` - orchestration, planning, execution, and finding creation
- `qa_agent/browsering/browser.py` - Playwright browser adapter and bounded discovery
- `qa_agent/testing/audits.py` - accessibility, performance, visual, and security-header checks
- `qa_agent/testing/api.py` - API discovery andOpenAPI-backed GET smoke testing
- `qa_agent/logic/reasoning.py` - Responses API planner and deterministic fallback
- `qa_agent/testing/visual.py` - screenshot baseline comparison
- `qa_agent/testing/load.py` - opt-in k6 smoke-load runner
- `qa_agent/exports/history.py` - run-to-run regression comparison
- `qa_agent/exports/integrations.py` - explicitly configured Jira/notification webhooks
- `qa_agent/exports/reporting.py` - JSON, HTML dashboard, and JUnit exporters
- `qa_agent/exports/server.py` - local FastAPI/HTTP API server and dashboard host
- `qa_agent/exports/scheduler.py` - persistent interval scheduler for approved QA requests
- `tests/` - deterministic unit tests for safety, planning, and reporting

## Deliberate MVP limits

Authentication and mutation workflows are configuration-driven because login forms and business actions vary. API mutations, full authenticated multi-role comparison, OWASP ZAP, Locust, OCR, and dedicated test-management connectors require target-specific configuration or credentials; the code keeps these actions deliberately disabled until they are explicitly authorized.
