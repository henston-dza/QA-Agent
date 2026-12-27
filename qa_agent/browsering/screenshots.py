"""Taking screenshots that survive a busy machine."""
from __future__ import annotations

from pathlib import Path
from typing import Any

_TRANSIENT = "Unable to capture screenshot"
_PAUSE_MS = 250


def count_evidence(folder: Path | None) -> int:
    """How many evidence files a run has stored so far."""
    return sum(1 for f in folder.iterdir() if f.is_file()) if folder is not None and folder.is_dir() else 0


def take_screenshot(page: Any, path: str | Path, **options: Any) -> None:
    """Store a screenshot; repeat it once if the browser could not capture the picture.

    Chromium answers with this error now and then although the page is fine, and succeeds a moment
    later. Every other error, such as a timeout or a closed page, is passed on at once.
    """
    try:
        page.screenshot(path=str(path), **options)
    except Exception as exc:
        if _TRANSIENT not in str(exc):
            raise
        page.wait_for_timeout(_PAUSE_MS)
        page.screenshot(path=str(path), **options)
