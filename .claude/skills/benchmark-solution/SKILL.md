---
name: benchmark-solution
description: Measure how a solved LeetCode SQL problem's solution performs in this repo. EXPLAIN ANALYZE timings and query plans at 1K to 1M rows, on synthetic test data generated blind from the problem statement (never from the solution), saved as benchmark/results.json plus a Performance section in the write-up. Use whenever the user asks for a performance metric, benchmark, timing, speed, scaling, query plan or EXPLAIN ANALYZE for a problem or solution here ("benchmark 1729", "how fast is my solution", "create a performance metric", "benchmark all my solutions", "rerun the benchmark").
argument-hint: "[problem number, slug or URL ...]"
---

# Benchmark a solution

The user wants to know how their solution performs as the data grows. Test data is
generated from the problem statement, the solution runs on it at several sizes under
`EXPLAIN ANALYZE`, and only the metrics are kept. The data lives in a temporary
PostgreSQL cluster that `scripts/benchmark.py` creates and deletes on every call.

Problems to benchmark: $ARGUMENTS
(If that's blank, take them from the user's message. "All" means every folder in
`problems/` whose `solution.sql` isn't empty.)

## The wall: the test data must never be influenced by the solution

The user requires this, and it isn't negotiable. Test data written by someone who has
seen the solution tends to fit the solution: it leaves out the cases the solution gets
wrong. So:

- **Only the `leetcode-data-generator` agent writes generator files** (`generate.sql`,
  `examples/*.sql`, `reference.sql`, `check.sql`). Spawn a **fresh** one for each
  problem. Never use `subagent_type: "fork"`: a fork inherits this conversation, which
  usually contains the solution. Never write or edit generator files yourself, even
  to fix a typo: you have very likely read the solution.
- **The agent gets the fixed prompt in step 3 and nothing more.** That means no
  solution SQL, nothing from the write-up's Solution or Explanation sections, no
  results, and no hints about the approach, tricky cases or what to "make sure to
  cover". The statement it is given is the whole brief.
- **Generator files are sealed once adopted.** If the solution then fails an example
  or disagrees with the reference, never change the data, the examples or the reference
  to make it pass. Only a new blind agent may replace them, and only for a reason found
  in the statement itself (step 6).
- **The wall works one way.** You may read the generator files at any time, for
  example to summarize the agent's assumptions for the user. What must never happen is
  solution knowledge flowing into them.
- If the agent's report says solution content reached it anyway, throw its output
  away and start again with a new staging folder and a new agent.

## Steps

Work from the repository root (`cd "$(git rev-parse --show-toplevel)"`).

1. **Check it's ready.** The problem's `solution.sql` must not be empty: an unsolved
   problem has nothing to benchmark, so say so. If `problems/<folder>/benchmark/generate.sql`
   already exists, the generator is sealed: skip to step 5, unless the user asked to
   regenerate it.

2. **Stage the statement.** Pick a new, empty folder in your scratchpad directory, never
   inside the repository, and run:

   ```bash
   python3 scripts/benchmark.py brief <problem> --out <STAGING>
   ```

   This copies only the write-up's `## Problem` section into `<STAGING>/statement.md`.
   If it reports the statement is missing schemas or examples, restore the full
   statement with `python3 scripts/new_problem.py --refresh <problem>` (this rewrites
   only that section), then stage again.

3. **Spawn the blind generator.** Use the Agent tool with
   `subagent_type: "leetcode-data-generator"`, the description
   `Blind data generator NNNN`, and exactly this prompt, with the two paths filled in:

   ```text
   Write the benchmark data generator for the LeetCode problem staged in:
   STAGING = <absolute staging path>
   The repository, for running scripts/benchmark.py only:
   REPO = <absolute repository root>
   Follow your instructions. Work only from STAGING/statement.md.
   ```

   If that agent type isn't available in this session (the agent list hasn't loaded it
   yet), use `subagent_type: "general-purpose"` instead. Its prompt is the body of
   `.claude/agents/leetcode-data-generator.md` (everything after the front matter),
   followed by the same prompt. Nothing else.

   For several problems, give each its own staging folder and agent. Up to four can run
   at once.

4. **Verify, then adopt.** Don't rely on the agent's report: run
   `python3 scripts/benchmark.py validate <STAGING>` yourself. If it isn't `VALID`,
   send the validate output back to the same agent (SendMessage) and let it fix its
   files. That output says nothing about the solution, so passing it on is safe. Once
   it's `VALID`:

   ```bash
   python3 scripts/benchmark.py adopt <STAGING> <problem>
   ```

   This copies the sealed files into `problems/<folder>/benchmark/` along with a
   `provenance.json`. Use `--force` only when the user asked for a regeneration.

5. **Run the benchmark.**

   ```bash
   python3 scripts/benchmark.py run <problem>
   ```

   By default it uses sizes 1K, 10K, 100K and 1M rows (in the largest table), 7 timed
   runs after 1 warm-up, a 60-second limit per query, and seed 0.42. Options:
   `--scales 1000,100000`, `--runs`, `--timeout`, `--seed`, and `--dry-run` to print
   without saving. It checks the solution against the statement's examples and against
   `reference.sql` at every size, then saves `benchmark/results.json` (metrics, plan
   summaries and a history of earlier runs, never data rows). It also writes or replaces
   the generated `## Performance` block at the end of `writeup.qmd`. Whole-line `#`
   comments (LeetCode's MySQL template) are read as comments; the user's file isn't
   changed.

6. **Read the outcome.**
   - **Exit 0:** the solution reproduces every example and matches the reference at
     every size.
   - **The solution fails an example:** the examples come straight from the statement,
     so the solution most likely has a real problem: dialect, output column names,
     rounding, NULLs or duplicates. Report what the run printed. If you think the agent
     transcribed an example wrongly, compare `examples/N.sql` with the statement's
     Example N yourself. Never fix it by hand: regenerate blind.
   - **The solution and the reference disagree at some size:** report it with the
     sample rows the run printed. Change nothing. Either the solution has a bug that
     LeetCode's tests missed, or the blind generator misread the statement. The user
     decides which. To regenerate, go back to step 2 with a new staging folder and a
     new agent, then `adopt --force`. If the user wants the agent told something,
     append their note verbatim to the prompt, and only if it's about the statement
     ("the statement says X"), never about the solution.
   - **A size timed out:** that's a result, often a sign of quadratic behavior. It is
     recorded, and larger sizes are skipped.
   - **The reference fails an example:** the generator side is broken. Regenerate blind.

7. **Leave the rest.** Don't commit, and don't run `update_readme.py` (the README
   tracker doesn't use benchmark results). Leave the staging folder in the scratchpad.

## Reply

Keep it short:

- A small table per problem: input sizes, median execution time, result rows, and the
  plan at the largest size.
- The checks: examples reproduced, agreement with the reference, any timeouts, and
  any column-name warnings.
- Two or three bullets on what the blind generator assumed (from the header of
  `generate.sql`), so the user can judge whether the data is realistic.
- The files written: `benchmark/` (generator, `provenance.json`, `results.json`) and
  the `## Performance` block in the write-up.
- Anything that needs the user's decision, such as a disagreement.
