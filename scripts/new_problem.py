#!/usr/bin/env python3
"""Scaffold a new problem folder: problems/<NNNN>-<slug>/{solution.sql, writeup.qmd}.

    python3 scripts/new_problem.py https://leetcode.com/problems/find-followers-count/

The number, title, difficulty and the full problem statement (the table schemas,
the task and the worked examples with their input and output tables) are fetched
from leetcode.com. This repo holds SQL (Database) problems only, so other problems
are refused. The solution file and the write-up's Solution and Explanation sections
are left empty for you to fill in. Pass --no-examples to leave the worked examples out.

    python3 scripts/new_problem.py --refresh 1729 find-followers-count
    python3 scripts/new_problem.py --refresh --all

--refresh re-fetches the statement of problems that already have a folder and
rewrites only their write-up's `## Problem` section; the front matter, solution
and explanation are left exactly as they are.

Offline, or for a premium problem whose details LeetCode won't share, pass
--number, --title and --difficulty and paste the statement in yourself.
Standard library only; runs on Python 3.9+.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# track -> (folder, solution file, code-chunk language)
TRACKS = {
    "sql": ("problems", "solution.sql", "sql"),
}
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
NO_STATEMENT = "<!-- Paste the problem statement here. -->"

WRITEUP = """\
---
title: "{title}"
number: {number}
difficulty: {difficulty}
url: https://leetcode.com/problems/{slug}/
date: {date}
categories: []
---

## Problem

{statement}

## Solution

```{{{lang}}}
```

## Explanation

"""


# --------------------------------------------------------------------------- LeetCode


def slug_from(problem: str) -> str:
    match = re.search(r"leetcode\.com/problems/([a-z0-9-]+)", problem)
    slug = match.group(1) if match else problem.strip().strip("/")
    if not SLUG_RE.fullmatch(slug):
        sys.exit(f"Not a LeetCode problem URL or slug: {problem!r}")
    return slug


def lookup(slug: str) -> dict:
    """Problem details from LeetCode's public GraphQL endpoint (no login needed)."""
    payload = {
        "query": (
            "query q($slug: String!) { question(titleSlug: $slug) "
            "{ questionFrontendId title difficulty categoryTitle isPaidOnly content } }"
        ),
        "variables": {"slug": slug},
    }
    request = urllib.request.Request(
        "https://leetcode.com/graphql",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Referer": f"https://leetcode.com/problems/{slug}/",
            "User-Agent": "Mozilla/5.0",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        question = json.load(response)["data"]["question"]
    if question is None:
        raise LookupError(f"LeetCode has no problem with the slug {slug!r}")
    return question


# --------------------------------------------------------------------------- HTML -> Markdown


class _MarkdownWriter(HTMLParser):
    """Converts the small subset of HTML that LeetCode statements use into Markdown."""

    INLINE = {"strong": "**", "b": "**", "em": "*", "i": "*", "code": "`"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[tuple[str, int, str]] = []  # (tag, index in out, extra such as href)
        self.pre = 0
        self.lists: list[list] = []  # [kind, counter]

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "pre":
            self.pre += 1
            self.open.append((tag, len(self.out), ""))
        elif self.pre:
            if tag == "br":
                self.out.append("\n")
        elif tag in ("p", "div"):
            self.out.append("\n\n")
        elif tag == "br":
            self.out.append("\n")
        elif tag in self.INLINE or tag == "a":
            self.open.append((tag, len(self.out), attrs.get("href") or ""))
        elif tag in ("sup", "sub"):
            self.out.append("^" if tag == "sup" else "_")
        elif tag in ("ul", "ol"):
            self.out.append("\n\n")
            self.lists.append([tag, 0])
        elif tag == "li":
            kind = self.lists[-1] if self.lists else ["ul", 0]
            kind[1] += 1
            self.out.append("\n" + ("- " if kind[0] == "ul" else f"{kind[1]}. "))
        elif tag == "img":
            self.out.append(f"![{attrs.get('alt') or ''}]({attrs.get('src') or ''})")

    def _pop(self, tag):
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i][0] == tag:
                _, start, extra = self.open.pop(i)
                inner = "".join(self.out[start:])
                del self.out[start:]
                return inner, extra
        return None, None

    def handle_endtag(self, tag):
        if tag == "pre":
            inner, _ = self._pop("pre")
            self.pre = max(self.pre - 1, 0)
            if inner is not None:
                self.out.append("\n\n```\n" + inner.strip("\n") + "\n```\n\n")
        elif self.pre:
            return
        elif tag in ("p", "div"):
            self.out.append("\n\n")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.out.append("\n\n")
        elif tag in self.INLINE or tag == "a":
            inner, href = self._pop(tag)
            if inner is None:
                return
            # Markdown emphasis can't start or end with a space: move spaces outside the markers.
            lead = inner[: len(inner) - len(inner.lstrip())]
            trail = inner[len(inner.rstrip()) :]
            core = inner.strip()
            if not core:
                self.out.append(inner)
            elif tag == "a":
                self.out.append(f"{lead}[{core}]({href}){trail}")
            else:
                marker = "``" if tag == "code" and "`" in core else self.INLINE[tag]
                self.out.append(f"{lead}{marker}{core}{marker}{trail}")

    def handle_data(self, data):
        data = data.replace("\xa0", " ")
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))


