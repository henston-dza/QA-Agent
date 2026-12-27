"""The HINSHO identity is one and the same in the application, its image files, reports, API and command line."""
from __future__ import annotations

import importlib.util
import re
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from stored_runs import result

from qa_agent import cli
from qa_agent.core import brand
from qa_agent.exports.reporting import write_reports
from qa_agent.exports.server import app

ROOT = Path(__file__).parent.parent
FRONTEND = ROOT / "frontend"
OLD_NAMES = re.compile(r"(?i:nexora)|\bQA Agent\b|\bAutonomous QA\b|Autonomous AI (?:Software )?Testing Agent")


def _generator():
    spec = importlib.util.spec_from_file_location("generate_brand_assets", ROOT / "scripts" / "generate_brand_assets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_application_and_the_reports_draw_the_same_logo() -> None:
    source = (FRONTEND / "src" / "brand" / "Logo.jsx").read_text(encoding="utf-8")
    in_application = dict(re.findall(r"const (\w+) = '([^']+)'", source))
    for name in ("MARK_PILLARS", "MARK_PATH", "WORDMARK_SOLID", "WORDMARK_LINE", "PRODUCT_NAME", "PRODUCT_DESCRIPTION", "TAGLINE"):
        assert in_application[name] == getattr(brand, name), name


def test_the_image_files_come_from_this_geometry(tmp_path) -> None:
    generator = _generator()
    with patch.object(generator, "PUBLIC", tmp_path):
        generator.write_vectors()
    made = [file.relative_to(tmp_path) for file in tmp_path.rglob("*.svg")]
    assert len(made) == 6
    for file in made:
        assert (FRONTEND / "public" / file).read_text(encoding="utf-8") == (tmp_path / file).read_text(encoding="utf-8"), f"{file}: run scripts/generate_brand_assets.py"


@pytest.mark.parametrize(("name", "sizes"), [("apple-touch-icon.png", {(180, 180)}), ("brand/hinsho-icon-512.png", {(512, 512)}), ("favicon.ico", {(16, 16), (32, 32), (48, 48)})])
def test_the_bitmaps_have_the_sizes_that_browsers_ask_for(name: str, sizes: set[tuple[int, int]]) -> None:
    image_module = pytest.importorskip("PIL.Image")
    with image_module.open(FRONTEND / "public" / name) as image:
        assert set(image.info.get("sizes") or {image.size}) == sizes
        assert len(image.convert("RGB").getcolors(100000)) > 2  # neither empty nor one plain area


@pytest.mark.parametrize("folder", ["", "dist"])
def test_the_start_page_names_the_product_and_finds_its_icons(folder: str) -> None:
    file = FRONTEND / folder / "index.html"
    if not file.exists():
        pytest.skip("the dashboard has not been built")
    page = file.read_text(encoding="utf-8")
    assert f"<title>{brand.PRODUCT_NAME} · {brand.PRODUCT_DESCRIPTION}</title>" in page
    icons = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]+)"', page)
    assert len(icons) == 3
    for icon in icons:
        assert (FRONTEND / "public" / icon.lstrip("/")).is_file(), icon
        if folder and (FRONTEND / folder / "assets").is_dir():
            assert (FRONTEND / folder / icon.lstrip("/")).is_file(), f"{icon} was not copied by the build"
    assert brand.MARK_PATH in page and brand.MARK_PILLARS in page  # the loading screen


def _application_modules() -> set[Path]:
    """Every source file the dashboard is made of, found by following its imports."""
    found, waiting = set(), [FRONTEND / "src" / "main.jsx"]
    while waiting:
        file = waiting.pop().resolve()
        if file in found:
            continue
        found.add(file)
        for target in re.findall(r"""(?:from|import|@import)\s*\(?\s*['"](\.[^'"]*)['"]""", file.read_text(encoding="utf-8")):
            options = [file.parent / f"{target}{ending}" for ending in ("", ".jsx", ".js", ".css", "/index.js")]
            waiting.append(next(option for option in options if option.is_file()))
    return found


def _texts() -> list[Path]:
    single = ["README.md", "THIRD_PARTY_NOTICES.md", "docs/ARCHITECTURE.md", "pyproject.toml", "requirements.txt", ".env.example", ".env.docker.example", "frontend/index.html", "frontend/dist/index.html"]
    folders = [(FRONTEND / "public", "*.svg"), (ROOT / "qa_agent", "*.py")]
    return [ROOT / name for name in single if (ROOT / name).is_file()] + [file for folder, pattern in folders for file in folder.rglob(pattern)] + sorted(_application_modules())


def test_no_old_name_is_left_where_people_read() -> None:
    texts = _texts()
    assert {page.resolve() for page in (FRONTEND / "src" / "pages").glob("*.jsx")} <= set(texts)
    # The folder of a checkout and the user agent keep their technical names.
    found = [f"{file.relative_to(ROOT)}: {match[0]}" for file in texts for match in OLD_NAMES.finditer(re.sub(r"[A-Z]:\\[^\"\n]*", "", file.read_text(encoding="utf-8")))]
    assert found == []


def test_the_documents_introduce_the_product() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert brand.PRODUCT_NAME in readme.split("\n## ", 1)[0] and brand.PRODUCT_DESCRIPTION in readme
    assert brand.TAGLINE in readme


def test_every_report_format_carries_the_identity(tmp_path) -> None:
    folder = write_reports(result("run_brand", "http://a.test", str(tmp_path), name="River Trust"))
    page = (folder / "report.html").read_text(encoding="utf-8")
    assert f"aria-label=\"{brand.PRODUCT_NAME}\"" in page and brand.FULL_NAME in page and "<title>River Trust: test report run_brand</title>" in page
    assert f"/Creator ({brand.PRODUCT_NAME})".encode() in (folder / "report.pdf").read_bytes()
    with zipfile.ZipFile(folder / "findings.xlsx") as workbook:
        assert f"<dc:creator>{brand.PRODUCT_NAME}</dc:creator>" in workbook.read("docProps/core.xml").decode()
    assert f'"name": "{brand.PRODUCT_NAME}"' in (folder / "allure-results" / "executor.json").read_text(encoding="utf-8")
    for file in folder.rglob("*"):
        if file.suffix in (".html", ".json", ".xml", ".csv"):
            assert not OLD_NAMES.search(file.read_text(encoding="utf-8")), file.name


def test_the_api_and_the_command_line_introduce_the_product(capsys) -> None:
    assert (app.title, app.summary) == (f"{brand.PRODUCT_NAME} API", brand.FULL_NAME)
    with patch.object(sys, "argv", ["qa-agent", "--help"]), pytest.raises(SystemExit) as ended:
        cli.main()
    assert ended.value.code == 0
    shown = " ".join(capsys.readouterr().out.split())
    assert f"{brand.PRODUCT_NAME}: {brand.PRODUCT_DESCRIPTION}" in shown and "usage: qa-agent" in shown  # the command keeps its name
