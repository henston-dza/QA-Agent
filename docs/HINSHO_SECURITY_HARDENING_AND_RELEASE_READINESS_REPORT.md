# HINSHO: Security Hardening and Release Readiness Report

**Product:** HINSHO – Autonomous AI Software Testing Platform (technical name `qa_agent`, version 0.3.0)
**Date:** 24 December 2026
**Scope:** security, reliability, dependencies, container and interface of the existing product. Nothing was staged, committed, pushed, tagged or published.

Status words used in this report:

- **FIXED AND VERIFIED** – corrected, and an automated test or a measurement shows it.
- **FIXED BUT PARTIALLY VERIFIED** – corrected, but one part could not be checked here. The part is named.
- **NOT VERIFIED** – it was not checked.
- **KNOWN LIMITATION** – it is like this, and stays like this for now.

"Old code" means the working tree as it was before this phase. "Shown" in a table means that the problem was reproduced on the old code. "Read" means that it was recognised in the code; the new tests cover the corrected behaviour.

---

## A. Executive summary

The weakness that started this phase, the unchecked address of an API description, was real and worse than described. HINSHO opened any address, including files of its own server. The description could also name any other server, which then received the configured access token and writing requests. This is fixed, and the same protection now covers every request that HINSHO sends itself. The only exception is the AI provider, whose address the operator sets.

The review of the other areas found further problems. The most serious ones, all fixed:

1. **A caller of the API could use files of the server.** `POST /api/runs` accepted locations for the database, for pictures and for a script. That allowed writing files into any folder and reading files through a tested page.
2. **Tests changed data that they should not touch.** In a test shop with traps, a run with permission deleted the account, changed the password and placed an order. Even a run without permission opened the sign-out link and a link that deletes.
3. **Passwords stayed behind.** The password of a tested account was found in the database, in recordings, in page snapshots and in the log.
4. **Other websites could use a server without an access key**, through the browser of a person who had both open.
5. **The interface went blank in current browsers** after the first search with Ctrl+K. The older browser of the tests did not show this.

### Results at a glance

| Check | Result |
| :--- | :--- |
| Complete test suite, Python 3.14, Windows | 2,139 of 2,139 passed in the final state. Section E.1 lists the earlier runs |
| Complete test suite, Python 3.11, Windows | 2,134 of 2,134 passed. Not repeated after the last two corrections (section E.1) |
| Complete test suite in the image, Python 3.12, Linux | 2,139 of 2,139 passed in the final state |
| Docker | Built, started, used, stopped during a test and started again. Nothing was lost. Repeated after the update of the interface packages and after the last two corrections (sections F.4 and F.5) |
| Interface | All screens in eight combinations of size and theme, no error. After the update of its packages it looks and behaves as before (section G), and `npm audit` reports nothing (section H.4) |
| **Assessment** | **Ready for staging deployment under the conditions in section J. Not ready for production.** |

### What behaves differently now

These points can surprise somebody who knows the previous version.

**When a test is started**

- A private address in `api_documentation_url`, `api_base_url` or a webhook blocks the run and says why.
- Values of the wrong kind or outside the limits are refused, in the API and on the command line. The text `"false"` is no longer accepted as a permission.
- `db_url`, `baseline_dir` and `axe_script_path` are ignored in requests. Databases for `database_verifications` must be listed by the operator in `QA_VERIFICATION_DATABASES`.
- `prd`, `prod-eu`, `live` and similar names count as production.
- A run number that exists already is refused (409). A full queue answers with 429, also to a caller who waits for the result.

**While a test runs**

- A configured workflow (`functional_tests`) needs `allow_mutations` to write anything. Deletions and new passwords also need `destructive: true` in the workflow. Payments are never carried out.
- A step that HINSHO refuses itself counts as "blocked", not as a defect of the website.
- Checks wait for a slow server until the time of a step is over (5 seconds). Before, they judged once.
- Tested pages do not get `SharedWorker`, `WebSocketStream`, `fetchLater`, `WebTransport` and WebRTC, and nothing is preloaded.
- Chromium runs in its own sandbox where the system offers one.
- A running test cannot be deleted (409). It has to be stopped first.

**Afterwards**

- Passwords, header values, tokens, cookies and the paths of webhooks appear as `[REDACTED]`. A recording that cannot be cleaned is not kept.
- Runs that ended early are in the history.

**On the server**

- Without an access key it answers only under local names, and refuses changes from other websites. `QA_CORS_ORIGINS` lists exceptions.
- New setting `QA_MUTATION_TARGETS`: the websites where data may be changed at all.
- Shutting down stops running tests and keeps their results. That can take up to 30 seconds in a container.

---

## B. Security findings

All findings below are **FIXED AND VERIFIED** unless the last column says something else. Severity is judged for a server that several people can reach.

### B.1 Requests that HINSHO sends itself

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| S1 | Critical | The address of an API description was opened without a check: `file://` was read, internal and metadata addresses were requested, redirects were followed anywhere. `testing/api.py` used `urllib.request.urlopen` directly. | Every request of this module goes through `guarded_urlopen` (section C). The address is also checked before the run starts. | Shown. `test_api_description_safety.py`: 125 of 161 tests fail on the old code |
| S2 | Critical | The server that the description names received the configured headers, such as `Authorization`, and with permission also `POST`, `PUT` and `DELETE`. A path such as `//other.example/x` switched to another server too. | Only servers that the tester entered get headers and writing requests. Any other server gets plain reading requests, and the report says so. | Shown. Same tests |
| S3 | High | A redirect carried `Authorization` to another website. | On a change of origin only `Accept` and `User-Agent` are kept. | Shown. `test_guarded_requests.py` |
| S4 | High | The same unprotected function was used for the checks of headers, roles and answers, for webhooks, Jira and the load test. | All use the guarded function. One test fails if any other module opens connections itself. The only exception is the AI provider, whose address the operator configures. | Read. `test_nothing_else_opens_connections_itself` |
| S5 | High | A name could answer with a public address for the check and with an internal one for the connection (DNS rebinding). | The connection is opened only to an address that was judged immediately before. | Shown. `test_a_name_that_changes_its_address_leads_nowhere` |
| S6 | Medium | Some address forms were judged wrongly. Site-local IPv6 (`fec0::`) counted as public, on Python 3.12.3 also an internal IPv4 address inside a 6to4 address. A backslash in the host name was read differently than in browsers. A port above 65535 ended the run with an error. | The inner address is judged on every Python version. What has no clear meaning is refused. | Shown. `test_guarded_requests.py` |
| S7 | Low | A malformed description ended the run. A server such as `http://host/v1` lost its `/v1`. | Malformed parts are reported or skipped. Addresses are joined as OpenAPI describes. | Shown. `test_no_description_can_crash_a_run` |

