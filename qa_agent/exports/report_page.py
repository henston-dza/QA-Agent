"""Frame and building blocks of the HTML report.

Styles, logo and graph are part of the page, so it opens without a network, follows the light or dark
setting of the reader and prints on white paper. Screenshots lie in the folder beside it; `in_one_file`
puts them into the page as well, for a copy that is passed on alone.

Arguments called ``*_html`` and the cells of tables are finished HTML; everything else is escaped here.
"""
from __future__ import annotations

import mimetypes
import re
from base64 import b64encode
from dataclasses import dataclass
from html import escape, unescape
from pathlib import Path
from typing import Any, Iterable

from qa_agent.core import brand

_LIGHT = (
    "--canvas:#fff;--surface:#f6f7f7;--line:#dfe3e4;--strong:#c6cccf;--ink:#14171a;--ink-2:#4b535c;--ink-3:#5f6872;--accent:#0a6c7b;--accent-mark:#0e8596;"
    "--pass:#0a7a45;--warn:#b47e0e;--fail:#c5302f;--serious:#b9521b;--slate:#7c858f;--pass-ink:#056b36;--warn-ink:#7f560a;--fail-ink:#b32626"
)
_DARK = (
    "--canvas:#0a0b0d;--surface:#121417;--line:#22262b;--strong:#31373f;--ink:#f1f2ef;--ink-2:#b2b8bf;--ink-3:#8b939c;--accent:#5fd0d8;--accent-mark:#5fd0d8;"
    "--pass:#42b079;--warn:#cd8817;--fail:#d9413f;--serious:#dd6f35;--slate:#6c747e;--pass-ink:#5cc78d;--warn-ink:#e0a63f;--fail-ink:#f2857f"
)
_STYLE = (
    ":root{color-scheme:light dark;" + _LIGHT + "}@media screen and (prefers-color-scheme:dark){:root{" + _DARK + "}}"
    + """
*{box-sizing:border-box}
html{scroll-behavior:smooth;-webkit-text-size-adjust:100%}
body{margin:0;background:var(--canvas);color:var(--ink);font:14px/1.55 'Inter',ui-sans-serif,system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}
.layout{display:grid;grid-template-columns:184px minmax(0,1fr);gap:0 52px;max-width:1280px;margin:0 auto;padding:32px 36px 64px}
.masthead{grid-column:1/-1;display:flex;justify-content:space-between;align-items:center;gap:16px;padding-bottom:20px;border-bottom:1px solid var(--line)}
.masthead span{color:var(--ink-3)}
nav{position:sticky;top:0;align-self:start;max-height:100vh;overflow:auto;padding:36px 0 24px;font-size:13px}
nav a{display:block;padding:4px 0;color:var(--ink-2)}
nav a:hover{color:var(--ink)}
main{min-width:0;padding-top:34px}
h1{margin:0;font-size:30px;line-height:1.2;font-weight:650;letter-spacing:-.018em;overflow-wrap:anywhere}
h2{margin:0 0 14px;font-size:19px;line-height:1.3;font-weight:650;letter-spacing:-.01em}
h3{margin:28px 0 8px;font-size:15px;font-weight:650}
h3 small{margin-left:10px;font-size:13px;font-weight:400;color:var(--ink-3)}
p{margin:8px 0;max-width:78ch;overflow-wrap:anywhere}
section{margin-top:44px;padding-top:26px;border-top:1px solid var(--line);scroll-margin-top:0}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
a:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:3px}
code{font:12.5px/1.5 ui-monospace,'Cascadia Mono','Segoe UI Mono',Consolas,monospace;overflow-wrap:anywhere}
td:first-child>code:only-child{white-space:nowrap}
small,.muted{color:var(--ink-3)}
.lead{margin:22px 0 0;font-size:17px;line-height:1.5;max-width:70ch}
.facts{display:flex;flex-wrap:wrap;gap:4px 18px;margin:12px 0 0;color:var(--ink-2)}
.pillars{display:flex;flex-wrap:wrap;gap:4px;margin:24px 0 10px}
.pillars i{width:9px;height:34px;border:1px solid var(--strong);border-radius:2px}
.pillars .is-pass{background:var(--pass);border-color:var(--pass)}.pillars .is-fail{background:var(--fail);border-color:var(--fail)}
.pillars .is-warn{background:var(--warn);border-color:var(--warn)}.pillars .is-slate{background:var(--slate);border-color:var(--slate)}
.legend{display:flex;flex-wrap:wrap;gap:4px 18px;margin:0;padding:0;list-style:none;color:var(--ink-2)}
.legend i{display:inline-block;width:9px;height:9px;margin-right:7px;border:1px solid var(--strong);border-radius:2px}
.legend b{color:var(--ink)}
.legend .is-pass{background:var(--pass);border-color:var(--pass)}.legend .is-fail{background:var(--fail);border-color:var(--fail)}
.legend .is-warn{background:var(--warn);border-color:var(--warn)}.legend .is-slate{background:var(--slate);border-color:var(--slate)}
.metrics-grid{display:grid;grid-template-columns:repeat(var(--columns),minmax(0,1fr));max-width:calc(var(--columns)*230px);gap:1px;margin:18px 0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--surface)}
.card{display:flex;flex-direction:column-reverse;justify-content:flex-end;gap:3px;padding:13px 16px 14px;box-shadow:0 0 0 1px var(--line)}
.card strong{font-size:21px;line-height:1.25;font-weight:650;letter-spacing:-.01em;overflow-wrap:anywhere}
.card span{font-size:12.5px;color:var(--ink-3)}
.badge{display:inline-block;margin-left:4px;padding:0 6px;border:1px solid var(--strong);border-radius:4px;color:var(--ink-2)}
.tag{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;font-weight:550}
.tag::before{content:'';flex:none;width:8px;height:8px;border-radius:50%;background:var(--slate)}
.tag.is-pass::before{background:var(--pass)}.tag.is-warn::before{background:var(--warn);border-radius:1px;transform:rotate(45deg)}
.tag.is-fail::before{background:var(--fail);border-radius:1px}.tag.is-serious::before{background:var(--serious);border-radius:1px}
.is-pass{color:var(--pass-ink)}.is-warn{color:var(--warn-ink)}.is-fail{color:var(--fail-ink)}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 14px 9px 0;text-align:left;vertical-align:top;border-bottom:1px solid var(--line);overflow-wrap:break-word}
th{font-size:12.5px;font-weight:550;color:var(--ink-3);border-color:var(--strong);white-space:nowrap}
td.wide{min-width:200px}
td.number,th.number{padding-right:30px;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.number:last-child,th.number:last-child{padding-right:0}
td small{display:block}
ul,ol{margin:8px 0;padding-left:20px}
li{margin:3px 0;overflow-wrap:anywhere}
.plain{padding:0;list-style:none}
.plain li{margin:0;padding:8px 0;border-bottom:1px solid var(--line)}
summary{cursor:pointer}
.entry{border-bottom:1px solid var(--line)}
.entry summary{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 14px;padding:12px 0;font-weight:550}
.entry summary::-webkit-details-marker{display:none}
.entry summary::before{content:'';flex:none;align-self:center;width:6px;height:6px;border:solid var(--ink-3);border-width:0 1.5px 1.5px 0;transform:rotate(-45deg)}
.entry[open] summary::before{transform:rotate(45deg)}
.entry-body{padding:0 0 18px 20px}
td table{margin:6px 0 10px;font-size:12.5px}
img{max-width:100%;height:auto;border:1px solid var(--strong);border-radius:6px;vertical-align:top}
.graph{margin:6px 0 14px}
.graph svg{display:block}
.graph rect{fill:var(--surface);stroke:var(--strong)}
.graph .is-open rect{stroke-dasharray:4 3}
.graph text{fill:var(--ink);font-size:12.5px}
.graph text+text{fill:var(--ink-3);font-size:11.5px}
.graph path{fill:none;stroke:var(--slate);stroke-width:1.2}
.graph marker path{fill:var(--slate);stroke:none}
pre{overflow-x:auto;padding:14px 16px;border:1px solid var(--line);border-radius:8px;background:var(--surface);font:12.5px/1.55 ui-monospace,'Cascadia Mono','Segoe UI Mono',Consolas,monospace}
footer{grid-column:2;margin-top:56px;padding-top:18px;border-top:1px solid var(--line);color:var(--ink-3);font-size:13px}
footer b{color:var(--ink-2)}
@media (max-width:900px){.layout{grid-template-columns:minmax(0,1fr);padding:22px 18px 48px}nav{display:none}footer{grid-column:1}.masthead span{display:none}h1{font-size:25px}.metrics-grid{grid-template-columns:repeat(auto-fit,minmax(130px,1fr));max-width:none}}
@media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
@page{margin:14mm 13mm}
@media print{body{font-size:11px}.scroll{overflow:visible}td.wide{min-width:0}td:first-child>code:only-child{white-space:normal}summary{list-style:none}summary::-webkit-details-marker{display:none}p:has(+ol),p:has(+ul){break-after:avoid}.layout{display:block;max-width:none;padding:0}nav{display:none}section{margin-top:26px;padding-top:16px}h1{font-size:23px}h2{font-size:15px;break-after:avoid}h3{break-after:avoid}
table{font-size:10.5px}tr,.card,.entry summary,img{break-inside:avoid}thead{display:table-header-group}details::details-content{content-visibility:visible;block-size:auto}.graph svg{max-width:100%;height:auto}
.pillars i,.legend i,.tag::before,.metrics-grid{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""
)

_TONES = {
    "pass": ("passed", "completed", "verified", "recovered", "selected"),
    "fail": ("failed", "error", "confirmed_defect", "critical"),
    "serious": ("high",),
    "warn": ("blocked", "suspected_defect", "did_not_help", "unexpected_transition", "deferred", "medium"),
}
_TONE_OF = {state: tone for tone, states in _TONES.items() for state in states}
_LABELS = {"error": "Error", "not_run": "Not run", "ai_generated": "AI-generated"}


# ``(value, name)`` or ``(value, name, badge)``
Figure = tuple[Any, ...]


@dataclass(frozen=True)
class Section:
    title: str
    body_html: str
    # Name in the list of contents, when the heading is too long for it.
    short: str = ""

    @property
    def name(self) -> str:
        return self.short or self.title

    @property
    def anchor(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-")


def text(value: Any) -> str:
    return escape(str(value))


def label(value: Any) -> str:
    """``broken_link`` → ``Broken link``"""
    words = str(value or "")
    if words in _LABELS:
        return _LABELS[words]
    words = words.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def tone_of(state: Any) -> str:
    return _TONE_OF.get(str(state or "").lower(), "slate")


def tag(state: Any, words: str = "") -> str:
    """A state with its mark. The word carries the meaning, the mark only helps to find it."""
    return f"<span class='tag is-{tone_of(state)}'>{text(words or label(state))}</span>"


def cards(figures: list[Figure]) -> str:
    """Figures side by side. More than six of them fill two rows."""
    def card(value: Any, name: str, badge: str = "") -> str:
        return f"<div class='card'><strong>{text(value)}</strong><span>{text(name)}" + (f" <span class='badge'>{text(badge)}</span>" if badge else "") + "</span></div>"

    columns = len(figures) if len(figures) <= 6 else (len(figures) + 1) // 2
    return f"<div class='metrics-grid' style='--columns:{columns}'>" + "".join(card(*figure) for figure in figures) + "</div>"


def table(headers: list[str], rows: list[list[str]], empty: str, wide: tuple[int, ...] = (), numbers: tuple[int, ...] = ()) -> str:
    """``wide`` columns keep room for sentences, ``numbers`` are aligned to the right."""
    if not rows:
        return f"<p class='muted'>{text(empty)}</p>"
    kinds = [" class='wide'" if i in wide else " class='number'" if i in numbers else "" for i in range(len(headers))]
    head = "".join(f"<th{kind if 'number' in kind else ''}>{text(name)}</th>" for name, kind in zip(headers, kinds))
    body = "".join("<tr>" + "".join(f"<td{kind}>{cell}</td>" for cell, kind in zip(row, kinds)) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def items(values: Iterable[Any], ordered: bool = False) -> str:
    kind = "ol" if ordered else "ul"
    return f"<{kind}>" + "".join(f"<li>{text(value)}</li>" for value in values) + f"</{kind}>"


def link(url: str, words: str = "") -> str:
    """Only web addresses and files of the report become links."""
    shown = text(words or url)
    return f"<a href='{text(url)}'>{shown}</a>" if re.match(r"https?://|evidence/", str(url)) else shown


_MAX_PICTURE_BYTES = 64 * 1024 * 1024


def in_one_file(page_html: str, folder: Path) -> str:
    """The report with its pictures inside it. Links to other files of the run would lead nowhere and are left out."""
    evidence = (folder / "evidence").resolve()
    room = _MAX_PICTURE_BYTES

    def embed(match: re.Match[str]) -> str:
        nonlocal room
        picture = (folder / unescape(match["path"])).resolve()
        kind = mimetypes.guess_type(picture.name)[0] or ""
        if not (picture.is_relative_to(evidence) and kind.startswith("image/") and picture.is_file()) or picture.stat().st_size > room:
            return ""  # Without an address the reader sees the description of the picture.
        room -= picture.stat().st_size
        return f" src='data:{kind};base64,{b64encode(picture.read_bytes()).decode('ascii')}'"

    without_links = re.sub(r" href=(['\"])evidence/[^'\"]*\1", "", page_html)
    return re.sub(r" src=(['\"])(?P<path>evidence/[^'\"]*)\1", embed, without_links)


def entry(summary_html: str, body_html: str, opened: bool = False) -> str:
    return f"<details class='entry'{' open' if opened else ''}><summary>{summary_html}</summary><div class='entry-body'>{body_html}</div></details>"


def pillars(results: list[tuple[str, str]]) -> str:
    """One pillar per scenario or test, ``(name, state)``: the signature of a run, with its legend."""
    if not results:
        return ""
    counts: dict[str, int] = {}
    for _, state in results:
        counts[state] = counts.get(state, 0) + 1
    order = ["passed", "inconclusive", "blocked", "failed", "error", "not_run"]
    states = [s for s in order if s in counts] + sorted(s for s in counts if s not in order)
    # What was not carried out stays an outline.
    fill = lambda state: "" if state in ("not_run", "skipped", "pending") else f" class='is-{tone_of(state)}'"  # noqa: E731
    marks = "".join(f"<i{fill(state)} title='{text(name)}: {text(label(state).lower())}'></i>" for name, state in results)
    legend = "".join(f"<li><i{fill(state)}></i>{text(label(state))} <b>{counts[state]}</b></li>" for state in states)
    return f"<div class='pillars' aria-hidden='true'>{marks}</div><ul class='legend'>{legend}</ul>"


def page(title: str, heading: str, intro_html: str, sections: list[Section], footnote: str) -> str:
    """The finished document."""
    contents = "".join(f"<a href='#{section.anchor}'>{text(section.name)}</a>" for section in sections)
    # Headings may hold a plain "&", which HTML allows; everything else in them is escaped.
    body = "".join(f"\n<section id='{section.anchor}'><h2>{escape(section.title, quote=False).replace('&amp; ', '& ')}</h2>{section.body_html}</section>" for section in sections)
    return f"""<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<meta name='generator' content='{brand.PRODUCT_NAME}'><title>{text(title)}</title>
<link rel='icon' href='{_data_uri(brand.tile_svg(small=True))}'>
<style>{_STYLE}</style></head><body><div class='layout'>
<header class='masthead'>{brand.logo_inline(24)}<span>Test report</span></header>
<nav aria-label='Contents'>{contents}</nav>
<main><h1>{text(heading)}</h1>
{intro_html}
{body}
</main>
<footer><b>{brand.FULL_NAME}</b><br>{text(footnote)}</footer>
</div></body></html>"""


def _data_uri(svg: str) -> str:
    from urllib.parse import quote

    return "data:image/svg+xml," + quote(svg)