EXAMPLE_RE = re.compile(r"^\*\*Example\s*\d*\s*:?\*\*")
SECTION_RE = re.compile(r"^\*\*(?!Example|Input|Output|Explanation)[^*]+\*\*")
RESULT_FORMAT_RE = re.compile(r"^The (?:query )?result format is (?:in|shown in) the following example\.?$", re.I)


def html_to_markdown(html: str, examples: bool = False) -> str:
    writer = _MarkdownWriter()
    writer.feed(html)
    writer.close()
    lines, in_fence, skipping = [], False, False
    for raw in "".join(writer.out).split("\n"):
        line = raw.rstrip()
        is_fence = line.startswith("```")
        if not in_fence and not is_fence:
            line = line.strip()
            if not examples:
                if EXAMPLE_RE.match(line):
                    skipping = True  # drop the worked examples...
                elif skipping and SECTION_RE.match(line):
                    skipping = False  # ...up to the next section, such as Constraints or Follow-up
                if RESULT_FORMAT_RE.match(line):
                    continue  # "The result format is in the following example." points at nothing now
        if is_fence:
            in_fence = not in_fence
        if not skipping:
            lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# --------------------------------------------------------------------------- refresh

PROBLEM_SECTION_RE = re.compile(r"^## Problem[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S)


def find_folder(problem: str) -> Path:
    """An existing problem folder from a URL, slug, number or folder name."""
    problem = problem.strip().rstrip("/")
    if problem.isdigit():
        matches = sorted((ROOT / "problems").glob(f"{int(problem):04d}-*"))
    else:
        name = Path(problem).name
        if re.fullmatch(r"\d{4}-[a-z0-9-]+", name):
            matches = [ROOT / "problems" / name]
        else:
            matches = sorted((ROOT / "problems").glob(f"[0-9][0-9][0-9][0-9]-{slug_from(problem)}"))
    matches = [m for m in matches if (m / "writeup.qmd").is_file()]
    if len(matches) != 1:
        raise LookupError(f"no problem folder with a writeup.qmd matches {problem!r}")
    return matches[0]


def refresh(problem: str, examples: bool) -> bool:
    """Rewrite one existing write-up's `## Problem` section from leetcode.com."""
    try:
        folder = find_folder(problem)
    except LookupError as exc:
        print(f"  skipped {problem}: {exc}", file=sys.stderr)
        return False
    rel = folder.relative_to(ROOT).as_posix()
    slug = folder.name.split("-", 1)[1]
    writeup = folder / "writeup.qmd"
    text = writeup.read_text(encoding="utf-8")
    section = PROBLEM_SECTION_RE.search(text)
    if not section:
        print(f"  skipped {rel}: writeup.qmd has no `## Problem` section", file=sys.stderr)
        return False
    try:
        info = lookup(slug)
    except Exception as exc:
        print(f"  skipped {rel}: couldn't look it up on leetcode.com ({exc})", file=sys.stderr)
        return False
    if not info.get("content"):
        reason = "it's a premium problem" if info.get("isPaidOnly") else "LeetCode didn't return it"
        print(f"  skipped {rel}: no statement because {reason}; paste it in by hand", file=sys.stderr)
        return False
    statement = html_to_markdown(info["content"], examples)
    new = text[: section.start(1)] + "\n" + statement + "\n\n" + text[section.end(1) :]
    if new == text:
        print(f"  unchanged {rel}")
    else:
        writeup.write_text(new, encoding="utf-8")
        print(f"  refreshed {rel}")
    return True


# --------------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n\n".join(__doc__.split("\n\n")[1:]),
    )
    parser.add_argument(
        "problem", nargs="*",
        help="LeetCode problem URL or slug, e.g. find-followers-count (with --refresh: also a number or folder)",
    )
    parser.add_argument("--number", type=int, help="problem number")
    parser.add_argument("--title", help="official problem title")
    parser.add_argument("--difficulty", type=str.capitalize, choices=["Easy", "Medium", "Hard"])
    parser.add_argument("--date", default=dt.date.today().isoformat(), help="date solved (default: today)")
    parser.add_argument(
        "--no-examples", dest="examples", action="store_false",
        help="leave the worked examples out of the statement (they're kept by default)",
    )
    parser.add_argument("--examples", action="store_true", help=argparse.SUPPRESS)  # the default; kept for old habits
    parser.add_argument(
        "--refresh", action="store_true",
        help="re-fetch the statement of existing problems and rewrite only their `## Problem` section",
    )
    parser.add_argument("--all", action="store_true", help="with --refresh: every folder in problems/")
    args = parser.parse_args()

    if args.refresh:
        targets = (
            [f.name for f in sorted((ROOT / "problems").iterdir()) if (f / "writeup.qmd").is_file()]
            if args.all else args.problem
        )
        if not targets:
            parser.error("--refresh needs problems to refresh, or --all")
        ok = 0
        for i, target in enumerate(targets):
            if i:
                time.sleep(0.5)  # be gentle with leetcode.com
            ok += refresh(target, args.examples)
        print(f"{ok} of {len(targets)} statements refreshed.")
        return 0 if ok == len(targets) else 1
    if args.all:
        parser.error("--all only goes with --refresh")
    if len(args.problem) != 1:
        parser.error("give exactly one problem URL or slug to scaffold")

    slug = slug_from(args.problem[0])
    info: dict = {}
    try:
        info = lookup(slug)
    except Exception as exc:  # offline, rate-limited, unknown slug...
        if None in (args.number, args.title, args.difficulty):
            sys.exit(
                f"Couldn't look up {slug!r} on leetcode.com ({exc}).\n"
                "Pass --number, --title and --difficulty to scaffold it anyway."
            )
        print(f"Couldn't reach leetcode.com ({exc}); using the details you passed.", file=sys.stderr)

    if info and info.get("categoryTitle") != "Database":
        sys.exit(
            f"{info['title']} is in LeetCode's {info.get('categoryTitle') or 'non-database'} category, "
            "and this repo only holds SQL (Database) problems."
        )
    number = args.number or int(info["questionFrontendId"])
    title = args.title or info["title"]
    difficulty = args.difficulty or info["difficulty"]
    track = "sql"
    statement = html_to_markdown(info["content"], args.examples) if info.get("content") else NO_STATEMENT

    folder_name, solution_name, lang = TRACKS[track]
    folder = ROOT / folder_name / f"{number:04d}-{slug}"
    rel = folder.relative_to(ROOT).as_posix()
    if folder.exists() and any(not f.name.startswith(".") for f in folder.iterdir()):
        sys.exit(f"{rel} already exists and isn't empty; not touching it.")
    folder.mkdir(parents=True, exist_ok=True)

    (folder / solution_name).write_text("", encoding="utf-8")
    (folder / "writeup.qmd").write_text(
        WRITEUP.format(
            title=title.replace('"', '\\"'),
            number=number,
            difficulty=difficulty,
            slug=slug,
            date=args.date,
            lang=lang,
            statement=statement,
        ),
        encoding="utf-8",
    )

    print(f"Created {rel}/  ({number}. {title} · {difficulty} · {folder_name})")
    print(f"  {rel}/{solution_name}  (empty)")
    print(f"  {rel}/writeup.qmd")
    if statement == NO_STATEMENT:
        reason = "it's a premium problem" if info.get("isPaidOnly") else "LeetCode didn't return it"
        print(f"  The problem statement is missing because {reason}; paste it into writeup.qmd.")
    print("Once it's solved and written up: python3 scripts/update_readme.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