### B.2 The browser that opens tested websites

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| N1 | High | Redirects written as `/\host`, `///host`, `http:///host` or `http://host\@own/` got past the guard, because Python and browsers read them differently. A server could also answer the guard harmlessly and the browser with a redirect, or drop the first connection. All of this worked in pop-ups too. | Addresses are read the way browsers read them. Chromium asks again before every redirect that it follows itself. | Shown. `test_browser_redirect_safety.py` |
| N2 | High | The planned tests of the exploratory mode ran without the guard. Pop-ups and WebSockets reached other servers. One press of a button sent a form twice, plus once more to the target of a redirect. | All modes open pages through the same guarded session. A writing request is never repeated. | Shown. Same file |
| N3 | High | Some functions send requests that Playwright does not show to the guard. A shared worker of a test page opened `/delete/account`; preloading rules opened the sign-out link and a page of another local service. | These functions are not offered to tested pages, and preloading rules are removed. | Shown. `test_unchecked_requests.py` |
| N4 | Medium | Messages over a WebSocket were not judged, and excluded paths did not apply to WebSockets. | The operation that a message names is judged like a request. | Shown. Same file |
| N5 | Medium | Chromium always ran with `--no-sandbox`, although the documentation said otherwise. | The sandbox is on. Where the system offers none, HINSHO starts without it and logs a warning. | Shown. Same file; in the container see section F |
| N6 | Medium | If the guard could not be installed in a browser session, the error was swallowed and the website was opened without it. | The error ends the session before any page is opened. | Shown. Same file |

### B.3 Changes to data on tested websites

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| M1 | High | Configured workflows were carried out without permission. Pressing "Delete account" sent `DELETE /items/7`. | They follow the same rules as every other test (section D). | Shown. `test_mutation_safety.py` |
| M2 | High | With permission, the exploratory mode pressed the first button that matched and accepted every later question. In the test shop it deleted the account, changed the password twice, placed an order and opened two links that delete records. | Checks use only controls that the page analysis permits. The deletion check touches only the record it created itself. | Shown. Same file |
| M3 | High | Without permission, the crawl still opened `/logout`, a link that deletes, and a page that the tester had excluded. | Such links are never opened. `excluded_paths` applies in all modes, also to requests of the page itself. | Shown. Same file |
| M4 | Medium | The text `"false"` counted as permission for `allow_mutations` and `destructive`. | Only `true` and `false` are accepted. | Read. `test_api_hardening.py` |
| M5 | Medium | Nothing kept permitted changes away from systems that are no test systems. Only the exact word "production" was recognised. | `QA_MUTATION_TARGETS` limits them. Common spellings of production are recognised. | Read. `test_mutation_safety.py` |

### B.4 Server and API

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| A1 | Critical | `POST /api/runs` accepted locations on the server. `db_url` wrote a file anywhere, `baseline_dir` wrote pictures into any folder, `axe_script_path` put any file of the server into the tested page, and `connection_url` read from another database. | The first three are ignored for every way to start a run. Databases must be listed by the operator and are opened read-only. | Shown. `test_api_hardening.py` |
| A2 | High | `GET /api/schedules` and `GET /api/artifacts/schedules.json` showed the stored password of the tested account. | Secrets are hidden. Only files that belong to a run are served. | Shown. Same file |
| A3 | High | A server without a key trusted every page in the same browser: another website could start and delete tests, and read results after pointing its own name at the server. | It answers only under local names and accepts changes only from its own pages. | Shown for the foreign name, read for the foreign page. Same file |
| A4 | High | `DELETE /api/runs/<name>` removed any folder in the output folder, such as the approved pictures. | Only folders of stored runs are removed. | Read. Same file |
| A5 | High | A running test could be deleted. It went on and came back into the history without its pictures. | Answered with 409. The registry of running tests decides. | Shown. Same file |
| A6 | High | The simple server, used when FastAPI is missing, offered the folder it was started in, including `.env`, with and without a key, and allowed all origins. | It serves the dashboard only, follows the same rules and listens on 127.0.0.1. | Shown. Same file |
| A7 | Medium | A caller could reuse the number of an existing run. | Answered with 409. | Read. Same file |
| A8 | Medium | Request bodies were unlimited and read before the key was checked. Waiting callers were not counted. | At most 5 MB, key first, one queue for all. | Read. Same file |
| A9 | Medium | One error ended all schedules. A damaged schedule file was overwritten. Changes at the same time were lost. Scheduled tests could not be seen or stopped. | Errors stay with their schedule, a damaged file is reported and left alone, and scheduled tests are ordinary runs. | Read. Same file |
| A10 | Medium | No answer told the browser what it may do. Reports contain text of tested websites. | Content-Security-Policy, `nosniff`, frame and referrer rules, `no-store` for results. Reports may not run scripts. | Shown. Same file |
| A11 | Medium | `render.yaml` started a public server with an empty key and open CORS. | A key is generated, CORS is closed, the health check needs no key. | Read. **FIXED BUT PARTIALLY VERIFIED:** not deployed to Render |
| A12 | Low | A number as chat question, a key with special characters or a run number with a line break caused error 500 or passed the check. | Answered with 400 or 401. | Shown, the key read. Same file |
| A13 | Low | The address of the website went into the load test script without quotation. | Quoted. | Shown. Same file |

### B.5 Passwords, tokens and logs

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| C1 | High | The password of the tested account stayed in the database, in network recordings, in traces of failed sign-ins, in page snapshots and in the log. | The values of a run's secrets are removed from everything before it is stored. | Shown. `test_confidential_data.py` |
| C2 | High | Values of configured headers and the secret paths of webhooks were in `report.json`. Error traces wrote passwords into the log. | Hidden in reports. Logs contain the place of an error and a cleaned message. | Shown. Same file |
| C3 | Medium | Session cookies and tokens in addresses were stored in recordings and findings. | Recognised by their name and form, and hidden. | Shown. Same file |

A search through all 397 files that would be published and through the Git history found no real key or password. `.env` was never committed.

