"""Draws the README's charts from the saved results, as SVG files (TASKS.md 4.1).

    python -m workcell.charts          writes docs/results/chart_*.svg

Every number comes from the JSON files in docs/results. Nothing is typed in here.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

from workcell.benchmark import GROUPS

RESULTS = Path("docs/results")
SURFACE, INK, SOFT, GRID = "#ffffff", "#191919", "#666666", "#e6e6e6"
COLORS = ("#257de0", "#f47230", "#00b894")  # tell apart with color blindness too
FONT = "font-family=\"system-ui, -apple-system, 'Segoe UI', sans-serif\""
WIDTH = 760


def _load(name: str) -> dict:
    return json.loads((RESULTS / f"{name}.json").read_text())


def _text(x: float, y: float, text: str, size: int = 13, color: str = INK, anchor: str = "start",
          weight: int = 400) -> str:
    return (f'<text x="{x:g}" y="{y:g}" font-size="{size}" fill="{color}" text-anchor="{anchor}" '
            f'font-weight="{weight}" stroke="{SURFACE}" stroke-width="4" '
            f'paint-order="stroke">{escape(text)}</text>')


def _page(height: float, title: str, subtitle: str, body: list[str]) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height:g}" '
        f'width="{WIDTH}" height="{height:g}" role="img" aria-label="{escape(title)}" {FONT}>',
        f'<rect width="{WIDTH}" height="{height:g}" fill="{SURFACE}"/>',
        _text(24, 34, title, 17, weight=600), _text(24, 55, subtitle, 13, SOFT), *body, "</svg>",
        ""])


def _bar(x: float, y: float, length: float, thick: float, color: str) -> str:
    """Square at the baseline, round at the other end."""
    if length <= 0:
        return ""
    r = min(4.0, length)
    return (f'<path d="M{x:g} {y:g}h{length - r:.1f}a{r:g} {r:g} 0 0 1 {r:g} {r:g}'
            f'v{thick - 2 * r:g}'
            f'a{r:g} {r:g} 0 0 1 -{r:g} {r:g}h-{length - r:.1f}z" fill="{color}"/>')


def bars(title: str, subtitle: str, rows: list[tuple[str, list[tuple[float, str]]]],
         names: list[str]) -> str:
    """Horizontal bars from 0 to 100%. Each row has a (share, label) for every name."""
    left, right, thick = 210, 70, 14
    across = WIDTH - left - right
    body, y = [], 78.0
    if len(names) > 1:
        x = 24.0
        for name, color in zip(names, COLORS):
            body += [f'<rect x="{x:g}" y="{y - 10:g}" width="12" height="12" rx="3" '
                     f'fill="{color}"/>', _text(x + 18, y, name, 13)]
            x += 40 + 7.2 * len(name)
        y += 26
    top = y - 8
    marks = []
    for label, values in rows:
        height = len(values) * (thick + 2) - 2
        marks.append(_text(left - 12, y + height / 2 + 4.5, label, 13, anchor="end"))
        for (share, said), color in zip(values, COLORS):
            marks += [_bar(left, y, share * across, thick, color),
                      _text(left + share * across + 7, y + 11.5, said, 12, SOFT)]
            y += thick + 2
        y += 16
    bottom = y - 8
    for tick in range(0, 101, 25):
        x = left + tick / 100 * across
        body += [f'<path d="M{x:g} {top:g}V{bottom:g}" stroke="{GRID}"/>',
                 _text(x, bottom + 18, f"{tick}%", 12, SOFT, "middle")]
    return _page(bottom + 34, title, subtitle, body + marks)


def by_group() -> str:
    """Tasks done right, by kind of task."""
    files = [("Without AI (free)", "benchmark_offline"),
             ("Claude Haiku 5.5", "benchmark_claude-haiku-5-5"),
             ("Claude Sonnet 5.6", "benchmark_claude-sonnet-5-6")]
    scores = [_load(file)["scores"]["by_group"] for _, file in files]
    rows = []
    for number, group in enumerate(GROUPS, 1):
        found = [s[str(number)] for s in scores]
        rows.append((group, [(f["right"] / f["of"], f"{f['right']} of {f['of']}") for f in found]))
    return bars("Tasks done right, by kind of task",
                "The 100-task benchmark, with every task done once",
                rows, [name for name, _ in files])


def by_cost() -> str:
    """Tasks done right against what they cost."""
    points = []
    for name, file in (("Without AI", "benchmark_offline"),
                       ("Claude Haiku 5.5", "benchmark_claude-haiku-5-5"),
                       ("Claude Sonnet 5.6", "benchmark_claude-sonnet-5-6")):
        scores = _load(file)["scores"]
        points.append((name, scores["cost_dollars"], scores["right"], scores["tasks"]))
    left, top, across, down = 70, 86, WIDTH - 70 - 150, 220
    most = max(5.0, *(cost for _, cost, _, _ in points))
    body = []
    for tick in range(0, 101, 25):
        y = top + down * (1 - tick / 100)
        body += [f'<path d="M{left} {y:g}H{left + across}" stroke="{GRID}"/>',
                 _text(left - 10, y + 4, f"{tick}%", 12, SOFT, "end")]
    for dollars in range(int(most) + 1):
        body.append(_text(left + across * dollars / most, top + down + 20, f"${dollars}", 12, SOFT,
                          "middle"))
    body.append(_text(left + across / 2, top + down + 42, "Cost of the run", 12, SOFT, "middle"))
    for name, cost, right, of in points:
        x, y = left + across * cost / most, top + down * (1 - right / of)
        price = "free" if not cost else f"${cost:.2f}"
        body += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="{COLORS[0]}" stroke="{SURFACE}" '
                 'stroke-width="2"/>',
                 _text(x + 12, y + 1, name, 13, weight=600),
                 _text(x + 12, y + 17, f"{right} of {of}, {price}", 12, SOFT)]
    return _page(top + down + 60, "Success and cost",
                 "Tasks done right in the 100-task benchmark, and what the whole run cost", body)


def by_chaos() -> str:
    """Tasks done right, by how often things go wrong."""
    rows = []
    for level, file in ((0, "benchmark_offline_improved"), (10, "benchmark_offline_chaos_10"),
                        (25, "benchmark_offline_improved_chaos_25"),
                        (50, "benchmark_offline_chaos_50")):
        scores = _load(file)["scores"]
        rows.append((f"{level}% chance" if level else "Nothing goes wrong", [
            (scores["right"] / scores["tasks"], f"{scores['right']} of {scores['tasks']}")]))
    return bars("Tasks done right in chaos mode",
                "The 100 tasks without AI. At every pick, each kind of trouble has this chance",
                rows, ["Without AI"])


def by_belt() -> str:
    """Parts sorted right, by how fast they arrive."""
    rows = []
    for rate in _load("belt_stress")["rates"]:
        rows.append((f"every {rate['seconds_between_parts']:g} s, "
                     f"{rate['belt_speed'] * 100:g} cm/s",
                     [(rate["parts_right"] / rate["parts"],
                       f"{rate['parts_right']} of {rate['parts']}")]))
    return bars("Belt stress test", "Parts sorted right when they arrive faster, without AI", rows,
                ["Without AI"])


CHARTS = {"by_group": by_group, "by_cost": by_cost, "by_chaos": by_chaos, "by_belt": by_belt}


def main() -> int:
    for name, draw in CHARTS.items():
        path = RESULTS / f"chart_{name}.svg"
        path.write_text(draw())
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
