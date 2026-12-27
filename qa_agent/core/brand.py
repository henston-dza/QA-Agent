"""The HINSHO identity: names, colours and the geometry of the logo.

Everything Python renders (reports, API title, command line) takes the identity from here, and
``scripts/generate_brand_assets.py`` writes the image files in ``frontend/public`` from the same
geometry. ``frontend/src/brand/Logo.jsx`` holds the React version; ``tests/test_branding.py`` keeps
the copies equal. Technical names (package ``qa_agent``, command ``qa-agent``, API routes,
environment variables) are not part of the identity and stay unchanged.
"""
from __future__ import annotations

PRODUCT_NAME = "HINSHO"
PRODUCT_DESCRIPTION = "Autonomous AI Software Testing Platform"
TAGLINE = "Autonomous Intelligence. Adaptive Testing."
FULL_NAME = f"{PRODUCT_NAME} – {PRODUCT_DESCRIPTION}"

# The mark, on a 48 x 48 grid: an H made of two offset pillars, the state before and the verified
# state after, and the stepping path the platform finds between them.
MARK_PILLARS = "M6 12.5h8.5V42H6z M33.5 6H42v29.5h-8.5z"
MARK_PATH = "M13.5 25.75H16.95L27.95 14.75H34.5V22.25H31.05L20.05 33.25H13.5z"

# The same mark fitted to whole pixels at 16 and 32 px, for browser tabs.
SMALL_PILLARS = "M6 10h6v16H6z M20 6h6v16h-6z"
SMALL_PATH = "M11 16H13.17L17.17 12H21V16H18.83L14.83 20H11z"

# The wordmark, 159 x 28. Drawn, so it never depends on an installed font.
WORDMARK_SOLID = (
    "M0 0h5v11.5h12.5V0h5v28h-5V16.5H5V28H0z M30.5 0h5v28h-5z "
    "M43.5 0h5.6L62 19.8V0h5v28h-5.6L48.5 8.2V28h-5z M103.5 0h5v11.5H121V0h5v28h-5V16.5h-12.5V28h-5z"
)
WORDMARK_LINE = (
    "M93.1 8.3A5.9 5.9 0 0 0 87.2 2.5H82.3A5.75 5.75 0 0 0 82.3 14H88A5.75 5.75 0 0 1 88 25.5H82.5A5.9 5.9 0 0 1 76.6 19.7 "
    "M146 2.5a10.5 10.5 0 0 1 10.5 10.5v2a10.5 10.5 0 0 1-21 0v-2A10.5 10.5 0 0 1 146 2.5z"
)

INK_ON_DARK, ACCENT_ON_DARK = "#f1f2ef", "#5fd0d8"
INK_ON_LIGHT, ACCENT_ON_LIGHT = "#14171a", "#0e8596"
TILE = "#14171b"


def mark_shapes(ink: str, accent: str, small: bool = False) -> str:
    """The two shapes of the mark, without the surrounding ``<svg>``."""
    path, pillars = (SMALL_PATH, SMALL_PILLARS) if small else (MARK_PATH, MARK_PILLARS)
    return f'<path fill="{accent}" d="{path}"/><path fill="{ink}" d="{pillars}"/>'


def mark_svg(on_dark: bool = False, size: int | None = None) -> str:
    """The mark alone, coloured for a dark or a light background."""
    ink, accent = (INK_ON_DARK, ACCENT_ON_DARK) if on_dark else (INK_ON_LIGHT, ACCENT_ON_LIGHT)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"{_size(size, size)} role="img" aria-label="{PRODUCT_NAME}">{mark_shapes(ink, accent)}</svg>'


def logo_svg(on_dark: bool = False, height: int | None = None) -> str:
    """Mark and wordmark side by side, coloured for a dark or a light background."""
    return _logo(*((INK_ON_DARK, ACCENT_ON_DARK) if on_dark else (INK_ON_LIGHT, ACCENT_ON_LIGHT)), height)


def logo_inline(height: int) -> str:
    """The logo for a web page that is light or dark: it takes the text colour and ``--accent-mark`` of the page."""
    return _logo("currentColor", "var(--accent-mark)", height)


def _logo(ink: str, accent: str, height: int | None) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 186 36"{_size(round(height * 186 / 36) if height else None, height)} role="img" aria-label="{PRODUCT_NAME}">'
        f'<g transform="translate(-6 -6)">{mark_shapes(ink, accent)}</g>'
        f'<g transform="translate(49.5 6) scale(.857)"><path fill="{ink}" d="{WORDMARK_SOLID}"/>'
        f'<path fill="none" stroke="{ink}" stroke-width="5" d="{WORDMARK_LINE}"/></g></svg>'
    )


def tile_svg(small: bool = False) -> str:
    """The app icon: the mark on a dark tile. ``small`` is the version for browser tabs."""
    box, radius = (32, 7) if small else (48, 11)
    shapes = mark_shapes(INK_ON_DARK, ACCENT_ON_DARK, small)
    inner = shapes if small else f'<g transform="translate(7.2 7.2) scale(.7)">{shapes}</g>'
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box} {box}" role="img" aria-label="{PRODUCT_NAME}">'
        f'<rect width="{box}" height="{box}" rx="{radius}" fill="{TILE}"/>{inner}</svg>'
    )


def _size(width: int | None, height: int | None) -> str:
    return (f' width="{width}"' if width else "") + (f' height="{height}"' if height else "")
