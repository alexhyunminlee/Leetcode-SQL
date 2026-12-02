#!/usr/bin/env python3
"""Benchmark a solution on synthetic data built only from its problem statement.

The test data comes from a generator written *blind*: by someone (in practice a
fresh Claude agent) who has read the problem statement and nothing else, never the
solution. This script keeps the two sides apart:

    brief     PROBLEM --out DIR   copy the write-up's `## Problem` section, and nothing
                                  else, into a new staging folder outside the repo
    validate  DIR                 check the generator files in DIR in a throwaway
                                  Postgres (never opens a solution)
    adopt     DIR PROBLEM         copy the validated generator files into
                                  problems/<NNNN>-<slug>/benchmark/
    run       PROBLEM             run solution.sql on the examples and on generated
                                  data at several sizes, time it with EXPLAIN ANALYZE,
                                  and save only the metrics

Generator files (the contract the blind generator writes to):

    generate.sql      psql script; builds every input table (same DDL as the statement)
                      and fills it. Variables :scale (rows in the largest table) and
                      :seed (for setseed), so a size + seed always gives the same data.
    examples/N.sql    the statement's Example N: its input tables with exactly the
                      example's rows, plus a table expected_output holding its Output.
    reference.sql     an independent PostgreSQL solution, used to cross-check results.
    check.sql         only for UPDATE/DELETE problems: the query whose output is the
                      table state to compare after the statement runs.

Every run starts its own PostgreSQL cluster in a temporary folder (initdb + pg_ctl
from your PATH, trust auth, Unix socket only) and deletes it afterwards, so no test
data outlives the run and your own Postgres server is never touched. What's kept:
benchmark/results.json and a generated `## Performance` block in writeup.qmd.

    python3 scripts/benchmark.py run 1729
    python3 scripts/benchmark.py run 1729 --scales 1000,100000 --runs 5 --dry-run

Standard library only; runs on Python 3.9+.
"""

from __future__ import annotations

import argparse
import datetime as dt
import decimal
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBLEMS = ROOT / "problems"