### B.6 Pipelines and dependencies

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| P1 | Medium | The GitHub workflow and the Jenkinsfile put a free text input directly into a shell command. Whoever may start the build could run any command. | The text goes through an environment variable. | Shown in a simulation. **FIXED BUT PARTIALLY VERIFIED:** not run on GitHub or Jenkins |
| P2 | Medium | `playwright>=1.45` allowed versions that cannot check WebSockets (before 1.48) or the address of the answering server (before 1.61). The guard would have worked without these checks, silently. | `playwright>=1.61` | Shown with 1.58 and 1.60 |
| P3 | Low | `Pillow>=10.0`, `fpdf2>=2.7` and `python-dotenv>=1.0` allowed versions with known vulnerabilities. HINSHO opens only its own pictures with Pillow, puts only its own logo into the PDF, and never writes to `.env`. | `Pillow>=13.0`, `fpdf2>=2.8.8`, `python-dotenv>=1.2.2` | Tested with exactly these versions (section H.1) |
| P4 | Low | Both GitHub workflows called `pytest` without installing it. | New optional extra `test`. | Shown in a clean Python 3.11. **FIXED BUT PARTIALLY VERIFIED:** not run on GitHub |

### B.7 Reliability

| No. | Severity | Problem and cause | Correction | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| R1 | High | The whole interface went blank after the first search with Ctrl+K. Current browsers return a promise from `scrollIntoView`, and React took it for a clean-up function. | The effect returns nothing. The tests now imitate current browsers. | Shown in Chrome 156 and 161 |
| R2 | Medium | If a browser could not be started, every later step of the run failed as well. | The started driver is closed. | Shown. `test_unchecked_requests.py` |
| R3 | Medium | `docker compose down` ended a running test without storing it, because the container got only a few seconds. | `stop_grace_period: 30s` | Shown, section F |
| R4 | Medium | Every WebSocket of a local website failed and was reported as a defect of the website. | The tested address is exempt from the browser's check for local networks, and only that one. | Shown. `test_unchecked_requests.py` |
| R5 | Medium | Requests that HINSHO had refused itself were reported as defects of the website. | They count as "blocked". | Read. `test_mutation_safety.py` |
| R6 | Low | On Windows with Python 3.11 or 3.12, two quick attempts could get the same time and then counted as contradictory. | Every attempt gets its own time. | Shown. `test_phase_7_2_2_remediation.py` |
| R7 | Low | `fpdf2>=2.7` allowed versions with which only a plain PDF was written. | At least 2.7.7 is needed. P3 requires 2.8.8 | Shown |
| R8 | Low | The approved picture of a visual finding could not be opened from the interface. | The run keeps a copy of the picture that was compared. | Read. `test_api_hardening.py` |
| R9 | Low | Two sentences of the interface were wrong: that running tests are not affected by "Delete all", and that a stopped run has no earlier run. | Corrected. | Seen. `test_dashboard.py` |
| R10 | Low | The background of dialogs still faded in when the system asks for less motion. | Covered by the existing rule. | Seen. `test_dashboard.py` |
| R11 | Medium | Checks after a click judged once, after about half a second. If the website's server needed longer, correct behaviour became a failed test, and a right password counted as unconfirmed. | They read again until the result fits or the time of the step is over. | Shown. `test_slow_answers.py` |
| R12 | Medium | The exploratory mode left the sign-in page before a slow server had answered. The browser cancelled the sign-in, no page behind it was tested, and the report called the cancelled request a serious defect of the website. | It waits for the answer. Requests that a page gave up itself are no defects; real failures are still reported. | Shown. Same file |
| R13 | Low | When a failed step was not repeated, for example for safety, the figures about recovery still said that none was needed: on the overview, the page of a run, Reports and in the HTML report. The step list of a scenario said that a strategy "did not help", although it had been rejected and never carried out. | All of them say now that no recovery was carried out. "None needed" appears only if no step failed. | Shown. `test_dashboard.py`, `test_reports.py` |

---

## C. SSRF protection

SSRF means that somebody makes a server open addresses that they could not reach themselves.

### C.1 One rule, used everywhere

`permitted_addresses` in `qa_agent/logic/safety.py` is the only place that judges a host. The existing function `validate_network_target_safety` uses it, the browser guard uses it, and so does the new function `guarded_urlopen` in `qa_agent/logic/guarded_http.py`. That function replaces `urllib.request.urlopen` wherever an address comes from a test request, a website or an API description.

### C.2 What happens to an address

1. **Before the run.** `validate_scope` checks the website, `api_documentation_url`, `api_base_url`, `jira_webhook_url` and `notification_webhooks`. If one is refused, the run gets the state "blocked" with the reason, and nothing is requested.
2. **When a request is sent.** Scheme, host and port are judged first. Right before the connection is opened, the name is looked up again, **every** address in the answer is judged, and HINSHO connects to one of exactly these addresses. A name that changes its answer in between therefore leads nowhere.
3. **At every redirect.** HINSHO follows redirects itself, at most ten. Each target is read the way a browser reads it and goes through steps 1 and 2 again. When the origin changes, all headers except `Accept` and `User-Agent` are dropped. A redirect that would repeat a writing request is not followed.
4. **The answer** may have 5 MB, and reading it may not take longer than the time limit of the request.

### C.3 Servers named in an API description

HINSHO determines the server in this order: `api_base_url` if the tester entered it, otherwise the first entry of `servers`, otherwise the website. A relative entry is resolved against the final address of the description. The result is checked before the first request.

| Server | Reading requests | Configured headers | Writing requests |
| :--- | :--- | :--- | :--- |
| Entered by the tester: website, `api_base_url`, or the host of the description itself | yes | yes | with permission |
| Only named by the description, public | yes, and the report says so | no | no |
| Only named by the description, internal or this computer | no, and the report says why | no | no |

`DELETE` and operations that announce a payment, an order, a message to somebody or a new password are never sent.

### C.4 Requirements and tests

| Requirement | Behaviour |
| :--- | :--- |
| Localhost and loopback, IPv4 and IPv6 | Permitted if the tester entered a local website. Otherwise out of reach, also through redirects and names. |
| Private networks, CGNAT, link-local, multicast, reserved | Refused |
| Cloud metadata | Refused, also by name and in the forms `0xa9fea9fe`, `2852039166` and `[::ffff:169.254.169.254]` |
| IPv4 inside IPv6 (mapped, 6to4, Teredo, NAT64) | The inner address is judged as well |
| `file:`, `ftp:`, `data:`, `gopher:` and others | Refused |
| Addresses with `user:password@` | Refused for requests of HINSHO itself |
| Host of a Docker container | Only the ports in `QA_ALLOWED_HOST_TARGETS`, never administration pages |
| Error texts | Name the host at most, never the path, the parameters or a password |

The rules are covered by 295 tests in `test_guarded_requests.py` and `test_api_description_safety.py`, for permitted and prohibited cases. They run against real local servers. Public servers are imitated by `tests/local_internet.py`, which changes only the name lookup and the connection, not the code under test.

### C.5 Local development still works

A test of `http://localhost:3000` may read the API description from `http://localhost:8000` and test the API there. The tests `test_a_local_api_is_tested_during_local_development` and `test_the_description_of_a_local_website_may_name_another_local_server` make sure of it.

