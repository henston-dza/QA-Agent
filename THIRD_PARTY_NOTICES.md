# Third-Party Notices & Dependency Inventory

**Project:** HINSHO (`autonomous-ai-testing-agent` v0.3.0)  
**Generated:** 2026-12-04

> [!NOTE]
> **Project License Status:** This repository is released under the [MIT License](LICENSE). All third-party license identifiers below are reported factually from package metadata observed during clean Python 3.12 installation and `frontend/package-lock.json` inspection. Collecting these identifiers does not constitute formal legal review or compliance sign-off, and MIT licensing applies only to this project's source code—not third-party dependencies.

---

## 1. Python Dependencies (Clean Python 3.12 Install via `requirements.txt` + `pyproject.toml`)

### Direct & Core Runtime Dependencies

| Package | Version (Clean Py 3.12) | License Identifier (from package metadata) |
| :--- | :--- | :--- |
| `playwright` | `1.65.3` | `Apache-2.0` |
| `pillow` | `13.0.0` | `MIT-CMU` |
| `fastapi` | `0.165.1` | `MIT` |
| `uvicorn` | `0.55.0` | `BSD-3-Clause` |
| `python-dotenv` | `1.2.4` | `BSD-3-Clause` |
| `psycopg2-binary` *(optional DB)* | `2.9.13` | `LGPL with exceptions` |
| `fpdf2` | `2.9.0` | `LGPL-3.0-only` |
| `psutil` | `7.2.2` | `BSD-3-Clause` |
| `locust` *(optional load)* | `2.48.0` | `MIT` |
| `pytesseract` *(optional OCR)* | `0.3.13` | `Apache License 2.0` |

### Transitive & Test Dependencies Observed in Clean Python 3.12 Environment

| Package | Version | License Identifier (from package metadata) |
| :--- | :--- | :--- |
| `annotated-doc` | `0.0.7` | `MIT` |
| `annotated-types` | `0.8.0` | `MIT` |
| `anyio` | `4.16.0` | `MIT` |
| `bidict` | `0.24.1` | `MPL-2.0` |
| `blinker` | `1.9.0` | `MIT License` |
| `brotli` | `1.2.1` | `MIT` |
| `certifi` | `2026.11.20` | `MPL-2.0` |
| `cffi` | `2.1.1` | `MIT-0` |
| `charset-normalizer` | `3.5.3` | `MIT` |
| `click` | `8.5.1` | `BSD-3-Clause` |
| `colorama` | `0.4.6` | `BSD License` |
| `ConfigArgParse` | `1.10.2` | `MIT` |
| `Flask` | `3.1.3` | `BSD-3-Clause` |
| `flask-cors` | `6.0.5` | `MIT` |
| `Flask-Login` | `0.6.3` | `MIT` |
| `fonttools` | `4.69.1` | `MIT` |
| `gevent` | `26.9.0` | `MIT` |
| `geventhttpclient` | `2.6.2` | `MIT` |
| `greenlet` | `3.5.6` | `MIT AND PSF-2.0` |
| `h11` | `0.16.0` | `MIT` |
| `idna` | `3.21` | `BSD-3-Clause` |
| `iniconfig` | `2.3.0` | `MIT` |
| `itsdangerous` | `2.2.0` | `BSD License` |
| `Jinja2` | `3.1.6` | `BSD License` |
| `MarkupSafe` | `3.0.4` | `BSD-3-Clause` |
| `msgpack` | `1.2.4` | `Apache-2.0` |
| `opentelemetry-api` | `1.45.3` | `Apache-2.0` |
| `packaging` | `26.4` | `Apache-2.0 OR BSD-2-Clause` |
| `pluggy` | `1.7.0` | `MIT` |
| `pycparser` | `3.12` | `BSD-3-Clause` |
| `pydantic` | `2.14.4` | `MIT` |
| `pydantic_core` | `2.50.5` | `MIT` |
| `Pygments` | `2.21.0` | `BSD-2-Clause` |
| `pytest` | `9.2.0` | `MIT` |
| `python-engineio` | `4.15.2` | `MIT` |
| `python-socketio` | `5.19.0` | `MIT` |
| `pywin32` | `312` | `PSF` |
| `pyzmq` | `27.3.0` | `BSD-3-Clause` |
| `requests` | `2.34.2` | `Apache-2.0` |
| `simple-websocket` | `1.1.0` | `MIT License` |
| `starlette` | `1.10.0` | `BSD-3-Clause` |
| `typing-inspection` | `0.4.5` | `MIT` |
| `typing_extensions` | `4.16.0` | `PSF-2.0` |
| `urllib3` | `2.8.0` | `MIT` |
| `websocket-client` | `1.9.2` | `Apache-2.0` |
| `Werkzeug` | `3.1.9` | `BSD-3-Clause` |
| `wsproto` | `1.3.2` | `MIT` |
| `zope.event` | `6.2` | `ZPL-2.1` |
| `zope.interface` | `8.7` | `ZPL-2.1` |

*Note on Host `.venv` Additional Test Tools:* `httpx` (`0.28.1`, `BSD-3-Clause`), `httpcore` (`1.0.9`, `BSD-3-Clause`), `defusedxml` (`0.7.1`, `PSFL`), and `PyYAML` (`6.0.3`, `MIT`) were also observed in the host development `.venv`.  
*Note on the Extra `test`:* Besides `pytest` it installs `httpx2` (`2.18.2`, `BSD-3-Clause`), `httpcore2` (`2.18.2`, `BSD-3-Clause`) and `truststore` (`0.10.5`, `MIT`). They are not part of the Docker image.  
*Note on System / Binary Distributions:* Playwright downloads Chromium / Chrome Headless Shell binaries (`chromium_headless_shell-1255`) subject to Chromium/Google third-party licenses.

---

## 2. Frontend Dependencies (`frontend/package-lock.json`, 122 Lockfile Entries)

*This section was read again from the lock file on 2026-12-24, after the update of React Router and Vite.*

### Direct & Dev Dependencies

| Package | Resolved Version | License Identifier |
| :--- | :--- | :--- |
| `react` | `18.3.1` | `MIT` |
| `react-dom` | `18.3.1` | `MIT` |
| `react-router` | `7.18.8` | `MIT` |
| `@types/react` | `18.3.31` | `MIT` |
| `@types/react-dom` | `18.3.7` | `MIT` |
| `@vitejs/plugin-react` | `4.7.0` | `MIT` |
| `vite` | `6.4.6` | `MIT` |

### Transitive Lockfile Summary (`frontend/package-lock.json`)
- `MIT`: 114 packages
- `ISC`: 5 packages
- `Apache-2.0`: 1 package
- `CC-BY-4.0`: 1 package
- `BSD-3-Clause`: 1 package
- Unverified / missing license fields in `frontend/package-lock.json`: 0 packages (full transitive lockfile entries should still be reviewed if redistributing bundled assets).