DEFAULT_SCALES = [1_000, 10_000, 100_000, 1_000_000]
VALIDATE_SCALES = [1_000, 10_000]
DEFAULT_SEED = 0.42
FIELD, RECORD, NULL = "\x1f", "\x1e", "<NULL>"
PROBLEM_SECTION_RE = re.compile(r"^## Problem[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S)
BLOCK_RE = re.compile(r"\n*<!-- benchmark:start -->.*?<!-- benchmark:end -->\n*", re.S)
GENERATOR_FILES = ("generate.sql", "reference.sql", "check.sql")
SEAL = "VALIDATED.json"


class Fail(Exception):
    """A problem to report to the user, not a crash."""


class Timeout(Exception):
    pass


# --------------------------------------------------------------------------- problems


def find_problem(problem: str) -> Path:
    """A problem folder from a number, slug, URL or folder name."""
    p = problem.strip().rstrip("/")
    m = re.search(r"leetcode\.com/problems/([a-z0-9-]+)", p)
    if m:
        p = m.group(1)
    name = Path(p).name
    if name.isdigit():
        hits = sorted(PROBLEMS.glob(f"{int(name):04d}-*"))
    elif re.fullmatch(r"\d{4}-[a-z0-9-]+", name):
        hits = [PROBLEMS / name]
    else:
        hits = sorted(PROBLEMS.glob(f"[0-9][0-9][0-9][0-9]-{name}"))
    hits = [h for h in hits if (h / "writeup.qmd").is_file()]
    if len(hits) != 1:
        raise Fail(f"No problem folder matches {problem!r}.")
    return hits[0]


def front_matter(writeup: str) -> dict:
    m = re.match(r"---\n(.*?)\n---", writeup, re.S)
    out = {}
    for line in (m.group(1) if m else "").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            out[key.strip()] = value.strip().strip('"')
    return out


def problem_section(writeup: str) -> str:
    m = PROBLEM_SECTION_RE.search(writeup)
    return m.group(1).strip() if m else ""


def show(path: Path) -> str:
    """A path relative to the repository when it's inside it."""
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def sha256(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def generator_files(folder: Path) -> list[Path]:
    """The generator's files in a staging or benchmark folder, in a fixed order."""
    files = [folder / n for n in GENERATOR_FILES if (folder / n).is_file()]
    return files + sorted((folder / "examples").glob("*.sql"), key=lambda p: (len(p.stem), p.stem))


def check_generator(folder: Path) -> tuple[list[Path], bool]:
    missing = [n for n in ("generate.sql", "reference.sql") if not (folder / n).is_file()]
    examples = sorted((folder / "examples").glob("*.sql"), key=lambda p: (len(p.stem), p.stem))
    if missing or not examples:
        what = missing + ([] if examples else ["examples/*.sql"])
        raise Fail(f"{folder} is missing {', '.join(what)}.")
    return examples, (folder / "check.sql").is_file()


# --------------------------------------------------------------------------- SQL text


def statement(sql: str) -> str:
    """One SQL statement, without the trailing semicolon or trailing comment lines.

    Whole-line `#` comments (MySQL style, as in LeetCode's MySQL template) become `--`
    comments: in PostgreSQL `#` is an operator and can't start a line of a statement.
    """
    lines = [re.sub(r"^(\s*)#", r"\1--", line) for line in sql.strip().splitlines()]
    while lines and (not lines[-1].strip() or lines[-1].strip().startswith("--")):
        lines.pop()
    text = "\n".join(lines).rstrip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    if not text:
        raise Fail("The SQL file is empty.")
    return text


def normalize(field: str) -> str:
    """Compare numbers by value, so 2, 2.0 and 2.00 count as the same answer."""
    if re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", field):
        try:
            d = decimal.Decimal(field).normalize()
            return "0" if d.is_zero() else format(d, "f")
        except decimal.InvalidOperation:
            pass
    return field


def parse_rows(out: str) -> tuple[list[str], list[tuple]]:
    """psql unaligned output with a header line -> (column names, rows)."""
    records = [r for r in out.split(RECORD) if r != "" and r != "\n"]
    records = [r.strip("\n") for r in records]
    if not records:
        return [], []
    header = records[0].split(FIELD)
    rows = [tuple(normalize(f) for f in r.split(FIELD)) for r in records[1:]]
    return header, rows


def compare(left: list[tuple], right: list[tuple]) -> tuple[bool, list[tuple], list[tuple]]:
    """Multiset comparison: the same rows the same number of times, in any order."""
    from collections import Counter

    a, b = Counter(left), Counter(right)
    only_left = list((a - b).elements())
    only_right = list((b - a).elements())
    return not only_left and not only_right, only_left[:5], only_right[:5]


# --------------------------------------------------------------------------- Postgres


def pg_bin(name: str) -> str:
    found = shutil.which(name)
    if not found:
        try:
            bindir = subprocess.run(["pg_config", "--bindir"], capture_output=True, text=True, check=True).stdout.strip()
            candidate = Path(bindir) / name
            found = str(candidate) if candidate.exists() else None
        except (OSError, subprocess.CalledProcessError):
            found = None
    if not found:
        raise Fail(f"Can't find PostgreSQL's `{name}`. Install PostgreSQL (brew install postgresql@18) or put its bin folder on PATH.")
    return found


class Cluster:
    """A throwaway PostgreSQL cluster in a temp folder; deleted, data and all, on exit."""

    def __init__(self, timeout_s: float):
        self.timeout_ms = int(timeout_s * 1000)
        self.dir = Path(tempfile.mkdtemp(prefix="lcbench-"))
        self.data = self.dir / "data"
        self.psql = pg_bin("psql")

    def __enter__(self) -> "Cluster":
        try:
            subprocess.run(
                [pg_bin("initdb"), "-D", str(self.data), "-U", "bench", "-A", "trust", "-E", "UTF8",
                 "--locale=C", "--no-sync", "--no-instructions"],
                capture_output=True, text=True, check=True,
            )
            opts = (f"-k {self.dir} -p 5432 -c listen_addresses='' -c fsync=off -c synchronous_commit=off "
                    "-c full_page_writes=off -c autovacuum=off")
            subprocess.run(
                [pg_bin("pg_ctl"), "-D", str(self.data), "-o", opts, "-l", str(self.dir / "server.log"), "-w", "start"],
                capture_output=True, text=True, check=True,
            )
        except subprocess.CalledProcessError as exc:
            self.__exit__(None, None, None)
            raise Fail(f"Couldn't start a temporary PostgreSQL cluster:\n{exc.stdout}{exc.stderr}")
        return self

    def __exit__(self, *exc) -> None:
        if (self.data / "postmaster.pid").exists():
            subprocess.run([pg_bin("pg_ctl"), "-D", str(self.data), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, db: str, sql: str | None = None, *, file: Path | None = None, variables: dict | None = None,
            header: bool = True, timeout: bool = True) -> str:
        args = [self.psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", str(self.dir), "-p", "5432", "-U", "bench",
                "-d", db, "-A", "-F", FIELD, "-R", RECORD, "-P", "footer=off", "-P", f"null={NULL}"]
        if not header:
            args.append("-t")
        for key, value in (variables or {}).items():
            args += ["-v", f"{key}={value}"]
        args += ["-f", str(file) if file else "-"]
        env = dict(os.environ, PGOPTIONS=f"-c statement_timeout={self.timeout_ms if timeout else 0}")
        proc = subprocess.run(args, input=sql or "", capture_output=True, text=True, env=env)
        if proc.returncode != 0:
            err = proc.stderr.strip()
            if "statement timeout" in err:
                raise Timeout(err)
            raise Fail(err or f"psql exited with {proc.returncode}")
        return proc.stdout

    def fresh_db(self, name: str) -> str:
        self.run("postgres", f"DROP DATABASE IF EXISTS {name}; CREATE DATABASE {name};", timeout=False)
        return name

    def drop_db(self, name: str) -> None:
        self.run("postgres", f"DROP DATABASE IF EXISTS {name};", timeout=False)

    def version(self) -> str:
        return self.run("postgres", "SELECT version();", header=False).strip(RECORD + "\n")

    def settings(self) -> dict:
        names = ("jit", "max_parallel_workers_per_gather", "shared_buffers", "work_mem", "random_page_cost")
        out = self.run("postgres", "SELECT name, current_setting(name) FROM pg_settings WHERE name IN (%s) ORDER BY 1;"
                       % ", ".join(f"'{n}'" for n in names), header=False)
        return dict(r.strip("\n").split(FIELD) for r in out.split(RECORD) if FIELD in r)

    # ----------------------------------------------------------- queries on a database

    def rows(self, db: str, sql: str) -> tuple[list[str], list[tuple]]:
        return parse_rows(self.run(db, sql))

    def result_of(self, db: str, stmt: str, check: str | None) -> tuple[list[str], list[tuple]]:
        """The rows a solution returns; for UPDATE/DELETE problems, the table state after it."""
        if check is None:
            return self.rows(db, stmt + "\n;")
        out = self.run(db, f"BEGIN;\n{stmt}\n;\n{check}\n;\nROLLBACK;")
        return parse_rows(out)

    def explain(self, db: str, stmt: str, dml: bool) -> dict:
        sql = f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)\n{stmt}\n;"
        if dml:
            sql = f"BEGIN;\n{sql}\nROLLBACK;"
        out = self.run(db, sql, header=False).strip(RECORD + "\n")
        return json.loads(out)[0]

    def tables(self, db: str) -> dict[str, int]:
        names = self.run(db, "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1;", header=False)
        out = {}
        for name in [n.strip("\n") for n in names.split(RECORD) if n.strip("\n")]:
            if name == "expected_output":
                continue
            out[name] = int(self.run(db, f'SELECT count(*) FROM "{name}";', header=False).strip(RECORD + "\n"))
        return out

    def schema(self, db: str) -> set[tuple]:
        cols = self.run(db, """
            SELECT table_name, column_name, data_type FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name <> 'expected_output';""", header=False)
        cons = self.run(db, """
            SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint
            WHERE connamespace = 'public'::regnamespace AND conrelid::regclass::text <> 'expected_output';""",
                        header=False)
        out = set()
        for kind, text in (("column", cols), ("constraint", cons)):
            out |= {(kind, *r.strip("\n").split(FIELD)) for r in text.split(RECORD) if r.strip("\n")}
        return out

    def column_stats(self, db: str, table: str) -> list[str]:
        cols = self.run(db, f"""
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = '{table}' ORDER BY ordinal_position;""", header=False)
        lines = []
        for rec in [r.strip("\n") for r in cols.split(RECORD) if r.strip("\n")]:
            col, typ = rec.split(FIELD)
            expr = f'"{col}"::int' if typ == "boolean" else f'"{col}"'
            orderable = typ not in ("json", "jsonb", "point", "xml")
            sql = (f'SELECT count(*) - count("{col}"), count(DISTINCT "{col}"), '
                   + (f"min({expr})::text, max({expr})::text" if orderable else "NULL, NULL")
                   + f' FROM "{table}";')
            nulls, distinct, lo, hi = self.run(db, sql, header=False).strip(RECORD + "\n").split(FIELD)
            lines.append(f"    {col:<20} {typ:<18} nulls {nulls:>8}  distinct {distinct:>8}  min {lo[:24]!s:<24}  max {hi[:24]}")
        return lines


# --------------------------------------------------------------------------- plans


def plan_summary(node: dict) -> str:
    """A compact one-line plan tree, e.g. Sort(HashAggregate(Seq Scan on followers))."""
    kind = node["Node Type"]
    if kind == "Aggregate":
        kind = {"Hashed": "HashAggregate", "Sorted": "GroupAggregate", "Mixed": "MixedAggregate"}.get(
            node.get("Strategy"), "Aggregate")
    elif kind.endswith("Join") and node.get("Join Type") not in (None, "Inner"):
        kind = f"{kind[:-5]} {node['Join Type']} Join"
    elif kind == "SetOp":
        kind = f"{node.get('Strategy', '')} SetOp {node.get('Command', '')}".replace("  ", " ").strip()
    if node.get("Relation Name"):
        kind += f" on {node['Relation Name']}"
    elif node.get("CTE Name"):
        kind += f" on {node['CTE Name']}"
    children = [plan_summary(c) for c in node.get("Plans", [])]
    return f"{kind}({', '.join(children)})" if children else kind


def explain_metrics(e: dict) -> dict:
    plan = e["Plan"]
    jit = e.get("JIT", {}).get("Timing", {}).get("Total")
    return {
        "execution_ms": e["Execution Time"],
        "planning_ms": e["Planning Time"],
        "jit_ms": jit,
        "shared_hit_blocks": plan.get("Shared Hit Blocks", 0),
        "shared_read_blocks": plan.get("Shared Read Blocks", 0),
        "plan": plan_summary(plan),
    }


def spread(values: list[float]) -> dict:
    return {"median": round(statistics.median(values), 3), "min": round(min(values), 3), "max": round(max(values), 3)}


# --------------------------------------------------------------------------- examples


def run_examples(cluster: Cluster, examples: list[Path], stmts: dict[str, str], check: str | None,
                 verbose: bool) -> list[dict]:
    """Run each named statement on every example; compare with the example's expected output."""
    results = []
    for example in examples:
        db = cluster.fresh_db(f"example_{re.sub(r'[^a-z0-9]', '_', example.stem.lower())}")
        entry = {"example": example.stem}
        try:
            cluster.run(db, file=example, timeout=False)
            want_cols, want = cluster.rows(db, "SELECT * FROM expected_output;")
        except Fail as exc:
            raise Fail(f"examples/{example.name} doesn't load: {exc}")
        for who, stmt in stmts.items():
            try:
                cols, got = cluster.result_of(db, stmt, check)
            except (Fail, Timeout) as exc:
                entry[who] = "error"
                if verbose:
                    print(f"  example {example.stem}: {who} failed to run: {exc}")
                continue
            ok, missing, extra = compare(want, got)
            entry[who] = "pass" if ok else "fail"
            if cols and [c.lower() for c in cols] != [c.lower() for c in want_cols]:
                entry[f"{who}_columns"] = f"{cols} (expected {want_cols})"
            if verbose:
                print(f"  example {example.stem}: {who} {'matches' if ok else 'DOES NOT match'} the expected output"
                      + (f"  [column names {cols} vs expected {want_cols}]" if f"{who}_columns" in entry else ""))
                if not ok:
                    print(f"      expected but missing: {missing}\n      returned but not expected: {extra}")
        cluster.drop_db(db)
        results.append(entry)
    return results


# --------------------------------------------------------------------------- brief


def cmd_brief(args) -> int:
    folder = find_problem(args.problem)
    writeup = (folder / "writeup.qmd").read_text(encoding="utf-8")
    meta, section = front_matter(writeup), problem_section(writeup)
    gaps = [what for what, ok in (
        ("a table schema (`Column Name | Type`)", "Column Name" in section),
        ("a worked example (`**Example 1:**`)", "Example" in section),
        ("the example's Input and Output tables", "Input" in section and "Output" in section),
    ) if not ok]
    if gaps:
        raise Fail(
            f"{folder.name}'s `## Problem` section is missing {', '.join(gaps)}, so data can't be generated "
            f"faithfully. Restore the full statement first:\n  python3 scripts/new_problem.py --refresh {folder.name}")
    out = Path(args.out).expanduser().resolve()
    if out == ROOT or ROOT in out.parents:
        raise Fail("The staging folder must be outside the repository, away from the solutions.")
    if out.exists() and any(out.iterdir()):
        raise Fail(f"{out} isn't empty; give a new folder.")
    out.mkdir(parents=True, exist_ok=True)
    (out / "examples").mkdir()
    (out / "statement.md").write_text(
        f"# {meta.get('number', '')}. {meta.get('title', folder.name)}\n\n"
        f"Difficulty: {meta.get('difficulty', '?')} · {meta.get('url', '')}\n\n{section}\n",
        encoding="utf-8",
    )
    print(f"Staged the statement of {folder.name} (and nothing else) in {out}/statement.md")
    return 0


# --------------------------------------------------------------------------- validate


def cmd_validate(args) -> int:
    staging = Path(args.dir).expanduser().resolve()
    examples, dml = check_generator(staging)
    reference = statement((staging / "reference.sql").read_text(encoding="utf-8"))
    check = statement((staging / "check.sql").read_text(encoding="utf-8")) if dml else None
    scales = args.scales or VALIDATE_SCALES
    problems: list[str] = []

    with Cluster(args.timeout) as cluster:
        print(f"PostgreSQL: {cluster.version()}")
        print(f"\n1. Examples ({len(examples)}): reference.sql against each example's expected_output")
        ex = run_examples(cluster, examples, {"reference": reference}, check, verbose=True)
        problems += [f"reference.sql fails example {e['example']}" for e in ex if e["reference"] != "pass"]

        db = cluster.fresh_db("example_schema")
        cluster.run(db, file=examples[0], timeout=False)
        example_schema = cluster.schema(db)
        cluster.drop_db(db)

        print(f"\n2. generate.sql at scales {', '.join(f'{s:,}' for s in scales)} (seed {args.seed})")
        for scale in scales:
            db = cluster.fresh_db(f"scale_{scale}")
            try:
                cluster.run(db, file=staging / "generate.sql", variables={"scale": scale, "seed": args.seed}, timeout=False)
            except Fail as exc:
                raise Fail(f"generate.sql fails at scale {scale}: {exc}")
            cluster.run(db, "VACUUM ANALYZE;", timeout=False)
            counts = cluster.tables(db)
            print(f"\n  scale {scale:,}: " + ", ".join(f"{t} {n:,} rows" for t, n in counts.items()))
            if counts and not 0.5 * scale <= max(counts.values()) <= 2 * scale:
                problems.append(f"at scale {scale:,} the largest table has {max(counts.values()):,} rows "
                                "(expected roughly :scale)")
            gen_schema = cluster.schema(db)
            if gen_schema != example_schema:
                diff = sorted(gen_schema ^ example_schema)
                problems.append(f"generate.sql's tables differ from examples/{examples[0].name}'s: {diff[:6]}")
            if scale == scales[0]:
                for table in counts:
                    print(f"  {table}:")
                    print("\n".join(cluster.column_stats(db, table)))
            try:
                cols, rows = cluster.result_of(db, reference, check)
                print(f"  reference.sql returns {len(rows):,} rows {cols}")
                for row in rows[:3]:
                    print(f"      {row}")
            except (Fail, Timeout) as exc:
                problems.append(f"reference.sql fails on generated data at scale {scale}: {exc}")
            for query in args.query or []:
                try:
                    cols, rows = cluster.rows(db, statement(query) + "\n;")
                    print(f"  query: {query.strip()[:100]}\n      {cols}")
                    for row in rows[:20]:
                        print(f"      {row}")
                except (Fail, Timeout) as exc:
                    print(f"  query failed: {exc}")
            if scale == scales[0]:
                digest = lambda: cluster.run(db, "".join(
                    f"SELECT md5(string_agg(t::text, ',' ORDER BY t::text)) FROM \"{t}\" AS t;" for t in counts),
                    header=False)
                first = digest()
                cluster.drop_db(db)
                db = cluster.fresh_db(f"scale_{scale}")
                cluster.run(db, file=staging / "generate.sql", variables={"scale": scale, "seed": args.seed}, timeout=False)
                if digest() != first:
                    problems.append("generate.sql isn't deterministic: the same scale and seed gave different data "
                                    "(call setseed(:seed) before any random())")
                else:
                    print("  deterministic: the same scale and seed give identical data")
            cluster.drop_db(db)

    seal = staging / SEAL
    if problems:
        seal.unlink(missing_ok=True)
        print("\nNOT VALID:\n" + "\n".join(f"  - {p}" for p in problems))
        return 1
    seal.write_text(json.dumps({"sha256": sha256(generator_files(staging)),
                                "validated_at": dt.datetime.now().isoformat(timespec="seconds")}, indent=2) + "\n")
    print(f"\nVALID. Sealed in {SEAL}; editing any generator file breaks the seal until you validate again.")
    return 0


# --------------------------------------------------------------------------- adopt


def cmd_adopt(args) -> int:
    staging = Path(args.dir).expanduser().resolve()
    folder = find_problem(args.problem)
    check_generator(staging)
    seal = staging / SEAL
    if not seal.is_file() or json.loads(seal.read_text())["sha256"] != sha256(generator_files(staging)):
        raise Fail(f"{staging} hasn't passed `validate` since its files last changed; validate it first.")
    bench = folder / "benchmark"
    existing = generator_files(bench) if bench.is_dir() else []
    if existing and not args.force:
        raise Fail(f"{show(bench)} already has a generator. Pass --force to replace it "
                   "(only with one written blind, from the statement).")
    for old in existing:
        old.unlink()
    (bench / "examples").mkdir(parents=True, exist_ok=True)
    for src in generator_files(staging):
        dest = bench / src.relative_to(staging)
        shutil.copyfile(src, dest)
    provenance = {
        "adopted_at": dt.datetime.now().isoformat(timespec="seconds"),
        "generator_sha256": sha256(generator_files(bench)),
        "written_from": "the write-up's `## Problem` section only (see scripts/benchmark.py brief)",
    }
    (bench / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
    print(f"Adopted the generator into {show(bench)}/ ({len(generator_files(bench))} files).")
    return 0


# --------------------------------------------------------------------------- run


def fmt_ms(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000:.2f} s"
    return f"{ms:.2f} ms" if ms < 10 else f"{ms:.1f} ms" if ms < 100 else f"{ms:.0f} ms"


def writeup_block(results: dict) -> str:
    sizes = results["sizes"]
    lines = [
        "<!-- benchmark:start -->",
        "<!-- Generated by scripts/benchmark.py from benchmark/results.json. Rerun the benchmark rather than editing this block. -->",
        "## Performance",
        "",
        "Measured with `EXPLAIN ANALYZE` on synthetic data that was generated from the problem statement alone "
        f"(the generator never saw the solution), in {results['postgres_short']}. "
        f"Each time is the median of {results['method']['runs']} runs.",
        "",
        "| Input rows | Result rows | Execution | Planning | Plan |",
        "|------------|------------:|----------:|---------:|------|",
    ]
    for s in sizes:
        tables = " · ".join(f"{t} {n:,}" for t, n in s["tables"].items())
        if s.get("timed_out"):
            lines.append(f"| {tables} | | > {results['method']['timeout_s']:g} s | | timed out |")
            continue
        if s.get("error"):
            lines.append(f"| {tables} | | | | error: {s['error'][:60]} |")
            continue
        flag = "" if s["agrees_with_reference"] else " ⚠️"
        lines.append(f"| {tables} | {s['result_rows']:,}{flag} | {fmt_ms(s['execution_ms']['median'])} "
                     f"| {fmt_ms(s['planning_ms']['median'])} | `{s['plan']}` |")
    ex = results["examples"]
    passed = sum(e["solution"] == "pass" for e in ex)
    measured = [s for s in sizes if "agrees_with_reference" in s]
    agree = all(s["agrees_with_reference"] for s in measured)
    lines += [
        "",
        f"{'✅' if passed == len(ex) else '❌'} Reproduces {passed} of {len(ex)} worked example"
        f"{'s' if len(ex) != 1 else ''} from the statement · "
        + ("✅ Returns the same rows as an independent reference query at every size."
           if agree else "⚠️ Disagrees with the independent reference query where marked."),
        "<!-- benchmark:end -->",
    ]
    return "\n".join(lines)


def cmd_run(args) -> int:
    folder = find_problem(args.problem)
    bench = Path(args.bench_dir).resolve() if args.bench_dir else folder / "benchmark"
    examples, dml = check_generator(bench)
    sol_path = folder / "solution.sql"
    if not sol_path.is_file() or not sol_path.read_text(encoding="utf-8").strip():
        raise Fail(f"{folder.name}/solution.sql is empty; there's nothing to benchmark yet.")
    solution = statement(sol_path.read_text(encoding="utf-8"))
    reference = statement((bench / "reference.sql").read_text(encoding="utf-8"))
    check = statement((bench / "check.sql").read_text(encoding="utf-8")) if dml else None
    scales = args.scales or DEFAULT_SCALES
    meta = front_matter((folder / "writeup.qmd").read_text(encoding="utf-8"))

    with Cluster(args.timeout) as cluster:
        version = cluster.version()
        short = " ".join(version.split()[:2])
        print(f"{folder.name} · {short} · seed {args.seed} · {args.runs} timed runs after {args.warmup} warm-up")
        print(f"\nExamples from the statement:")
        ex = run_examples(cluster, examples, {"solution": solution, "reference": reference}, check, verbose=True)

        sizes = []
        for scale in scales:
            db = cluster.fresh_db(f"scale_{scale}")
            cluster.run(db, file=bench / "generate.sql", variables={"scale": scale, "seed": args.seed}, timeout=False)
            cluster.run(db, "VACUUM ANALYZE;", timeout=False)
            entry: dict = {"scale": scale, "tables": cluster.tables(db)}
            label = ", ".join(f"{t} {n:,}" for t, n in entry["tables"].items())
            try:
                _, mine = cluster.result_of(db, solution, check)
                _, ref = cluster.result_of(db, reference, check)
                ok, missing, extra = compare(ref, mine)
                entry["result_rows"] = len(mine)
                entry["agrees_with_reference"] = ok
                runs = []
                for i in range(args.warmup + args.runs):
                    if dml:  # rolled-back UPDATE/DELETE runs leave dead rows; clear them so every run sees the same table
                        cluster.run(db, "VACUUM;", timeout=False)
                    metrics = explain_metrics(cluster.explain(db, solution, dml))
                    if i >= args.warmup:
                        runs.append(metrics)
                entry["execution_ms"] = spread([r["execution_ms"] for r in runs])
                entry["planning_ms"] = spread([r["planning_ms"] for r in runs])
                jit = [r["jit_ms"] for r in runs if r["jit_ms"] is not None]
                entry["jit_ms"] = spread(jit) if jit else None
                median_run = sorted(runs, key=lambda r: r["execution_ms"])[len(runs) // 2]
                entry["buffers"] = {"shared_hit": median_run["shared_hit_blocks"], "shared_read": median_run["shared_read_blocks"]}
                entry["plan"] = median_run["plan"]
                print(f"\n  {label}\n    {fmt_ms(entry['execution_ms']['median'])} execution "
                      f"(min {fmt_ms(entry['execution_ms']['min'])}, max {fmt_ms(entry['execution_ms']['max'])}), "
                      f"{fmt_ms(entry['planning_ms']['median'])} planning, {len(mine):,} rows"
                      + ("" if ok else "  ⚠️ DISAGREES with reference.sql")
                      + f"\n    {entry['plan']}")
                if not ok:
                    print(f"    reference rows the solution lacks (up to 5): {missing}\n"
                          f"    solution rows the reference lacks (up to 5): {extra}")
            except Timeout:
                entry["timed_out"] = True
                print(f"\n  {label}\n    timed out after {args.timeout:g} s; skipping larger sizes")
                sizes.append(entry)
                cluster.drop_db(db)
                break
            except Fail as exc:
                entry["error"] = str(exc).splitlines()[0]
                print(f"\n  {label}\n    error: {exc}")
                sizes.append(entry)
                cluster.drop_db(db)
                break
            sizes.append(entry)
            cluster.drop_db(db)
        settings = cluster.settings()

    results = {
        "problem": {"number": meta.get("number"), "title": meta.get("title"), "folder": folder.name},
        "measured_at": dt.datetime.now().isoformat(timespec="seconds"),
        "postgres": version,
        "postgres_short": short,
        "settings": settings,
        "method": {
            "timing": "EXPLAIN (ANALYZE, BUFFERS) execution time",
            "runs": args.runs, "warmup": args.warmup, "seed": args.seed, "timeout_s": args.timeout,
            "indexes": "only the keys and constraints the statement declares",
            "cluster": "fresh temporary cluster, deleted after the run",
        },
        "fingerprints": {
            "generator_sha256": sha256(generator_files(bench)),
            "solution_sha256": hashlib.sha256(sol_path.read_bytes()).hexdigest(),
        },
        "examples": ex,
        "sizes": sizes,
    }

    failed_examples = [e["example"] for e in ex if e["solution"] != "pass"]
    disagreements = [s["scale"] for s in sizes if s.get("agrees_with_reference") is False]
    bad_reference = [e["example"] for e in ex if e["reference"] != "pass"]

    if args.dry_run:
        print("\n--dry-run: nothing saved.")
    else:
        path = bench / "results.json"
        history = []
        if path.is_file():
            try:
                old = json.loads(path.read_text())
                history = old.get("history", [])
            except (ValueError, OSError):
                history = []
        history.append({
            "measured_at": results["measured_at"],
            "solution_sha256": results["fingerprints"]["solution_sha256"],
            "generator_sha256": results["fingerprints"]["generator_sha256"],
            "median_execution_ms": {str(s["scale"]): s["execution_ms"]["median"] for s in sizes if "execution_ms" in s},
        })
        results["history"] = history
        path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        writeup = folder / "writeup.qmd"
        text = writeup.read_text(encoding="utf-8")
        block = writeup_block(results)
        text = BLOCK_RE.sub("\n\n", text).rstrip("\n") + "\n\n" + block + "\n"
        writeup.write_text(text, encoding="utf-8")
        print(f"\nSaved {show(path)} and the `## Performance` block in {show(writeup)}.")

    if bad_reference:
        print(f"\n⚠️  reference.sql fails example(s) {bad_reference}: the generator side is wrong; regenerate it blind.")
    if failed_examples:
        print(f"\n❌ The solution doesn't reproduce example(s) {failed_examples} from the statement.")
    if disagreements:
        print(f"\n⚠️  The solution and reference.sql disagree at size(s) {disagreements}. Don't edit the generator to "
              "make them agree: either the solution has a bug the LeetCode tests missed, or the blind generator "
              "misread the statement.")
    return 2 if (failed_examples or disagreements or bad_reference) else 0


# --------------------------------------------------------------------------- main


def scale_list(text: str) -> list[int]:
    try:
        values = [int(v.replace("_", "")) for v in text.split(",") if v.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("scales are comma-separated row counts, e.g. 1000,100000")
    if not values or min(values) < 1:
        raise argparse.ArgumentTypeError("scales must be positive")
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     epilog="\n\n".join(__doc__.split("\n\n")[1:]),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("brief", help="stage a problem's statement (only) for the blind generator")
    p.add_argument("problem", help="number, slug, URL or folder name")
    p.add_argument("--out", required=True, help="a new, empty folder outside the repository")
    p.set_defaults(func=cmd_brief)

    for name, func, help_text in (("validate", cmd_validate, "check a staged generator; never reads a solution"),
                                  ("run", cmd_run, "benchmark a problem's solution.sql")):
        p = sub.add_parser(name, help=help_text)
        if name == "validate":
            p.add_argument("dir", help="the staging folder holding generate.sql, reference.sql, examples/")
            p.add_argument("--query", action="append", help="also run this query on the generated data and show its rows")
        else:
            p.add_argument("problem", help="number, slug, URL or folder name")
            p.add_argument("--runs", type=int, default=7, help="timed runs per size (default 7)")
            p.add_argument("--warmup", type=int, default=1, help="untimed runs first (default 1)")
            p.add_argument("--dry-run", action="store_true", help="print the results without saving anything")
            p.add_argument("--bench-dir", help=argparse.SUPPRESS)
        p.add_argument("--scales", type=scale_list, help="comma-separated sizes (rows in the largest table)")
        p.add_argument("--seed", type=float, default=DEFAULT_SEED, help="setseed() value in [-1, 1]")
        p.add_argument("--timeout", type=float, default=60, help="per-query time limit in seconds (default 60)")
        p.set_defaults(func=func)

    p = sub.add_parser("adopt", help="copy a validated generator into a problem's benchmark/ folder")
    p.add_argument("dir", help="the validated staging folder")
    p.add_argument("problem", help="number, slug, URL or folder name")
    p.add_argument("--force", action="store_true", help="replace an existing generator")
    p.set_defaults(func=cmd_adopt)

    args = parser.parse_args()
    seed = getattr(args, "seed", None)
    if seed is not None and not -1 <= seed <= 1:
        parser.error("--seed must be between -1 and 1")
    try:
        return args.func(args)
    except Fail as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