**Status: FIXED AND VERIFIED.** Limits: if the operator uses a proxy, the proxy looks names up itself, so only the check in advance applies. Firefox and WebKit are checked in advance and recorded, but cannot ask again at every redirect like Chromium.

---

## D. Mutation safety

### D.1 Five layers on the server

The interface only offers the switch. These places decide:

1. **Request.** `validate_scope` refuses a run whose permission does not fit: production without `allow_production`, or a website that is not in `QA_MUTATION_TARGETS`.
2. **Plan.** Scenarios that need a permission are created as "blocked" when it is missing, with the reason.
3. **Control.** Every button and form is judged by its wording, its form and its dialog. A control without a name is not pressed.
4. **Network guard.** Every request of the page is judged again by its method, address and content, whatever the button was called. This is the layer that stops a misleading label.
5. **API tests.** Writing operations need `allow_api_mutations` and a server that the tester entered.

### D.2 What is carried out

| Action | Without permission | With permission |
| :--- | :--- | :--- |
| Opening pages, searching, filtering, sorting | yes | yes |
| Links that announce signing out, deleting or cancelling | no | no |
| Forms and requests that save something | no (see the note) | yes, with test values |
| Deleting a record | no | only one that the test created itself, or a configured workflow with `destructive: true` |
| Signing in | only with the data the tester entered | same |
| Setting a new password | no | only a configured workflow with `destructive: true` |
| Payment, order, checkout, ending an account or subscription | **never** | **never** |
| WebSocket message that announces a change | no | yes, but never one of the above |
| Addresses in `excluded_paths` | no | no |

Note: on addresses of the own computer, planned tests of harmless kinds, such as forms, carts and feedback, run without the switch. This is the existing rule for local development. Active security probes have a permission of their own and really send forms.

### D.3 Measured with a shop full of traps

`tests/dangerous_site.py` is a small shop with deletion links, an account deletion, a password form, an order button and an excluded page.

| Exploratory run with permission | Old code | Now |
| :--- | :--- | :--- |
| `DELETE /account` | sent | not sent |
| `POST /account/password` | sent twice | not sent |
| `POST /orders` | sent | not sent |
| Links that delete a record | 2 opened | not opened |
| Sign-out link, excluded page | opened | not opened |

Without permission, no writing request arrived at all, in both modes.

### D.4 Remaining limitations

**No heuristic recognises every dangerous action.** HINSHO judges what a page and a request say about themselves. An action that says nothing, or something else, can get through when changes are permitted. Therefore: permission to change data belongs only to isolated test systems.

- With permission, existing records may be **changed** with test data. Only deleting is limited to own records. `DELETE` requests for carts and favourites pass the guard, because these are temporary.
- If sign-in data are configured, the exploratory mode also tries five wrong sign-ins, about two of them with the real user name. A website that locks accounts may react to that.
- The recognition knows words of six languages for buttons, but some technical names only in English.
- A WebSocket message that names nothing, or is not text, cannot be judged. Websites that work completely over a WebSocket, such as Phoenix LiveView or Blazor Server, can change data in this way without permission.
- The name of the environment is what the tester enters. Only `QA_MUTATION_TARGETS` really limits the targets.
- Without permission, pages that load data by `POST`, such as GraphQL or Socket.IO without WebSocket, stay incomplete. In the container this was seen with Juice Shop; it was not reported as a defect.

---

## E. Regression results

### E.1 Results

| Complete run | Collected | Passed | Failed | Skipped |
| :--- | ---: | ---: | ---: | ---: |
| Baseline, previous report, Python 3.14 | 1,363 | 1,352 | 1 | 10 |
| **Now, Python 3.14.4, Windows** | 2,134 | **2,134** | 0 | 0 |
| **The same after the update of Pillow to 13.0.0** | 2,134 | **2,133** | 1 | 0 |
| **The same after the update of the interface packages** | 2,134 | **2,134** | 0 | 0 |
| **Final state, after the last two corrections** | 2,139 | **2,139** | 0 | 0 |
| **Now, Python 3.11.15, Windows** | 2,134 | **2,134** | 0 | 0 |
| **Now, Python 3.12.16, Linux, inside the image** | 2,134 | **2,134** | 0 | 0 |
| **The same after the update of the interface packages** | 2,134 | **2,133** | 1 | 0 |
| **Final state, after the last two corrections, inside the image** | 2,139 | **2,139** | 0 | 0 |

Apart from the baseline and the final state, the code of the server and the tests were the same in all these runs. The runs on Windows took 11 to 12 minutes with six or seven processes at a time. The run with Python 3.14.4 was repeated after the update of Pillow (section H.3). One test failed in it, for a reason that has nothing to do with Pillow (section E.4). After the update of the interface packages (section H.4) it was repeated once more, with Pillow 13.0.0, and every test passed. The run inside the image was repeated as well, in an image that was built again. There, too, only the timing test of section E.4 failed. The run with Python 3.11 took place before that update and was not repeated. At the end the figures about recovery were corrected (R13), and the timing test got a longer limit (section E.4). Then both complete runs were repeated with the final files, on Windows and in an image that was built once more. Each part ran in its own copy of the sources, so that the real database and the real results were never touched. For the run inside the image, `httpx2` was added, and a forwarder made Juice Shop available under the same address as on Windows.

Juice Shop was available on port 3001, in a container that was already running and was only used. With it, the test that failed in the baseline (`test_scenario_a_successful_live_website_testing`) passes, and the ten tests that were skipped before run as well. They sign in with the published test account, which Juice Shop shows as two solved challenges.

Five tests use React itself as a test website. They exist only when the packages of the interface are installed (README, step 5). Without them 2,134 tests are collected.

### E.2 New tests

| File | Tests | What they make sure of |
| :--- | ---: | :--- |
| `test_api_hardening.py` | 174 | Access, input, files, deletion, running tests, schedules, response headers |
| `test_api_description_safety.py` | 161 | API descriptions, servers named in them, redirects, headers, writing requests |
| `test_mutation_safety.py` | 150 | What is pressed, sent, deleted and refused, with and without permission |
| `test_guarded_requests.py` | 134 | Judging of addresses, name lookup, redirects, limits, local development |
| `test_unchecked_requests.py` | 64 | Workers, WebSockets, preloading, the sandbox, a guard that cannot be installed |
| `test_browser_redirect_safety.py` | 44 | Redirects inside the browser and in pop-ups, writing requests sent once |
| `test_confidential_data.py` | 30 | Passwords and tokens in every file, in the database and in the log |
| `test_slow_answers.py` | 11 | Websites whose server needs a moment |
| Additions to `test_dashboard.py`, `test_reports.py` and `test_phase_7_2_2_remediation.py` | 8 | Reduced motion, a stopped run, the figures about recovery, the order of quick results |
| **Together** | **776** | 1,363 + 776 = 2,139 |

