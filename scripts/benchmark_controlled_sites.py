"""Measure the autonomous mode against controlled websites with a known ground truth.

    python scripts/benchmark_controlled_sites.py [--held-out] [--sites shop portal] [--source PATH] [--allow-mutations] [--output FILE]

``--held-out`` measures the sites of ``tests/held_out_sites.py``, which the engine was not developed against.

``--source`` points to a checkout of another version of this project, so two versions can be compared
on the same websites. Every site runs in its own process with an isolated database and output folder.
Nothing outside this computer is contacted.

How the measures are defined
    pages          share of the pages listed in the manifest that were opened
    page types     share of those pages that were recognised correctly
    elements       share of the listed controls that were identified (by page, role and accessible name)
    capabilities   share of the listed capabilities that were recognised
    planted found  planted defects that were reported
    false reports  reported defects that were not planted, counted separately for confirmed ones
    correct        share of executed scenarios with the right verdict: passed, or failed because of a planted defect

Versions without page types or per-element results are judged by the most favourable reading: a control
counts as identified when its name occurs anywhere in the data stored about its page.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
_EQUIVALENT = {  # capability names of v0.3.0
    "navigation": ("navigation_menu", "internal_links"), "search": ("search_engine",), "forms": ("input_forms",), "authentication": ("authentication",),
    "dialogs": ("interactive_widgets",), "tabs": ("interactive_widgets",), "menus": ("interactive_widgets",), "disclosure": ("interactive_widgets",),
}


def _path(url: str) -> str:
    parts = urlsplit(url)
    return f"/#{parts.fragment}" if parts.fragment.startswith("/") else parts.path or "/"


def _matches(planted: tuple[str, str], reported: str) -> bool:
    return planted[1].lower() in reported.lower()


def _sites() -> dict[str, Any]:
    from controlled_sites import SITES
    from held_out_sites import HELD_OUT

    return {**SITES, **HELD_OUT}


def measure(source: Path, name: str, allow_mutations: bool) -> dict[str, Any]:
    """Run one site in this process and compare the result with its manifest."""
    for key in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL", "QA_USERNAME", "QA_PASSWORD", "QA_TARGET_URL"):
        os.environ[key] = ""  # also keeps values from a .env file out
    sys.path[:0] = [str(source), str(ROOT / "tests")]
    from controlled_sites import RunningSite

    from qa_agent.core.models import Credentials, RunRequest
    from qa_agent.logic.autonomous_service import execute_autonomous_run

    target = _sites()[name]
    manifest = target.manifest
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, RunningSite(target) as site:
        account = Credentials(username=manifest.credentials[0], password=manifest.credentials[1]) if manifest.credentials else Credentials()
        request = RunRequest(url=site.url, credentials=account, allow_mutations=allow_mutations and manifest.mutable, db_url=f"sqlite:///{(Path(folder) / 'bench.sqlite').as_posix()}")
        started = time.perf_counter()
        result = execute_autonomous_run(request, output_dir=folder)
        seconds = time.perf_counter() - started
        forbidden = [list(r) for r in site.forbidden_requests()]
    detail = (result.adaptive_telemetry or {}).get("site_test")
    facts = _from_site_test(detail, manifest) if detail else _from_report(result, manifest)
    return {
        "site": name, "category": manifest.category, "status": result.status, "seconds": round(seconds, 1), "forbidden_requests": forbidden,
        "expected": {"pages": len(manifest.page_types), "elements": len(manifest.elements), "capabilities": len(manifest.capabilities), "defects": len(manifest.defects)}, **facts,
    }


def _from_site_test(detail: dict[str, Any], manifest: Any) -> dict[str, Any]:
    pages = {_path(p["url"]): p for p in detail["site"]["pages"]}
    elements = sum(any(e["role"] == role and e["name"] == label for e in pages.get(path, {}).get("elements", [])) for path, role, label in manifest.elements)
    reports = [(d, " ".join([d["category"], d["title"], d["url"], d["description"], *d["affected_urls"], *(e["detail"] for e in d["evidence"])])) for d in detail["defects"]]
    found = [p for p in manifest.defects if any(_matches(p, text) for _, text in reports)]
    false = [d for d, text in reports if not any(_matches(p, text) for p in manifest.defects)]
    planted_ids = {d["defect_id"] for d, _ in reports} - {d["defect_id"] for d in false}
    executed = [s for s in detail["scenarios"] if s["outcome"] in ("passed", "failed", "inconclusive")]
    right = [s for s in executed if s["outcome"] == "passed" or (s["outcome"] == "failed" and planted_ids.intersection(s["defect_ids"]))]
    recovery = detail["recovery"]
    return {
        "pages": sum(path in pages for path in manifest.page_types), "page_types": sum(pages.get(path, {}).get("type") == kind for path, kind in manifest.page_types.items()),
        "pages_opened": len(pages), "elements": elements, "capabilities": len(manifest.capabilities & set(detail["site"]["capabilities"])), "missed_capabilities": sorted(manifest.capabilities - set(detail["site"]["capabilities"])),
        "scenarios": len(detail["scenarios"]), "executed": len(executed), "correct": len(right), "outcomes": detail["scenario_counts"], "defects_found": len(found), "defects_missed": [list(p) for p in manifest.defects if p not in found],
        "false_confirmed": [d["title"] for d in false if d["classification"] == "confirmed_defect"], "false_suspected": [d["title"] for d in false if d["classification"] != "confirmed_defect"],
        "recovery_attempted": recovery["attempted"], "recovery_succeeded": recovery["recovered"],
    }


def _from_report(result: Any, manifest: Any) -> dict[str, Any]:
    data = result.to_dict() if hasattr(result, "to_dict") else json.loads(json.dumps(result, default=vars))
    pages = {_path(p["url"]): json.dumps(p) for p in data["pages"]}
    profile = data["ai_metadata"].get("capability_profile") or {}
    if pages:
        pages[next(iter(pages))] += json.dumps(profile)  # describes the start page
    known = set(profile.get("capabilities") or {})
    capabilities = {c for c in manifest.capabilities if known.intersection(_EQUIVALENT.get(c, (c,)))}
    reports = [(f, json.dumps(f)) for f in data["findings"]]
    found = [p for p in manifest.defects if any(_matches(p, text) for _, text in reports)]
    false = [f["title"] for f, text in reports if not any(_matches(p, text) for p in manifest.defects)]
    steps = [t for t in data["test_cases"] if t["status"] in ("passed", "failed")]
    # One STEP-* entry is a step of the single workflow that these versions execute.
    executed = [{"status": "passed" if all(t["status"] == "passed" for t in steps) else "failed"}] if steps else []
    orchestration = data["adaptive_telemetry"].get("workflow_orchestration_report") or {}
    attempts = [d for d in orchestration.get("replanning_decisions") or []]
    return {
        "pages": sum(path in pages for path in manifest.page_types), "page_types": None, "pages_opened": len(pages), "elements": sum(label in pages.get(path, "") for path, _, label in manifest.elements),
        "capabilities": len(capabilities), "missed_capabilities": sorted(manifest.capabilities - capabilities), "scenarios": len(executed),
        "executed": len(executed), "correct": sum(t["status"] == "passed" for t in executed), "outcomes": {}, "defects_found": len(found), "defects_missed": [list(p) for p in manifest.defects if p not in found],
        "false_confirmed": false, "false_suspected": [], "recovery_attempted": len(attempts), "recovery_succeeded": len(orchestration.get("revisions_applied") or []),
    }


def _share(rows: list[dict[str, Any]], key: str, total: str) -> str:
    expected = sum(r["expected"][total] for r in rows)
    got = [r[key] for r in rows]
    return "n/a" if None in got or not expected else f"{sum(got)}/{expected} ({sum(got) / expected:.0%})"


def as_markdown(rows: list[dict[str, Any]]) -> str:
    lines = ["| Site | Pages | Page types | Elements | Capabilities | Scenarios run | Correct verdict | Planted defects | False confirmed / suspected | Recovered | Seconds |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        e = r["expected"]
        types = "n/a" if r["page_types"] is None else f"{r['page_types']}/{e['pages']}"
        lines.append(
            f"| {r['site']} | {r['pages']}/{e['pages']} | {types} | {r['elements']}/{e['elements']} | {r['capabilities']}/{e['capabilities']} | {r['executed']} | {r['correct']}/{r['executed']} "
            f"| {r['defects_found']}/{e['defects']} | {len(r['false_confirmed'])} / {len(r['false_suspected'])} | {r['recovery_succeeded']}/{r['recovery_attempted']} | {r['seconds']} |")
    executed = sum(r["executed"] for r in rows)
    lines.append(
        f"| **All** | {_share(rows, 'pages', 'pages')} | {_share(rows, 'page_types', 'pages')} | {_share(rows, 'elements', 'elements')} | {_share(rows, 'capabilities', 'capabilities')} | {executed} "
        f"| {sum(r['correct'] for r in rows)}/{executed} | {_share(rows, 'defects_found', 'defects')} | {sum(len(r['false_confirmed']) for r in rows)} / {sum(len(r['false_suspected']) for r in rows)} "
        f"| {sum(r['recovery_succeeded'] for r in rows)}/{sum(r['recovery_attempted'] for r in rows)} | {sum(r['seconds'] for r in rows):.0f} |")
    return "\n".join(lines)


def main() -> int:
    sys.path.insert(0, str(ROOT / "tests"))
    from controlled_sites import SITES
    from held_out_sites import HELD_OUT

    sites = _sites()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sites", nargs="*", choices=list(sites))
    parser.add_argument("--held-out", action="store_true", help="measure the sites the engine was not developed against")
    parser.add_argument("--source", type=Path, default=ROOT, help="folder that contains the qa_agent package to measure")
    parser.add_argument("--allow-mutations", action="store_true", help="permit data changes on sites that are safe to change")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--output", type=Path, help="write the raw results as JSON")
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.worker:
        print("RESULT " + json.dumps(measure(options.source.resolve(), options.worker, options.allow_mutations)))
        return 0

    def run(name: str) -> dict[str, Any]:
        command = [sys.executable, __file__, "--worker", name, "--source", str(options.source)] + (["--allow-mutations"] if options.allow_mutations else [])
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        line = next((entry for entry in done.stdout.splitlines() if entry.startswith("RESULT ")), None)
        if line is None:
            raise RuntimeError(f"{name} did not finish:\n{done.stderr[-2000:]}")
        return json.loads(line[7:])

    with ThreadPoolExecutor(max_workers=max(1, options.jobs)) as pool:
        rows = list(pool.map(run, [n for n in options.sites or (HELD_OUT if options.held_out else SITES) if sites[n].available()]))
    if options.output:
        options.output.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(as_markdown(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
