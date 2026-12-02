#!/usr/bin/env python3
"""Rebuild the progress tracker in README.md and the charts in assets/.

Each problem folder (for example problems/1693-daily-leads-and-partners/) holds a
writeup.qmd whose YAML front matter is the single source of truth:

    ---
    title: "Daily Leads and Partners"
    number: 1693
    difficulty: Easy
    url: https://leetcode.com/problems/daily-leads-and-partners/
    date: 2026-12-02            # the day it was solved
    categories: [aggregation]   # techniques the solution uses
    ---

A problem whose solution file is still empty (freshly scaffolded by
new_problem.py) is treated as in progress and not counted.

Usage:
    python3 scripts/update_readme.py          # rewrite README.md and assets/progress-*.svg
    python3 scripts/update_readme.py --check  # exit 1 if any of them is out of date

Standard library only; runs on Python 3.9+.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
ASSETS = ROOT / "assets"

# (display name, folder, solution file name). With a single track the charts and README
# drop the per-language breakdown.
TRACKS = [
    ("SQL", "problems", "solution.sql"),
]
SINGLE = len(TRACKS) == 1
DIFFICULTIES = ["Easy", "Medium", "Hard"]
DIFFICULTY_LABEL = {"Easy": "🟢 Easy", "Medium": "🟡 Medium", "Hard": "🔴 Hard"}
REQUIRED_KEYS = ["title", "number", "difficulty", "url", "date"]

FOLDER_RE = re.compile(r"^(\d{4})-([a-z0-9]+(?:-[a-z0-9]+)*)$")
URL_RE = re.compile(r"^https://leetcode\.com/problems/([a-z0-9-]+)/$")
BEGIN = "<!-- tracker:start -->"
END = "<!-- tracker:end -->"


# --------------------------------------------------------------------------- data


@dataclass
class Problem:
    track: str
    folder: Path
    solution: str
    number: int
    title: str
    difficulty: str
    url: str
    solved: dt.date
    categories: list[str]


QUOTED_RE = re.compile(r"""^(?:"((?:[^"\\]|\\.)*)"|'([^']*)')""")


def unquote(value: str) -> str:
    """Strip quotes (and anything after them, such as a # comment) or a trailing # comment."""
    value = value.strip()
    match = QUOTED_RE.match(value)
    if match:
        return match.group(2) if match.group(1) is None else match.group(1).replace('\\"', '"')
    return value.split(" #")[0].strip()