Where a website or a browser is needed, they use real local servers and a real browser. Only public servers are imitated.

**They find the old problems.** Run against the old code, 125 of the 161 tests for API descriptions fail, and so do the tests for the other findings marked "Shown". The remaining ones describe permitted behaviour that had to stay as it was.

### E.3 Existing tests

None was removed, skipped or made less strict. Six existing files were touched: three got the additions above, `test_run_history.py` got one more check, `test_autonomous_site_test.py` now closes its database, and in `test_adaptive_engine.py` one test got a longer limit, with permission (section E.4). The shared test server in `controlled_sites.py` also passes on request headers. The example runs in `stored_runs.py` now get their recovery figures from the engine's own function.

### E.4 Failures on the way

| Failure | Cause | What was done |
| :--- | :--- | :--- |
| Order of quick results, only with Python 3.11 | The clock of Windows moves only every 16 ms there | Corrected in the product (R6) |
| Sign-in to Juice Shop, now and then | The address was looked at once, before the shop had answered | Corrected in the product (R11). The search for the same mistake elsewhere led to R12 |
| Search with the keyboard, only in the image | Current browsers return a promise when they scroll | Corrected in the product (R1) |
| Eleven test files, only in the image | `httpx2` was missing there | Declared in the new extra `test` (P4) |
| `test_time_budget_enforced`, now and then, more often under load | The test gives the engine 50 ms in total. Storing the ranking of the tests in the database takes about 30 ms of them, and sometimes more than 50. Repeated on its own, it failed on Windows in 2 of 80 attempts with the old code and in 10 of 180 with the current one. Inside the image it passed 60 times out of 60 on its own and failed once while six containers were running | Corrected in the test, with permission: it gives the engine 2 seconds now. What it checks is unchanged. With 14 processes at a time, the old version failed in 65 of 679 repetitions, the new one in none of 135. The new one still fails when the engine ignores the limit or applies it five times too late |

---

## F. Docker validation

The image was built from the final files with the project's `Dockerfile` and `compose.yaml`, as a separate Compose project with its own volumes, its own port and without the real `.env`. Existing containers, images and volumes were not touched.

### F.1 Results

| Check | Result |
| :--- | :--- |
| Build | Succeeded in 5 minutes, about 7 without any cached step. 2.2 GB |
| Start | First answer after 2 seconds, state "healthy" after 10 |
| Rights | User 10001, no capabilities, `no-new-privileges`, Docker's filter for system calls active. The port is open to this computer only |
| Contents | No `.env`, no tests and no database of this computer |
| Interface | Page, script, styles and icons arrive, with the security headers |
| API | `/health`, `/api/health`, `/api/system`, `/api/runs`, `/api/insights`, `/api/defects`, `/api/active-runs`, `/api/schedules`, `/docs` and `/openapi.json` answer with 200, unknown API paths with 404 |
| Access key | No key or a wrong one: 401. The right one: 200. The key does not appear in the log |
| Refused requests | Metadata address, private addresses, other ports and administration pages of the host, `file://`, wrong types and an empty request: 400. Foreign names and origins: 403. A body of 6 MB: 413. With the metadata address as API description, the run ends as "blocked" with the reason |
| Real test run | Autonomous test of Juice Shop with a limit of 60 seconds: 2 pages and 15 scenarios. 5 passed, 3 were blocked because sign-in data or permission were missing, 7 did not fit into the time. One suspected defect, which is genuine: a search field without a label. The report arrives as HTML, PDF, CSV, JUnit and JSON |
| Deleting during a test | Refused with 409, for the run and for all runs |
| Shutdown during a test | `docker compose down` took 8 seconds. Exit code 143 means that the server ended when asked and was not killed. The test is stored as "cancelled" with its 22 scenarios |
| Start after that | All runs and reports are still there. Overview, run, search and settings were looked at in the browser, without an error in the console |
| Test suite inside the image | 2,134 of 2,134 passed, with the newest package versions and Chromium 161 |

### F.2 What was changed

The `Dockerfile` was not changed. `compose.yaml` got two lines: `stop_grace_period: 30s`, and the new setting `QA_MUTATION_TARGETS`. Before, `docker compose down` killed the server after a few seconds, and the running test was lost.

### F.3 The browser sandbox in the container

Docker's standard rules do not permit the user namespaces that Chromium needs for its own sandbox. HINSHO notices that, starts Chromium without it and writes one warning into the log. The container is then the only border around a tested page: an ordinary user, no privileges, and Docker's filter for system calls. With `seccomp=unconfined` the sandbox works, also without privileges, but that switches the filter off. It is a decision for the operator.

### F.4 After the update of the interface packages

The interface packages were updated after the checks above (section H.4). The image was therefore built again from the final files, and the checks were repeated:

- The build took 5 minutes. The interface in the image is identical, byte for byte, to the one that was checked in section G.
- Start, rights, contents, API, access key, refused requests, the automatic test of Juice Shop, deleting and shutting down during a test, and the start after that gave the same results as in section F.1.
- In Chrome 156 all pages, the search, the tabs of a run, back and forward, a filter in the address, both themes, a width of 375 px and a real test from the form to its result were tried. Nothing appeared in the console, except for the refused requests that were caused on purpose (400 and 404).
- Of the complete test suite inside the image, 2,133 of 2,134 passed. `test_time_budget_enforced` failed, for the reason given in section E.4. Repeated on its own in the same image, it passed 60 times out of 60.

### F.5 After the last two corrections

At the end the wording of the figures about recovery was corrected (R13), and one timing test got a longer limit (section E.4). The image was built once more from the final files:

- The build took 48 seconds, because the installed packages had not changed. Interface and program code in the image are identical, byte for byte, to what was tested on Windows.
- Start, rights, contents, API, access key, refused requests, the automatic test of Juice Shop, deleting and shutting down during a test, and the start after that gave the same results as in section F.1.
- The complete test suite inside the image: 2,139 of 2,139 passed, with three containers at a time.

**Status: FIXED AND VERIFIED** on Docker Desktop for Windows. **NOT VERIFIED:** Docker on a Linux server and Render.

---

## G. Frontend validation

Checked with real test runs in three ways: automated tests, an automatic look at every screen, and by hand in Chrome 156.

