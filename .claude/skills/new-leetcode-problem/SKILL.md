---
name: new-leetcode-problem
description: Scaffold a new LeetCode SQL problem in the Leetcode-SQL repo from its URL. Creates problems/NNNN-slug/ with an empty solution.sql and a writeup.qmd pre-filled with front matter (title, number, difficulty, url, date, categories) and the problem statement, ready for the user to add their own solution and explanation. Use this whenever the user sends or pastes a leetcode.com/problems/... link, even with no other words, or asks to start, add, set up, create a folder for, or scaffold a LeetCode problem in this repo ("next problem", "new one", a problem slug or name).
argument-hint: "[leetcode-problem-url]"
---

# New LeetCode problem

The user sends a LeetCode problem URL and you set up that problem's folder so they can
go straight to solving it. They write the solution and the explanation themselves: this
repo is their practice log, and working the problem out is the point. Your job ends at a
clean, correctly filled-in starting point.

Problem to scaffold: $ARGUMENTS
(If that's blank, take the URL or slug from the user's message. For several links, do
each one.)

## Steps

1. **Scaffold it with the repo's script**, from the repository root:

   ```bash
   cd "$(git rev-parse --show-toplevel)" && python3 scripts/new_problem.py "<url-or-slug>"
   ```

   The script looks the problem up on leetcode.com and creates `problems/<NNNN>-<slug>/`
   with an empty `solution.sql` and a `writeup.qmd` whose front matter and `## Problem`
   section are filled in. Use the script rather than writing the files by hand: it keeps
   folder names, front matter and statement formatting identical to the rest of the
   repo, and the README tracker depends on that. Options, when the user asks for them:
   - `--examples` to keep LeetCode's worked examples, which are left out by default to
     match the existing write-ups.
   - `--date YYYY-MM-DD` if they're logging a problem solved on another day.

   This repo holds SQL (Database) problems only, so the script refuses anything else,
   such as an algorithms or pandas problem. Tell the user that problem doesn't belong
   here rather than forcing it in.

   If the script reports that the folder already exists and isn't empty, stop and tell
   the user. That's their existing work; don't touch it. If the lookup fails (offline,
   rate-limited), relay the script's message. Retry with `--number --title --difficulty`
   only if you know those details for certain.

2. **Check the problem statement.** Read the new `writeup.qmd`. The statement is
   LeetCode's own text converted from HTML, so it normally needs nothing. Skim it for
   conversion leftovers, such as a stray `**` or backtick, a broken code fence around a
   table, or fragments of a worked example, and fix only those. Keep LeetCode's wording:
   don't summarize or paraphrase it.

   For a premium problem LeetCode won't share the statement, so the script leaves a
   placeholder comment. Leave the placeholder and tell the user to paste the statement in.

3. **Suggest `categories`.** Replace `categories: []` with 1 to 3 tags for the techniques
   a solution will likely need. The README totals these under "Techniques practiced", so
   reuse the tags already in the repo rather than coining synonyms:

   ```bash
   grep -h '^categories:' problems/*/writeup.qmd | sed 's/categories://' | tr -d '[] ' | tr ',' '\n' | grep . | sort | uniq -c | sort -rn
   ```

   Coin a new lowercase-hyphenated tag (for example `window-function`) only when none of
   the existing ones fits. These are guesses made before the problem is solved, so say
   so in your reply.

4. **Leave the rest to the user.** Don't write a solution, hints or an explanation, and
   leave the solution file empty. An empty solution file is also how
   `scripts/update_readme.py` knows a problem isn't solved yet, so the tracker won't
   count it until the user fills it in. Don't run `update_readme.py`, and don't commit.

## Reply

Keep it short:

- The folder and problem, e.g. `problems/1729-find-followers-count/`: 1729. Find Followers Count (Easy).
- The categories you suggested, and a note that they're a guess to adjust once solved.
- Anything the user must do besides solving it, such as pasting a premium problem's statement.
- Next steps: put the solution in `solution.sql` and in the write-up's `## Solution`
  block, write the `## Explanation`, then run `python3 scripts/update_readme.py`.
