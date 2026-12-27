"""Extended performance analysis: TTI, CPU, CLS, per-resource latency, slow queries."""
from __future__ import annotations

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity

try:
    import psutil as _psutil  # type: ignore
    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False


def start_cpu_measurement() -> object | None:
    """Prime psutil CPU counter before a page load; returns process handle or None."""
    if not _HAS_PSUTIL:
        return None
    try:
        proc = _psutil.Process()
        proc.cpu_percent(interval=None)  # prime – first call always returns 0
        return proc
    except Exception:
        return None


def finish_cpu_measurement(proc: object | None) -> float:
    """Read CPU % since start_cpu_measurement() was called."""
    if proc is None:
        return 0.0
    try:
        return float(proc.cpu_percent(interval=0.15))
    except Exception:
        return 0.0


def extract_resource_metrics(page) -> tuple[list[dict], float]:
    """Return (slow_resources list, slow_resource_count) from the Performance API."""
    try:
        resources: list[dict] = page.evaluate("""() =>
            performance.getEntriesByType('resource')
                .filter(r => r.duration > 0)
                .map(r => ({
                    name: r.name,
                    duration: r.duration,
                    transferSize: r.transferSize || 0,
                    initiatorType: r.initiatorType
                }))
        """)
        slow = [r for r in resources if r.get("duration", 0) > 2000]
        return slow, float(len(slow))
    except Exception:
        return [], 0.0


def get_tti(page) -> float:
    """Return TTI approximation from the long-task observer injected at init."""
    try:
        return float(page.evaluate("() => window.__qa_tti || 0") or 0)
    except Exception:
        return 0.0


def get_cls(page) -> float:
    """Return Cumulative Layout Shift score from the layout-shift observer."""
    try:
        return float(page.evaluate("() => window.__qa_cls || 0") or 0)
    except Exception:
        return 0.0


def performance_findings(snapshots: list[PageSnapshot], request: RunRequest) -> list[Finding]:
    """Generate additional performance findings from extended per-page metrics."""
    findings: list[Finding] = []
    for page in snapshots:
        if page.status and page.status >= 400:
            continue
        m = page.metrics
        url = page.url

        tti = m.get("tti_ms", 0.0)
        if tti > request.tti_threshold_ms:
            findings.append(_pf(
                "Time to Interactive exceeds threshold", Severity.MEDIUM, url,
                f"TTI completes within {request.tti_threshold_ms:.0f} ms.",
                f"Measured TTI was {tti:.0f} ms.",
            ))

        lcp = m.get("lcp_ms", 0.0)
        if lcp > 2500:
            findings.append(_pf(
                "Largest Contentful Paint exceeds 2.5 s threshold",
                Severity.HIGH if lcp > 4000 else Severity.MEDIUM,
                url,
                "LCP ≤ 2500 ms (Good per Web Vitals).",
                f"Measured LCP was {lcp:.0f} ms.",
            ))


        cls_score = m.get("cls_score", 0.0)
        if cls_score > request.cls_threshold:
            findings.append(_pf(
                "Cumulative Layout Shift is too high", Severity.MEDIUM, url,
                f"CLS score ≤ {request.cls_threshold:.2f} (Google 'Good' threshold).",
                f"Measured CLS was {cls_score:.3f}.",
            ))

        cpu = m.get("cpu_percent", 0.0)
        if cpu > 80:
            findings.append(_pf(
                "High CPU utilisation during page load", Severity.MEDIUM, url,
                "Page load does not cause CPU usage above 80%.",
                f"CPU peaked at {cpu:.1f}% during load.",
            ))

        slow_res_count = m.get("slow_resource_count", 0.0)
        if slow_res_count > 0:
            findings.append(_pf(
                "Slow resources detected (> 2 s each)", Severity.LOW, url,
                "Individual page resources load within 2 seconds.",
                f"{int(slow_res_count)} resource(s) took longer than 2 s to load.",
            ))

    return findings


def _pf(title: str, severity: Severity, url: str, expected: str, actual: str) -> Finding:
    return Finding(
        f"PERF-{abs(hash((title, url, actual))) % 100000:05d}",
        title, severity, "P2", "performance",
        [f"Open {url}", "Collect Web Vitals and navigation timing"],
        expected, actual,
        "Heavy JavaScript, unoptimised assets, or layout recalculations may be causing the issue.",
        "Profile with browser DevTools; optimise JS bundles, enable lazy loading, reduce layout shifts.",
        [Evidence("network", detail=url)],
    )