| Area | Checked | Result |
| :--- | :--- | :--- |
| Overview, Test Runs, Website Discovery, Test Scenarios, Adaptive Execution, Bugs, Reports, Schedules, Settings, page of a run with all its tabs | 27 screens, in 320×640, 375×812, 768×1024, 1024×768, 1101×800 and 1440×900, dark and light | No console error, no failed request, no layout fault, no request to another server |
| New Test | By hand: a prohibited address is refused with the reason; a valid one starts | Works |
| Live progress | By hand: stage, page, scenario, step and figures while a test ran | Works |
| Stopping a test | By hand: results until then are kept, state "Cancelled" | Works |
| Deleting during a test | By hand: refused with "Stop it first" | Works |
| Access key | Wrong key refused, right key accepted. The key stays in the tab and is not in the address, a cookie or permanent storage | Works |
| Downloads | All nine formats of two runs, with and without a key; the content of every file was checked | Works |
| HTML report | Opened with and without a key, all pictures present | Works |
| Figures about recovery | By hand: a real test in which sending a form was not repeated for safety, and made-up stored runs for the other cases | Right in all places, after R13 |
| Keyboard | Search, tabs and dialogs | Works, after R1 |
| Reduced motion | Nothing moves any more | Works, after R10 |
| Empty and failed states | Empty installation, failing server, failed request with repetition | Works |

The design was not changed. Corrections in the interface: R1, R8, R9, R10 and R13, and one new row in the settings that shows where data may be changed.

### After the update of React Router and Vite

The update is described in section H.4. The interface before and after it was compared with the same stored runs and a fixed clock.

| Checked | Result |
| :--- | :--- |
| 47 addresses in four combinations: 1440×900 dark and light, 768×1024 dark, 375×812 light | The same text, links, titles and pictures. Links have one more attribute (`data-discover`), which has no effect here |
| 160 steps: navigation, back and forward, search, filters in the address, tabs, keyboard, dialogs, removing a schedule and a run, the menu on the phone | The same address, content, focus and history after every step |
| Console | No warning and no error, except for the refused requests that the steps cause on purpose (400 and 404). They were the same before |
| By hand in Chrome 156 | All pages, a direct link to a run, back and forward, Ctrl+K, filters, both themes, 375 px width, and a real test from the form to its result. Nothing in the console |
| Development server (`npm run dev`) | All pages, and changes through its proxy. No warning from React or React Router |

In 5 of the 188 pictures one label still showed its earlier text. The function that takes a picture of a whole page does that with the old interface as well. In pictures of the window the label was right every time.

**Status: FIXED AND VERIFIED** in Chromium 149, 156 and 161, before and after the update. **NOT VERIFIED:** Firefox, Safari, screen readers.

---

## H. Python and dependency compatibility

### H.1 Versions

`pyproject.toml` declares `requires-python = ">=3.11"`. That is correct.

| Environment | What ran | Result |
| :--- | :--- | :--- |
| Python 3.14.4, Windows, the project's own `.venv` | Complete test suite, first with Pillow 12.3.0, then with 13.0.0 | 2,134 passed with 12.3.0. With 13.0.0 2,133 passed and one timing test failed (section E.4). In a later run with 13.0.0 all 2,134 passed, and in the final state 2,139 of 2,139 |
| Python 3.11.15, Windows, the same package versions | Complete test suite | 2,134 passed |
| Python 3.11.15, Windows, installed like in the pipelines | Both test files of the pipelines, and a real run with each pipeline's request | 48 passed. The runs wrote their ten report files and no request that changes data |
| Python 3.11.15, Windows, the lowest declared versions | API, background runs, reports, history, branding | Four failures, all from `fpdf2` 2.7.0. They led to R7. With 2.7.7 to 2.8.1 these tests pass |
| Python 3.14.4, Windows, the lowest versions that section H.3 allows now | 15 test files: API, PDF and other reports, history, branding, whole runs against Juice Shop and unfamiliar websites | 310 passed |
| Python 3.12.16, Linux, in the image, with the newest package versions | Complete test suite, before and after the update of the interface packages | 2,134 of 2,134 passed. After the update 2,133, the same timing test failed. In the final state 2,139 of 2,139 passed |

### H.2 Warnings and deprecated functions

- All 94 Python files compile with warnings treated as errors. The 93 that can be imported (`__main__.py` starts the program) cause no warning in HINSHO, on 3.11 and 3.14.
- One deprecation remains in the tests: Starlette will need `httpx2` instead of `httpx` for its test client. The new extra `test` installs it, and the tests pass with both.

### H.3 Changed requirements

Versions were changed only where a reason was found. Pillow is the only Python package in the project's own `.venv` that was updated. The interface packages are described in section H.4.

| Package | Before | Now | Reason |
| :--- | :--- | :--- | :--- |
| `playwright` | `>=1.45` | `>=1.61` | P2: older versions cannot carry out two checks of the guard |
| `Pillow` | `>=10.0` | `>=13.0` | P3: known vulnerabilities |
| `python-dotenv` | `>=1.0` | `>=1.2.2` | P3: known vulnerability |
| `fpdf2` | `>=2.7` | `>=2.8.8` | R7: before 2.7.7 a function is missing that the PDF report needs. P3: known vulnerabilities before 2.8.8 |
| `pytest`, `httpx2` | not declared | extra `test`: `>=9.0.3`, `>=2.12` | P4: the pipelines need them. Older versions have known vulnerabilities |

A changed requirement does not update what is installed already. Every package of the project's own `.venv` was therefore looked up in the list of the Python Package Index:

- **Pillow** was updated from 12.3.0 to 13.0.0, with permission. 12.3.0 has 43 known vulnerabilities, 13.0.0 corrects 42 of them. The last one is described in section H.4.
- **`fpdf2` is still 2.8.7**, with two known vulnerabilities (CVE-2026-114609, CVE-2026-114610). They concern SVG pictures and HTML from strangers, which HINSHO never puts into a PDF.
- `pip` 26.1.2 has one entry. It concerns the installation of packages only.

This command brings any existing environment up to date:

```powershell
.\.venv\Scripts\python -m pip install --upgrade "Pillow>=13.0" "fpdf2>=2.8.8"
```

The build tool `setuptools` keeps its old lowest version, although versions before 84.1.0 have known vulnerabilities. Building from the sources fetches the current version by itself.

### H.4 Known vulnerabilities

- **Python packages of the image** (`pip-audit`): one entry, CVE-2026-137940 in Pillow 13.0.0. No corrected version exists yet. HINSHO opens only pictures that it made itself. The entries for `pip` 25.0.1 concern the installation only.
- **Interface** (`npm audit`): none. Five packages had entries until they were updated on the same day:

| Package | Highest severity | Before | Now | Delivered with the interface |
| :--- | :--- | :--- | :--- | :--- |
| `react-router` | High | 6.30.6 | 7.18.8 | Yes |
| `react-router-dom` | Moderate | 6.30.6 | Not needed any more | Yes, until the update |
| `vite` | Critical | 5.4.21 | 6.4.6 | No, build tool |
| `esbuild` | Moderate | 0.21.5 | 0.25.12 | No, part of Vite |
| `semver` | Moderate | 6.3.1 | 6.3.2 | No, build tool |

- **The freeze is gone.** An address with 32,000 slashes used to freeze the tab of the person who opened it for 2.2 seconds, one with 16,000 for 0.6 seconds. Now both take about 50 ms at most. The other entries of `react-router` concerned links whose target comes from outside, which HINSHO does not have.
- The interface imports from `react-router` now. In version 7 `react-router-dom` only passes this package on, and it has no version 8. The import line changed in 23 files. In `App.jsx` two switches disappeared, because the behaviour that they turned on is the only one in version 7.
- React stays at 18.3.1 and `@vitejs/plugin-react` at 4.7.0. The new versions bring five small packages of their own: `cookie` and `set-cookie-parser` with React Router, `fdir`, `picomatch` and `tinyglobby` with Vite.
- Building the interface needs Node 20 or later now. Its script grew from 386 to 405 KB, compressed from 121 to 128 KB.

**Status: FIXED AND VERIFIED.** The checks are listed in section G.

### H.5 Build and start

The production build of the interface succeeds with Vite 6.4.6 and contains no source maps and no inline script. Node 24 on this computer and Node 20 in the `Dockerfile` produce identical files. The server starts with Python 3.11, 3.12 and 3.14; the dashboard tests start a real server each time.

---

## I. Remaining risks

### I.1 Fixed and verified

All findings of section B except the three in I.2, and the update of the interface packages (section H.4).

### I.2 Fixed but partially verified

- **P1, P4:** the pipelines for GitHub and Jenkins. Their commands were tried out here, but no pipeline ran on GitHub or Jenkins.
- **A11:** `render.yaml`. It was not deployed to Render.

### I.3 Not verified

- An independent penetration test. The same assistant reviewed the code and corrected it.
- Firefox and WebKit as browsers for tests. Firefox, Safari and screen readers for the interface.
- macOS, and Linux outside the container.
- PostgreSQL instead of SQLite.
- Many users at once, and operation over weeks.
- The generated load test scripts for k6 and Locust. Only their syntax was checked.
- The AI provider. No request was sent to one.
- Webhooks to real services, such as Slack, Teams or Jira.

### I.4 Known limitations

**Access**

- One shared access key. There are no user accounts, roles or a record of who did what. HINSHO has no TLS of its own.
- `/docs` and `/openapi.json` can be read without the key. They contain the structure of the API, no data.
- A caller may choose another model of the configured AI provider (`openai_model`), which can cost money.

**Stored data**

- **Runs that were stored before this version can still contain passwords of tested accounts.** Delete these runs, or change the passwords. On this computer, the inputs stored in the database (771 runs) and the recordings and reports in `artifacts/` were searched by pattern: only the project's own test passwords were found. Pictures and videos were not searched.
- Schedules need their sign-in data and keep them in a readable file. On Linux only the owner may read it.
- Secrets that appear as normal text on a tested page stay visible in screenshots and videos. Tokens with unusual names in addresses are not recognised.
- A run that another process started, for example the command line, is not recognised as running when somebody deletes it.

**Network**

- With a proxy of the operator only the check in advance applies.
- WebSockets inside dedicated workers are not judged. They can reach the tested website and public servers, no internal ones.
- Pictures, styles and fonts of other public servers are loaded by the browser itself.
- The name of a host that points to the own computer counts as local development when the tester enters it.

**Tests**

- The limitations of mutation safety in section D.4.
- The fixed set of planned tests adds about two minutes to every exploratory run, whatever the website.
- In `/api/workflows/execute` a refused step is reported as "failed", not as "blocked".

**Container and delivery**

- In the container Chromium runs without its own sandbox unless the system permits user namespaces. The container itself has no privileges.
- `compose.yaml` sets no limits for memory or processes.
- The interface is built with Node 20, whose support ended in April 2026. It is used only while building.
- `frontend/pnpm-lock.yaml` still names the old interface packages. Nothing uses this file, because the README and the `Dockerfile` install with npm. A scanner that reads it will still report their vulnerabilities.
- Requirements name lowest versions, not exact ones. A later installation can therefore get other versions than the ones tested here.
- `frontend/dist/index.html` is in Git although the rest of `frontend/dist` is ignored. After a fresh clone the page stays blank until the interface is built (README, step 5). The image builds it itself.
- The Jenkinsfile writes the address into the request without escaping quotation marks. The address comes from the person who may start the build.

**Not connected**

- `SLACK_WEBHOOK_URL`, `TEAMS_WEBHOOK_URL` and the `QA_SMTP_` settings have no effect. Only `exports/integrations.py` reads them, and only tests call it. Runs notify the addresses in `notification_webhooks` and `jira_webhook_url`.

---

## J. Release readiness assessment

**Ready for staging deployment, under these conditions:**

1. `QA_API_KEY` is set, and a reverse proxy provides TLS. The port is not open to the internet directly.
2. `QA_MUTATION_TARGETS` names your isolated test systems. Otherwise the permission to change data stays off.
3. Runs from before this version are deleted, or the passwords used in them are changed.
4. Existing environments get Pillow 13 and `fpdf2` 2.8.8 (section H.3). A new image has them already.
5. The missing Chromium sandbox in the container is accepted, or the system permits user namespaces.

**Why not less:** the weaknesses that were found are corrected and covered by tests, and most were reproduced on the old code first. The complete suite passes on three Python versions, and the container was started, used, stopped and started again with real test runs.

**Why not more:** nobody independent has examined it yet, and it has run for hours, not weeks. For production these points are missing:

- an independent security test
- user accounts or a proxy with sign-in, and a record of who did what
- exact package versions
- the pipelines run once on GitHub or Jenkins
- limits for memory and processes, backups and monitoring
- the Chromium sandbox in the container

This assessment does not say that HINSHO is free of vulnerabilities. It says which ones were looked for, which were found and what was done about them.

---

## Appendix 1: Code quality review

No refactoring was done. The review found no import cycles.

### Duplicates, unused parts, error handling

