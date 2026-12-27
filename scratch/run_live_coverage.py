"""Execute bounded live run against local OWASP Juice Shop and print Coverage Intelligence metrics."""
import json
import time
from qa_agent.core.models import RunRequest
from qa_agent.orchestration.agent import AutonomousTestingAgent
from qa_agent.browsering.browser import PlaywrightBrowser

def main():
    req = RunRequest(
        url="http://localhost:3001/#/",
        application_name="OWASP Juice Shop",
        description="OWASP Juice Shop vulnerable web application for functional and coverage testing",
        environment="local",
        max_pages=4,
        max_depth=1,
        allow_mutations=True,
        security_authorized=True,
        headless=True,
        browser_names=["chromium"],
    )

    agent = AutonomousTestingAgent(PlaywrightBrowser())
    start = time.perf_counter()
    print("Starting bounded live exploration of OWASP Juice Shop...")
    result = agent.run(req, "artifacts")
    elapsed = time.perf_counter() - start

    print(f"\n--- LIVE RUN COMPLETED ---")
    print(f"Run ID: {result.run_id}")
    print(f"Status: {result.status}")
    print(f"Duration: {elapsed:.1f}s")
    print(f"Pages explored: {len(result.pages)}")
    print(f"Test cases executed: {len(result.test_cases)}")
    print(f"Findings: {len(result.findings)}")

    cov = result.coverage or {}
    metrics = cov.get("metrics", {}) or {}
    print(f"\n--- COVERAGE INTELLIGENCE METRICS ---")
    print(f"Page Coverage: {metrics.get('page_coverage_explanation')}")
    print(f"Element Coverage: {metrics.get('element_coverage_explanation')}")
    print(f"Transition Coverage: {metrics.get('transition_coverage_explanation')}")
    print(f"Assertion Pass Rate: {metrics.get('assertion_pass_rate_explanation')}")
    print(f"Transitions Breakdown: Verified={metrics.get('verified_transitions')}, Attempted={metrics.get('attempted_transitions')}, Failed={metrics.get('failed_transitions')}, Blocked={metrics.get('blocked_transitions')}, Untested={metrics.get('untested_transitions')}")

    # Check Invariant
    disc = metrics.get('discovered_transitions', 0)
    v = metrics.get('verified_transitions', 0)
    f = metrics.get('failed_transitions', 0)
    b = metrics.get('blocked_transitions', 0)
    u = metrics.get('untested_transitions', 0)
    att = metrics.get('attempted_transitions', 0)
    assert disc == v + f + b + u, f"Invariant violated: {disc} != {v}+{f}+{b}+{u}"
    assert att == v + f, f"Attempted invariant violated: {att} != {v}+{f}"
    print(f"\n[OK] TRANSITION PARTITION INVARIANT VERIFIED: {disc} discovered == {v} verified + {f} failed + {b} blocked + {u} untested")
    print(f"[OK] ATTEMPTED LIFECYCLE AGGREGATE VERIFIED: {att} attempted == {v} verified + {f} failed")

    inc_gains = cov.get("incremental_gains", []) or []
    print(f"\n--- INCREMENTAL COVERAGE GAINS ({len(inc_gains)}) ---")
    for ig in inc_gains[:10]:
        print(f"[{'GAIN' if ig.get('credit_awarded') else 'REDUNDANT'}] {ig.get('test_id')} ({ig.get('provenance')}): {ig.get('credit_summary')}")

    gaps = cov.get("gaps", []) or []
    print(f"\n--- RANKED COVERAGE GAPS ({len(gaps)}) ---")
    for g in gaps[:5]:
        print(f"[{g.get('priority').upper()} {g.get('score')}] {g.get('id')}: {g.get('target')} - {g.get('reasons')[0]}")

    rec = cov.get("recommended_tests", []) or []
    print(f"\n--- RECOMMENDED ADDITIONAL TESTS ({len(rec)}) ---")
    for t in rec:
        print(f"[{t.get('provenance')}] {t.get('id')}: {t.get('title')} ({t.get('priority')}) - {t.get('rationale')}")

    # Check generated artifacts
    from pathlib import Path
    art_dir = Path("artifacts") / result.run_id
    print(f"\n--- ARTIFACT VERIFICATION ---")
    print(f"report.json: {(art_dir / 'report.json').exists()} ({round((art_dir / 'report.json').stat().st_size / 1024, 1)} KB)")
    print(f"report.html: {(art_dir / 'report.html').exists()} ({round((art_dir / 'report.html').stat().st_size / 1024, 1)} KB)")
    print(f"coverage.csv: {(art_dir / 'coverage.csv').exists()} ({round((art_dir / 'coverage.csv').stat().st_size / 1024, 1)} KB)")

if __name__ == "__main__":
    main()