def read_front_matter(path: Path) -> dict:
    """Parse the simple `key: value` / `key: [a, b]` front matter used by the write-ups."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("does not start with a --- front matter block")
    meta: dict = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return meta
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"cannot parse front matter line {line!r}")
        value = value.strip()
        if value.startswith("["):
            inner = value[1 : value.index("]")] if "]" in value else value[1:]
            meta[key.strip()] = [unquote(v) for v in inner.split(",") if v.strip()]
        else:
            meta[key.strip()] = unquote(value)
    raise ValueError("front matter block is never closed with ---")


def load_problems() -> tuple[list[Problem], list[str], list[str]]:
    """Return (solved problems, errors, folders still in progress)."""
    problems: list[Problem] = []
    errors: list[str] = []
    in_progress: list[str] = []
    for track, folder_name, solution_name in TRACKS:
        base = ROOT / folder_name
        if not base.is_dir():
            continue
        seen: dict[int, str] = {}
        for folder in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
            rel = folder.relative_to(ROOT).as_posix()
            if not any(not f.name.startswith(".") for f in folder.iterdir()):
                continue  # empty placeholder for a problem that hasn't been started
            match = FOLDER_RE.match(folder.name)
            if not match:
                errors.append(f"{rel}: folder name should be <4-digit number>-<leetcode-slug>, e.g. 0175-combine-two-tables")
                continue
            writeup = folder / "writeup.qmd"
            if not writeup.is_file():
                errors.append(f"{rel}: missing writeup.qmd")
                continue
            solution = folder / solution_name
            if not solution.is_file():
                errors.append(f"{rel}: missing {solution_name}")
            elif not solution.read_text(encoding="utf-8").strip():
                in_progress.append(rel)  # scaffolded by new_problem.py but not solved yet
                continue
            try:
                meta = read_front_matter(writeup)
            except ValueError as exc:
                errors.append(f"{rel}/writeup.qmd: {exc}")
                continue

            missing = [key for key in REQUIRED_KEYS if not meta.get(key)]
            if missing:
                errors.append(f"{rel}/writeup.qmd: front matter is missing {', '.join(missing)}")
                continue
            problem_errors = []
            number = int(meta["number"]) if str(meta["number"]).isdigit() else -1
            if number != int(match.group(1)):
                problem_errors.append(f"number {meta['number']!r} does not match the folder name")
            url_match = URL_RE.match(meta["url"])
            if not url_match:
                problem_errors.append("url should look like https://leetcode.com/problems/<slug>/")
            elif url_match.group(1) != match.group(2):
                problem_errors.append(f"folder slug does not match the url slug {url_match.group(1)!r}")
            if meta["difficulty"] not in DIFFICULTIES:
                problem_errors.append(f"difficulty should be one of {', '.join(DIFFICULTIES)}")
            try:
                solved = dt.date.fromisoformat(meta["date"])
            except ValueError:
                problem_errors.append(f"date {meta['date']!r} should be YYYY-MM-DD")
            if number in seen:
                problem_errors.append(f"problem {number} is also in {seen[number]}")
            if problem_errors:
                errors.extend(f"{rel}/writeup.qmd: {e}" for e in problem_errors)
                continue
            seen[number] = rel

            categories = meta.get("categories") or []
            problems.append(
                Problem(
                    track=track,
                    folder=folder,
                    solution=solution_name,
                    number=number,
                    title=meta["title"],
                    difficulty=meta["difficulty"],
                    url=meta["url"],
                    solved=solved,
                    categories=[categories] if isinstance(categories, str) else categories,
                )
            )
    return problems, errors, in_progress


# --------------------------------------------------------------------------- README


def summary_counts(problems: list[Problem]) -> tuple[Counter, Counter]:
    return Counter(p.track for p in problems), Counter(p.difficulty for p in problems)


def render_tracker(problems: list[Problem]) -> str:
    by_track, by_difficulty = summary_counts(problems)
    tracks = " · ".join(f"{name} {by_track[name]}" for name, _, _ in TRACKS)
    difficulties = " · ".join(f"{DIFFICULTY_LABEL[d]} {by_difficulty[d]}" for d in DIFFICULTIES)
    split = "" if SINGLE else f"{', '.join(f'{name} {by_track[name]}' for name, _, _ in TRACKS)}; "
    alt = (
        f"Progress chart: {len(problems)} problems solved "
        f"({split}{', '.join(f'{d} {by_difficulty[d]}' for d in DIFFICULTIES)}), "
        f"the cumulative count over time{'' if SINGLE else ' by language'}, "
        "and a calendar of problems solved per day."
    )
    summary = f"**{len(problems)} problems solved** · " + ("" if SINGLE else f"{tracks} · ") + difficulties
    picture = [
        "<picture>",
        '  <source media="(prefers-color-scheme: dark)" srcset="assets/progress-dark.svg">',
        f'  <img src="assets/progress-light.svg" width="840" alt="{escape(alt, {chr(34): "&quot;"})}">',
        "</picture>",
    ]
    lines = [
        BEGIN,
        "<!-- Generated by scripts/update_readme.py from each writeup.qmd's front matter. Edit those, not this block. -->",
        "",
    ]
    # One track: the chart leads, so it's the first thing on the page. Several: the summary does.
    lines += picture if SINGLE else [summary, "", *picture]
    for name, _, _ in TRACKS:
        rows = sorted((p for p in problems if p.track == name), key=lambda p: p.number)
        if not rows:
            continue
        lines += ["", f"## Problems ({len(rows)})" if SINGLE else f"### {name} ({len(rows)})", ""]
        if SINGLE:
            lines += [summary, ""]
        lines += [
            "| # | Problem | Difficulty | Techniques | Solved | Files |",
            "|--:|---------|------------|------------|--------|-------|",
        ]
        for p in rows:
            rel = p.folder.relative_to(ROOT).as_posix()
            techniques = " ".join(f"`{c}`" for c in p.categories) or "—"
            title = p.title.replace("|", "\\|")
            lines.append(
                f"| {p.number} | [{title}]({p.url}) | {DIFFICULTY_LABEL[p.difficulty]} | {techniques} "
                f"| {p.solved.isoformat()} | [solution]({rel}/{p.solution}) · [write-up]({rel}/writeup.qmd) |"
            )
        counts = Counter(c for p in rows for c in p.categories)
        if counts:
            ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            lines += ["", "Techniques practiced: " + ", ".join(f"`{c}` ×{n}" for c, n in ranked)]
    lines += ["", END]
    return "\n".join(lines)


def splice_readme(readme: str, block: str) -> str:
    start, end = readme.find(BEGIN), readme.find(END)
    if start == -1 or end == -1 or end < start:
        raise SystemExit(f"README.md needs a {BEGIN} ... {END} block for the tracker to live in.")
    return readme[:start] + block + readme[end + len(END):]


# --------------------------------------------------------------------------- SVG chart

# Colours from the data-viz reference palette. Light and dark are separately chosen
# steps of the same ramps, not an automatic inversion.
THEMES = {
    "light": {
        "surface": "#ffffff",
        "border": "rgba(11,11,11,0.10)",
        "ink": "#191919",
        "ink2": "#666666",
        "grid": "#e7e7e7",
        "axis": "#c2c2c2",
        "series": {"SQL": "#257de0", "Python": "#f47230"},
        "meter": "#257de0",
        "track": "#efefef",
        "heat": ["#efefef", "#b6d5f8", "#6aabf1", "#2370cd", "#0f4a96"],
    },
    "dark": {
        "surface": "#191919",
        "border": "rgba(255,255,255,0.10)",
        "ink": "#efefef",
        "ink2": "#9c9c9c",
        "grid": "#303030",
        "axis": "#474747",
        "series": {"SQL": "#338ced", "Python": "#e76624"},
        "meter": "#338ced",
        "track": "#2a2a2a",
        "heat": ["#2a2a2a", "#0e3d7e", "#1b64be", "#338ced", "#84b9f3"],
    },
}

WIDTH = 840
PAD = 24
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"


def text_width(s: str, size: float) -> float:
    """Rough width of a short UI label; good enough for laying out legends."""
    return len(s) * size * 0.58


class Svg:
    def __init__(self, theme: dict):
        self.t = theme
        self.parts: list[str] = []

    def add(self, s: str) -> None:
        self.parts.append(s)

    def text(self, x, y, s, size=12, fill=None, weight=400, anchor="start", num=False) -> None:
        cls = ' class="num"' if num else ""
        weight_attr = f' font-weight="{weight}"' if weight != 400 else ""
        anchor_attr = f' text-anchor="{anchor}"' if anchor != "start" else ""
        self.add(
            f'<text x="{x:g}" y="{y:g}" font-size="{size}" fill="{fill or self.t["ink2"]}"'
            f"{weight_attr}{anchor_attr}{cls}>{escape(str(s))}</text>"
        )

    def line(self, x1, y1, x2, y2, stroke, width=1) -> None:
        self.add(f'<line x1="{x1:g}" y1="{y1:g}" x2="{x2:g}" y2="{y2:g}" stroke="{stroke}" stroke-width="{width}"/>')

    def rect(self, x, y, w, h, fill, rx=0) -> None:
        self.add(f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{rx:g}" fill="{fill}"/>')


def nice_step(max_value: int, max_ticks: int = 5) -> int:
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000):
        if -(-max_value // step) <= max_ticks:
            return step
    return 1000


def month_starts(start: dt.date, end: dt.date) -> list[dt.date]:
    months, d = [], dt.date(start.year, start.month, 1)
    while d <= end:
        if d >= start:
            months.append(d)
        d = dt.date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return months


def longest_streak(days: list[dt.date]) -> int:
    best = run = 0
    previous = None
    for d in sorted(set(days)):
        run = run + 1 if previous and (d - previous).days == 1 else 1
        best, previous = max(best, run), d
    return best


def draw_summary(svg: Svg, problems: list[Problem], top: int) -> int:
    t = svg.t
    by_track, by_difficulty = summary_counts(problems)
    label_y, value_y = top + 20, top + 68

    svg.text(PAD, label_y, "Problems solved", 13)
    svg.text(PAD, value_y, len(problems), 48, t["ink"], 600)

    if SINGLE:  # no language split to show, so show consistency instead
        days = [p.solved for p in problems]
        streak = longest_streak(days)
        svg.text(196, label_y, "Active days", 13)
        svg.text(196, value_y, len(set(days)), 28, t["ink"], 600)
        svg.text(332, label_y, "Longest streak", 13)
        svg.text(332, value_y, streak, 28, t["ink"], 600)
        unit_x = 332 + text_width(str(streak), 28) + 6
        svg.text(unit_x, value_y, "day" if streak == 1 else "days", 13)
    else:
        x = 196
        for name, _, _ in TRACKS:
            svg.text(x, label_y, name, 13)
            svg.text(x, value_y, by_track[name], 28, t["ink"], 600)
            x += 104

    # Meter list: each difficulty as a share of everything solved.
    x0, track_x, track_w = 508, 572, 200
    svg.text(x0, label_y, "By difficulty", 13)
    total = max(len(problems), 1)
    for i, difficulty in enumerate(DIFFICULTIES):
        cy = top + 40 + i * 20
        svg.text(x0, cy + 4, difficulty, 12)
        svg.rect(track_x, cy - 4, track_w, 8, t["track"], 4)
        filled = track_w * by_difficulty[difficulty] / total
        if filled > 0:
            svg.rect(track_x, cy - 4, max(filled, 8), 8, t["meter"], 4)
        svg.text(track_x + track_w + 10, cy + 4, by_difficulty[difficulty], 12, t["ink"], num=True)
    return top + 92


def draw_cumulative(svg: Svg, problems: list[Problem], top: int) -> int:
    t = svg.t
    svg.text(PAD, top + 20, "Problems solved over time", 14, t["ink"], 600)
    svg.text(PAD, top + 38, "Cumulative count" if SINGLE else "Cumulative count by language", 12)

    # Legend, right-aligned on the title row. A single series needs none: the title names it.
    items = [] if SINGLE else [name for name, _, _ in TRACKS]
    widths = [16 + 6 + text_width(name, 12) for name in items]
    x = WIDTH - PAD - sum(widths) - 16 * (len(items) - 1)
    for name, w in zip(items, widths):
        svg.add(
            f'<line x1="{x:g}" y1="{top + 16}" x2="{x + 16:g}" y2="{top + 16}" '
            f'stroke="{t["series"][name]}" stroke-width="2" stroke-linecap="round"/>'
        )
        svg.text(x + 22, top + 20, name, 12)
        x += w + 16

    left, right = 56, WIDTH - PAD - 72
    plot_top, plot_bottom = top + 64, top + 204
    first = min(p.solved for p in problems)
    start = dt.date(first.year, first.month, 1)
    end = max(p.solved for p in problems)
    span = max((end - start).days, 1)

    totals = Counter(p.track for p in problems)
    step = nice_step(max(totals.values()))
    y_max = step * max(1, -(-max(totals.values()) // step))

    def xs(d: dt.date) -> float:
        return round(left + (right - left) * (d - start).days / span, 1)

    def ys(v: int) -> float:
        return round(plot_bottom - (plot_bottom - plot_top) * v / y_max, 1)

    for v in range(0, y_max + 1, step):
        if v:
            svg.line(left, ys(v), right, ys(v), t["grid"])
        svg.text(left - 8, ys(v) + 4, v, 11, anchor="end", num=True)
    svg.line(left, plot_bottom, right, plot_bottom, t["axis"])

    months = month_starts(start, end)
    stride = 1 if len(months) <= 12 else 2 if len(months) <= 24 else 3
    for i, m in enumerate(months[::stride]):
        label = m.strftime("%b %Y") if i == 0 or m.month == 1 else m.strftime("%b")
        svg.line(xs(m), plot_bottom, xs(m), plot_bottom + 4, t["axis"])
        svg.text(xs(m), plot_bottom + 18, label, 11, anchor="start" if i == 0 else "middle")

    ends = []
    for name, _, _ in TRACKS:
        per_day = Counter(p.solved for p in problems if p.track == name)
        if not per_day:
            continue
        count, d_path = 0, [f"M{xs(start)} {ys(0)}"]
        for day in sorted(per_day):
            d_path.append(f"H{xs(day)}")
            count += per_day[day]
            d_path.append(f"V{ys(count)}")
        d_path.append(f"H{xs(end)}")
        if SINGLE:  # a single series gets a faint area wash under its line
            svg.add(
                f'<path d="{" ".join(d_path)} V{ys(0)} Z" fill="{t["series"][name]}" '
                'fill-opacity="0.1" stroke="none"/>'
            )
        svg.add(
            f'<path d="{" ".join(d_path)}" fill="none" stroke="{t["series"][name]}" '
            'stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
        )
        ends.append((name, count))

    # End dots with a surface ring, and direct labels unless two lines finish too close together.
    labels_fit = all(abs(ys(a[1]) - ys(b[1])) >= 16 for a in ends for b in ends if a is not b)
    for name, count in ends:
        svg.add(
            f'<circle cx="{xs(end)}" cy="{ys(count)}" r="4" fill="{t["series"][name]}" '
            f'stroke="{t["surface"]}" stroke-width="2"/>'
        )
        if labels_fit:
            label = f"{count} solved" if SINGLE else f"{name} {count}"
            svg.text(xs(end) + 10, ys(count) + 4, label, 12, t["ink"])
    return plot_bottom + 34


def draw_calendar(svg: Svg, problems: list[Problem], top: int) -> int:
    t = svg.t
    svg.text(PAD, top + 20, "Activity", 14, t["ink"], 600)
    svg.text(PAD, top + 38, "Problems solved per day over the past year", 12)

    per_day = Counter(p.solved for p in problems)
    end = max(per_day)

    def row(d: dt.date) -> int:  # Sunday-first rows, like GitHub
        return (d.weekday() + 1) % 7

    first_sunday = end - dt.timedelta(days=row(end) + 52 * 7)
    cell, gap = 11, 3
    pitch = cell + gap
    grid_left, grid_top = 56, top + 70

    last_label_col = -10
    for col in range(53):
        week = [first_sunday + dt.timedelta(days=col * 7 + i) for i in range(7)]
        first_of_month = next((d for d in week if d.day == 1 and d <= end), None)
        if first_of_month and col - last_label_col >= 3 and col <= 50:
            svg.text(grid_left + col * pitch, grid_top - 8, first_of_month.strftime("%b"), 11)
            last_label_col = col
    for label, r in (("Mon", 1), ("Wed", 3), ("Fri", 5)):
        svg.text(PAD, grid_top + r * pitch + 9, label, 10)

    def level(n: int) -> int:
        return min(n, 4)

    d = first_sunday
    while d <= end:
        col = (d - first_sunday).days // 7
        svg.rect(grid_left + col * pitch, grid_top + row(d) * pitch, cell, cell, t["heat"][level(per_day.get(d, 0))], 2)
        d += dt.timedelta(days=1)

    footer_y = grid_top + 7 * pitch + 18
    window = [day for day in per_day if day >= first_sunday]
    most = max(per_day[x] for x in window)
    if SINGLE:  # active days and the streak are already tiles in the summary row
        footer = f"Most in one day: {most}"
    else:
        streak = longest_streak(window)
        footer = f"{len(window)} active days · longest streak {streak} day{'s' if streak != 1 else ''} · most in one day {most}"
    svg.text(PAD, footer_y, footer, 12)
    legend_right = WIDTH - PAD
    more_w = text_width("More", 11)
    x = legend_right - more_w - 6 - 5 * pitch + gap
    svg.text(x - 6, footer_y, "Less", 11, anchor="end")
    for i, colour in enumerate(t["heat"]):
        svg.rect(x + i * pitch, footer_y - 10, cell, cell, colour, 2)
    svg.text(x + 5 * pitch + 3, footer_y, "More", 11)
    return footer_y + PAD - 4


def render_svg(problems: list[Problem], theme_name: str) -> str:
    t = THEMES[theme_name]
    body = Svg(t)
    y = draw_summary(body, problems, PAD - 4)
    body.line(PAD, y + 8, WIDTH - PAD, y + 8, t["grid"])
    y = draw_cumulative(body, problems, y + 16)
    body.line(PAD, y + 8, WIDTH - PAD, y + 8, t["grid"])
    height = draw_calendar(body, problems, y + 16)

    by_track, _ = summary_counts(problems)
    desc = (
        f"{len(problems)} LeetCode problems solved: "
        + ", ".join(f"{by_track[name]} {name}" for name, _, _ in TRACKS)
        + f". Latest solved on {max(p.solved for p in problems).isoformat()}."
    )
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
            f'viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title desc">',
            "<title id=\"title\">LeetCode progress</title>",
            f'<desc id="desc">{escape(desc)}</desc>',
            f"<style>text{{font-family:{FONT}}} .num{{font-variant-numeric:tabular-nums}}</style>",
            f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" rx="12" '
            f'fill="{t["surface"]}" stroke="{t["border"]}"/>',
            *body.parts,
            "</svg>",
            "",
        ]
    )


# --------------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="don't write anything; exit 1 if out of date")
    args = parser.parse_args()

    problems, errors, in_progress = load_problems()
    if errors:
        print("Fix these write-ups first:", *errors, sep="\n  ", file=sys.stderr)
        return 1
    if in_progress and not args.check:
        print("Not counted yet (empty solution file):", *in_progress, sep="\n  ")
    if not problems:
        print("No problems found.", file=sys.stderr)
        return 1

    outputs = {
        README: splice_readme(README.read_text(encoding="utf-8"), render_tracker(problems)),
        ASSETS / "progress-light.svg": render_svg(problems, "light"),
        ASSETS / "progress-dark.svg": render_svg(problems, "dark"),
    }
    stale = [path for path, content in outputs.items() if not path.exists() or path.read_text(encoding="utf-8") != content]

    if args.check:
        for path in stale:
            print(f"out of date: {path.relative_to(ROOT)}", file=sys.stderr)
        if stale:
            print("Run: python3 scripts/update_readme.py", file=sys.stderr)
        return 1 if stale else 0

    ASSETS.mkdir(exist_ok=True)
    for path in stale:
        path.write_text(outputs[path], encoding="utf-8")
        print(f"updated {path.relative_to(ROOT)}")
    by_track, by_difficulty = summary_counts(problems)
    print(
        f"{len(problems)} problems: "
        + ", ".join(f"{name} {by_track[name]}" for name, _, _ in TRACKS)
        + " | "
        + ", ".join(f"{d} {by_difficulty[d]}" for d in DIFFICULTIES)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
