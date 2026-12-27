"""Write the HINSHO logo files in ``frontend/public`` from the geometry in ``qa_agent.core.brand``.

Usage: ``python scripts/generate_brand_assets.py`` (needs the Chromium that Playwright installs and Pillow).
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qa_agent.core import brand  # noqa: E402

PUBLIC = ROOT / "frontend" / "public"


def write_vectors() -> None:
    (PUBLIC / "brand").mkdir(parents=True, exist_ok=True)
    files = {
        "favicon.svg": brand.tile_svg(small=True),
        "brand/hinsho-icon.svg": brand.tile_svg(),
        "brand/hinsho-logo-on-dark.svg": brand.logo_svg(on_dark=True),
        "brand/hinsho-logo-on-light.svg": brand.logo_svg(),
        "brand/hinsho-mark-on-dark.svg": brand.mark_svg(on_dark=True),
        "brand/hinsho-mark-on-light.svg": brand.mark_svg(),
    }
    for name, svg in files.items():
        (PUBLIC / name).write_text(svg + "\n", encoding="utf-8", newline="\n")


def write_bitmaps() -> None:
    from PIL import Image
    from playwright.sync_api import sync_playwright

    def render(page, svg: str, size: int) -> Image.Image:
        page.set_viewport_size({"width": size, "height": size})
        page.set_content(f"<style>*{{margin:0}}svg{{display:block;width:{size}px;height:{size}px}}</style>{svg}")
        return Image.open(io.BytesIO(page.screenshot(omit_background=True))).convert("RGBA")

    square = brand.tile_svg().replace('rx="11"', 'rx="0"')  # iOS rounds the corners itself
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        render(page, square, 180).save(PUBLIC / "apple-touch-icon.png", optimize=True)
        render(page, brand.tile_svg(), 512).save(PUBLIC / "brand" / "hinsho-icon-512.png", optimize=True)
        icons = [render(page, brand.tile_svg(small=True), size) for size in (48, 32, 16)]
        icons[0].save(PUBLIC / "favicon.ico", sizes=[(48, 48), (32, 32), (16, 16)], append_images=icons[1:])
        browser.close()


if __name__ == "__main__":
    write_vectors()
    write_bitmaps()
    for file in sorted(p for p in PUBLIC.rglob("*") if p.is_file()):
        print(f"{file.relative_to(ROOT)}  {file.stat().st_size} bytes")
