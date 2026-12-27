"""Draw how the pages of a website are connected, as an image inside the HTML report."""
from __future__ import annotations

from html import escape
from urllib.parse import urlsplit

_WIDTH, _HEIGHT, _GAP_X, _GAP_Y, _PAD, _BEND = 196, 46, 72, 12, 2, 34
_MAX_PAGES = 60


def _path(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")


def _short(words: str, length: int) -> str:
    return words if len(words) <= length else words[: length - 1].rstrip() + "…"


def _columns(edges: list[tuple[str, str]]) -> list[list[str]]:
    """Pages by the number of clicks from the first page."""
    following: dict[str, list[str]] = {}
    for source, target in edges:
        following.setdefault(source, []).append(target)
        following.setdefault(target, [])
    targets = {target for _, target in edges}
    starts = [url for url in following if url not in targets] or [next(iter(following))]
    depth = {url: 0 for url in starts}
    queue = list(starts)
    for url in queue:
        for target in following[url]:
            if target not in depth:
                depth[target] = depth[url] + 1
                queue.append(target)
    for url in following:  # part of a circle that no start reaches
        depth.setdefault(url, max(depth.values()) + 1)
    kept = sorted(following, key=lambda url: depth[url])[:_MAX_PAGES]
    columns: dict[int, list[str]] = {}
    for url in kept:
        columns.setdefault(depth[url], []).append(url)
    return [columns[level] for level in sorted(columns)]


def flow_graph_svg(flow_graph: list[list[str]], titles: dict[str, str]) -> tuple[str, int]:
    """Return the drawing and the number of pages that did not fit into it. ``titles`` holds the visited pages."""
    edges = list(dict.fromkeys((str(e[0]), str(e[1])) for e in flow_graph if len(e) >= 2 and e[0] and e[1] and e[0] != e[1]))
    if not edges:
        return "", 0
    columns = _columns(edges)
    height = max(len(c) for c in columns) * (_HEIGHT + _GAP_Y) - _GAP_Y + 2 * _PAD
    place: dict[str, tuple[int, float, float]] = {}
    for level, column in enumerate(columns):
        top = (height - (len(column) * (_HEIGHT + _GAP_Y) - _GAP_Y)) / 2
        for row, url in enumerate(column):
            place[url] = (level, _PAD + level * (_WIDTH + _GAP_X), top + row * (_HEIGHT + _GAP_Y))
    drawn = [(a, b) for a, b in edges if a in place and b in place]
    last = len(columns) - 1
    width = len(columns) * (_WIDTH + _GAP_X) - _GAP_X + 2 * _PAD + (_BEND if any(place[a][0] == place[b][0] == last for a, b in drawn) else 0)

    lines = []
    for a, b in drawn:
        (level_a, xa, ya), (level_b, xb, yb) = place[a], place[b]
        ahead, same = level_b > level_a, level_b == level_a
        x1, x2 = xa + (_WIDTH if ahead or same else 0), xb + (0 if ahead else _WIDTH)
        y1, y2 = ya + _HEIGHT / 2, yb + _HEIGHT / 2
        bend = (x2 - x1) / 2 if ahead else _BEND
        c1, c2 = x1 + (bend if ahead or same else -bend), x2 + (-bend if ahead else bend)
        lines.append(f"<path d='M{x1:g} {y1:g}C{c1:g} {y1:g} {c2:g} {y2:g} {x2:g} {y2:g}' marker-end='url(#arrow)'/>")
    nodes = []
    for url, (_, x, y) in place.items():
        visited, title = url in titles, titles.get(url)
        name, note = title or _path(url), _path(url) if title else "Page without a title" if visited else "Linked, not visited"
        nodes.append(
            f"<g{'' if visited else chr(32) + 'class=is-open'}><title>{escape(url)}</title><rect x='{x:g}' y='{y:g}' width='{_WIDTH}' height='{_HEIGHT}' rx='7'/>"
            f"<text x='{x + 12:g}' y='{y + 20:g}'>{escape(_short(name, 26))}</text><text x='{x + 12:g}' y='{y + 36:g}'>{escape(_short(note, 28))}</text></g>"
        )
    arrow = "<defs><marker id='arrow' viewBox='0 0 8 8' refX='7.5' refY='4' markerWidth='8' markerHeight='8' markerUnits='userSpaceOnUse' orient='auto'><path d='M0 .5 7.5 4 0 7.5z'/></marker></defs>"
    svg = f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height:g}' viewBox='0 0 {width} {height:g}' role='img' aria-label='{len(place)} pages and {len(drawn)} links between them'>{arrow}{''.join(lines)}{''.join(nodes)}</svg>"
    return svg, len({url for edge in edges for url in edge}) - len(place)
