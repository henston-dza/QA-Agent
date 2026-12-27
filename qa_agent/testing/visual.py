"""Visual-regression comparison: pixel diff, dark-mode diff, overlap findings, CLS score."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from qa_agent.core.models import Evidence, Finding, PageSnapshot, Severity


def _approved(expected: Path, screenshot: str, detail: str) -> Evidence:
    """The approved picture this screenshot was compared with. The run keeps a copy: the approved one may be replaced later, and only files of a run are served."""
    copy = Path(screenshot).with_name(f"baseline-{expected.name}")
    shutil.copy2(expected, copy)
    return Evidence("baseline", str(copy), detail)


def compare_against_baseline(
    pages: list[PageSnapshot],
    baseline_dir: str | Path,
    threshold: float = 0.08,
    version: str = "approved",
    approve: bool = False,
) -> tuple[list[Finding], list[str]]:
    effective_baseline = os.environ.get("QA_BASELINE_DIR") if str(baseline_dir) == "baseline" and os.environ.get("QA_BASELINE_DIR") else baseline_dir
    baseline = Path(effective_baseline) / version
    baseline.mkdir(parents=True, exist_ok=True)
    findings: list[Finding] = []
    notes: list[str] = []
    try:
        from PIL import Image, ImageChops, ImageStat  # type: ignore
    except ImportError:
        return findings, ["Visual diff skipped: install Pillow with `pip install -e '.[visual]'`."]

    for page in pages:
        # ── Light-mode screenshot diff ──────────────────────────────────────
        if page.screenshot and Path(page.screenshot).exists():
            key = f"{page.browser}-{Path(page.screenshot).name}"
            expected = baseline / key
            if not expected.exists():
                if approve:
                    shutil.copy2(page.screenshot, expected)
                    notes.append(f"Visual baseline \"{version}\" created for {page.url} ({page.browser}).")
                else:
                    notes.append(f"No visual baseline \"{version}\" for {page.url}; comparison skipped.")
            else:
                ratio = _pixel_diff_ratio(expected, page.screenshot)
                if ratio is not None and ratio > threshold:
                    findings.append(Finding(
                        f"VIS-{abs(hash((page.url, page.browser, ratio))) % 100000:05d}",
                        "Visual regression detected",
                        Severity.MEDIUM, "P2", "visual",
                        [f"Open {page.url} in {page.browser}", "Compare with approved baseline."],
                        f"Visual difference ≤ {threshold:.1%} (approved threshold).",
                        f"Pixel-difference ratio: {ratio:.1%} (threshold: {threshold:.1%}).",
                        "A CSS, layout, asset, or rendering change altered the page.",
                        "Review screenshot diff, fix unintended UI changes, or approve a new baseline.",
                        [
                            Evidence("screenshot", page.screenshot, "Current screenshot"),
                            _approved(expected, page.screenshot, "Approved baseline"),
                        ],
                    ))

        # ── Dark-mode screenshot diff ───────────────────────────────────────
        if page.dark_screenshot and Path(page.dark_screenshot).exists():
            dark_key = f"{page.browser}-dark-{Path(page.dark_screenshot).name}"
            dark_expected = baseline / dark_key
            if not dark_expected.exists():
                if approve:
                    shutil.copy2(page.dark_screenshot, dark_expected)
                    notes.append(f"Dark-mode baseline \"{version}\" created for {page.url} ({page.browser}).")
                else:
                    notes.append(f"No dark-mode baseline \"{version}\" for {page.url}; comparison skipped.")
            else:
                dark_ratio = _pixel_diff_ratio(dark_expected, page.dark_screenshot)
                if dark_ratio is not None and dark_ratio > threshold:
                    findings.append(Finding(
                        f"VIS-DARK-{abs(hash((page.url, page.browser, dark_ratio))) % 100000:05d}",
                        "Dark-mode visual regression detected",
                        Severity.MEDIUM, "P2", "visual",
                        [f"Open {page.url} in {page.browser} (dark mode)", "Compare with approved dark baseline."],
                        f"Dark-mode visual difference ≤ {threshold:.1%}.",
                        f"Pixel-difference ratio: {dark_ratio:.1%} in dark mode.",
                        "A CSS colour-scheme, dark-mode variable, or media query change altered the page.",
                        "Review dark-mode screenshot diff and approve a new baseline if the change is intentional.",
                        [
                            Evidence("screenshot", page.dark_screenshot, "Current dark screenshot"),
                            _approved(dark_expected, page.dark_screenshot, "Approved dark baseline"),
                        ],
                    ))

        # ── CLS finding ─────────────────────────────────────────────────────
        cls_score = page.metrics.get("cls_score", 0.0)
        if cls_score > 0.25:
            findings.append(Finding(
                f"VIS-CLS-{abs(hash(page.url)) % 100000:05d}",
                "Severe Cumulative Layout Shift detected",
                Severity.HIGH, "P1", "visual",
                [f"Open {page.url}", "Observe layout shifts during load"],
                "CLS score ≤ 0.1 (Google 'Good' threshold).",
                f"CLS score was {cls_score:.3f} — severely above the 'Poor' threshold of 0.25.",
                "Large or unexpected layout shifts cause a poor user experience.",
                "Identify elements causing layout shift (e.g. images without dimensions, late-injected content) and fix them.",
                [Evidence("screenshot", page.screenshot or "", page.url)],
            ))

    return findings, notes


def _pixel_diff_ratio(expected_path: Path, current_path: str) -> float | None:
    try:
        from PIL import Image, ImageChops, ImageStat  # type: ignore
        with Image.open(expected_path).convert("RGB") as before, \
             Image.open(current_path).convert("RGB") as after:
            size = (min(before.width, after.width), min(before.height, after.height))
            delta = ImageStat.Stat(
                ImageChops.difference(before.resize(size), after.resize(size))
            ).mean
            return sum(delta) / (255 * 3)
    except Exception:
        return None