| Observation | Detail | Advice |
| :--- | :--- | :--- |
| Modules used by tests only | `logic/adaptive_execution_controller.py` (719 lines), `logic/workflow_synthesizer.py` (1,338), `logic/workflow_recovery_manager.py` (253), `exports/integrations.py` (293) | Decide whether they are planned. Tests cover them, so they do no harm |
| Modules imported but never called | `testing/sqli_probe.py`, `xss_probe.py`, `sensitive_data_probe.py`. `browser.py` has its own probes | Connect or remove them together with their imports |
| Same function twice | `_neg_decision` and `_mut_decision` in `browser.py`, `_safe_json_load` and `_safe_json`, `_is_valid_authenticated_url` in two modules, `plan`, `enrich` and `chat_about_run` three times in `reasoning.py` | Merge when these places are changed anyway |
| Unused imports | 72, before 76 | Remove with a linter in a change of its own |
| Errors that are swallowed | 200 of 414 broad handlers do nothing with the error, before 216 of 418. Most stand around optional information of a page | All handlers around protective checks were read. One let a page open without the guard, see N6 |
| Connections and browsers | All 41 functions that open the database close it. Browsers are closed on every path, see R2 | None |

### The 14 old interface files

None of them is imported any more, and none is in the build. They are safe to remove from a technical point of view. **They were not deleted**, because eight of them exist only in the working tree or have changes there:

| State in Git | Files | Before removing |
| :--- | :--- | :--- |
| Committed, unchanged | `src/components/`: `AccessibilityScore`, `ChatInterface`, `CoverageView`, `FlowGraph`, `FunctionalTestsView`, `Schedule` | Nothing. Git can restore them |
| Committed, with uncommitted changes | `src/index.css`, `src/components/`: `Dashboard`, `FindingsTable`, `RunDetail` | Commit or save the changes first |
| Not in Git | `src/artifacts.js`, `src/components/`: `RunProgress`, `SiteTestViews`, `WorkflowOrchestrationView` | Commit or save them first |

### The four old scripts in `scratch/`

`test_phase_7_3_8_1_acceptance.py`, `verify_fresh_source_install.py`, `verify_phase_7_3_8_2_system.py` and `verify_phase_7_3_10_docker_audit.py` belong to earlier phases. Neither the product nor the test suite uses them. Two of them look for the old product name on the page and would fail today. Earlier reports in `docs/` name them as evidence. They are safe to remove once nobody needs their procedures. They are not in Git, so save them first if in doubt. The same is true for `verify_phase_7_3_9_docker.py` in the same folder.

In the main folder, `fix.py` and `fix_db.py` deserve attention: the first rewrites a file at a path that no longer exists, the second marks all running tests in the database as completed. `debug_login.py`, `inspect_form.py` and `test_browser.py` are old experiments. All five are in Git and can be restored.

---

## Appendix 2: Files

No file was removed. Only the two hashed files of the old interface build in `frontend/dist/assets/` were replaced by those of the new one.

### New (20)

| Area | Files |
| :--- | :--- |
| Protection | `qa_agent/logic/guarded_http.py` (requests of HINSHO itself), `qa_agent/browsering/permitted_controls.py` (what may be pressed), `qa_agent/browsering/recordings.py` (cleaning of recordings), `qa_agent/exports/http_protection.py` (access, headers, limits) |
| Interface | `frontend/public/start.js`, and in `frontend/dist/`: `start.js` and two build files. The script moved out of the page so that the page can forbid inline scripts |
| Tests | `tests/`: `test_api_description_safety.py`, `test_api_hardening.py`, `test_browser_redirect_safety.py`, `test_confidential_data.py`, `test_guarded_requests.py`, `test_mutation_safety.py`, `test_slow_answers.py`, `test_unchecked_requests.py`, and the test servers `dangerous_site.py`, `local_internet.py`, `web_socket_site.py` |
| Documents | This report |

### Changed (59)

| Area | Files |
| :--- | :--- |
| `qa_agent/browsering/` | `browser.py`, `functional_executor.py`, `sessions.py`, `site_explorer.py` |
| `qa_agent/core/` | `database.py`, `models.py`, `redaction.py` |
| `qa_agent/exports/` | `background_runs.py`, `integrations.py`, `reporting.py`, `scheduler.py`, `server.py`, `system_info.py` |
| `qa_agent/logic/` | `adaptive_engine.py`, `autonomous_service.py`, `element_semantics.py`, `network_guard.py`, `run_control.py`, `safety.py`, `scenario_generator.py`, `scenario_runner.py`, `site_test_pipeline.py`, `workflow_execution_engine.py` |
| `qa_agent/testing/` | `api.py`, `audits.py`, `authorization.py`, `functional.py`, `load.py`, `verification.py`, `visual.py` |
| Other parts of `qa_agent/` | `cli.py`, `orchestration/agent.py` |
| `frontend/` | `index.html`, `vite.config.js`, `dist/index.html`, and in `src/`: `features/newtest/request.js`, `features/runs/Comparison.jsx`, `features/runs/RunOverview.jsx`, `layout/CommandPalette.jsx`, `pages/Reports.jsx`, `pages/Settings.jsx`, `styles/base.css` |
| `tests/` | `controlled_sites.py`, `test_autonomous_site_test.py`, `test_dashboard.py`, `test_phase_7_2_2_remediation.py`, `test_run_history.py` |
| Delivery | `compose.yaml`, `render.yaml`, `Jenkinsfile`, `.github/workflows/qa-agent.yml`, `.github/workflows/qa_run.yml`, `pyproject.toml`, `requirements.txt`, `.env.example`, `.env.docker.example` |
| Documents | `README.md`, `docs/ARCHITECTURE.md`, and notes in `docs/HINSHO_BRANDING_AND_PREMIUM_UI_UX_REPORT.md` at four points that are corrected now |

### Changed afterwards by the update of the interface packages

| Area | Files |
| :--- | :--- |
| `frontend/` | `package.json`, `package-lock.json`, `dist/index.html` with the two build files next to it, and in `src/`: `App.jsx` and the import line of 22 other files |
| Documents | `README.md` (Node.js 20 or later), `THIRD_PARTY_NOTICES.md` and this report |

### Changed afterwards by the last two corrections

| Area | Files |
| :--- | :--- |
| `qa_agent/exports/` | `site_report.py` |
| `frontend/` | The build in `dist/`, and in `src/`: `lib/status.js`, `features/runs/RunOverview.jsx`, `features/scenarios/Workflow.jsx`, `pages/Overview.jsx`, `pages/Reports.jsx` |
| `tests/` | `stored_runs.py`, `test_adaptive_engine.py`, `test_dashboard.py`, `test_reports.py` |
| Documents | `README.md` (number of tests) and this report |

The structure of the database, the addresses of the API and the names of settings are unchanged. The settings `QA_MUTATION_TARGETS` and `QA_VERIFICATION_DATABASES` are new.
