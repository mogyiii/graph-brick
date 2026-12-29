# graphbrick

A layered knowledge graph for LLMs, served over MCP.

Knowledge lives in small, self-contained **bricks**: one concept, one API, one decision, one rule.
Bricks are joined by typed edges. `builds_on` and `part_of` edges form an acyclic "wall": every brick
rests on its prerequisites. Instead of digging through files, the AI asks for the **minimal set of
bricks** a topic needs, ordered from the foundations up, within a character budget.

```
get_context("auth flow")
  → TCP → HTTP → JWT, Sessions → Auth flow [TARGET]
```

## Tools

| Tool | What it does |
|---|---|
| `get_context(topic, depth, max_chars)` | The main query: the topic and its prerequisites, foundations first. The whole answer stays within `max_chars`; bricks past the budget are listed by id only. |
| `search(query)` | Keyword search (FTS5, accent-insensitive, IDF-weighted). Hits are ranked by how much of the query they cover; not every word has to match. Accented (Hungarian) words also get simple suffix stripping. |
| `get_brick(id)` | One brick in full, with its incoming and outgoing edges. |
| `add_brick(...)` | Add a brick, or update one with the same `id`. `builds_on` / `part_of` links can be given at once. `status="planned"` marks a feature that is not built yet. |
| `link` / `unlink` | Manage edges. A structural edge that would create a cycle is refused. |
| `impact(id)` | Which bricks build on this one, directly or indirectly: what to review when it changes. |
| `overview()` | Size, types, foundation bricks, tags: a quick orientation for the AI. |
| `list_bricks`, `check_stale`, `delete_brick` | List (filter by kind, tag or status), check for outdated sources, delete. |
| `usage_stats(days)` | Summary of the usage log: calls and answer sizes per tool, the most and never served bricks, and queries that found nothing (missing knowledge). |

**Edge types:** `builds_on`, `part_of`, `example_of`, `supersedes`, `contradicts`, `related`.

## How it behaves

**Language: English bricks, English keywords.** Search is lexical: it knows no synonyms and does not
translate. So the server instructions ask the AI to write bricks in terse, telegraphic English and to
search with 4–10 English keywords plus synonyms, whatever language the user speaks. On a real project
graph (48 rephrased questions, `evals/retrieval.py`) this raised hit@1 from 0.38 to 0.90 and recall@5
from 0.67 to 0.98, compared with Hungarian bricks and raw questions. With the graph grown to 88 bricks
it holds at hit@1 0.94 and recall@5 0.94 (60 questions, 46 of them answerable from the graph).

**What `get_context` returns in full:** first the target(s), then their prerequisites, ranked by
closeness and by fit to the topic. Bricks that build directly on the target are added when they are
relevant to the query. Hubs (bricks that at least 5 others build on, such as a project overview) are
pushed back, because nearly every query reaches them.

**Weak match:** if the best brick covers less than 35% of the query's weight, `get_context` starts with
a `WEAK MATCH` warning: the answer is probably not in the graph, so the AI should say so rather than
guess, or try other keywords once. On the test project it flags 7 of 14 questions the graph does not
cover, and 1 of 46 that it does.

**Staleness:** a brick's `source` can be one reference or a list, and the server stores a
fingerprint of each local one:

| Source | Fingerprint |
|---|---|
| `src/auth.py`, `src/auth.py:40` | the whole file |
| `docs/rules.md#combat` | one Markdown section: its heading up to the next heading of the same level. The anchor may be the start of the heading (`#v20-addendum` for "v2.0 Addendum (2026-11-18) — …") |
| `src/sim.cs#MaxDepth` | the lines of a code file that name the symbol and its whole definition: a function's body, a property, a constant's value, an enum. Of a class only the naming lines; cite the file for a whole class |
| `https://…` | not tracked |
| a folder | not tracked: `add_brick` answers with `untracked_sources` (also for a missing file or an anchor that is not in the file), so the writer can fix the reference |

If a fingerprint changes later, `get_context` marks the brick `SOURCE CHANGED`, and `check_stale` says
which source changed (or that a file, section or symbol is gone). Line endings do not count, so a git
checkout that turns LF into CRLF does not flag anything. Narrow sources keep this useful: on
a real project, whole-file hashes flagged 12 and 14 bricks after two rounds of work, mostly for
unrelated additions to shared docs; section and symbol sources flagged 2 and 5, all real changes,
including two rules that had moved to another file and that whole-file hashes missed. Re-saving the
brick with the same source (`add_brick(id=..., source=...)`) re-fingerprints it and marks it
verified. A brick replaced by another through a `supersedes` edge is marked `OUTDATED`. A definition is found by brackets and
indentation, not by a parser (C#, JavaScript, TypeScript, Python, GDScript, Java, Kotlin, Go, Rust,
C, C++, Swift, PHP, Dart, Scala); where that fails, only the naming lines count.

Bricks saved before 2026-12-25 hold a fingerprint of the naming lines alone. It stays valid, so nothing
becomes outdated by itself, but it misses changes inside a function. `graphbrick upgrade` replaces it
where git shows that the definition is the same as when the brick was last committed, and lists the
others to check (`--dry-run` only reports). An older graphbrick reports the new fingerprints as
changed, so update every copy, CI included. Older databases
are migrated on open (section / symbol fingerprints, then line-ending-free ones): a source that was
up to date gets the new fingerprint, a changed one stays changed.

**Planned bricks:** a milestone or design that is not built yet goes in a brick with
`status="planned"`. It can link to the built bricks it will rest on, so when work on it starts,
`get_context(topic, include_planned=True)` returns the plan with its foundations, and `impact` on a
built brick shows which plans depend on it. Planned bricks stay out of `search` and `get_context`
unless `include_planned` is set or the topic is the brick's id; then they are flagged `PLANNED`. This
keeps the AI from taking a plan for existing code. Keep them short (decisions, constraints,
dependencies) and point `source` at the milestone doc. When the feature is built, rewrite the brick to
match what was built and set `status="built"`.

**Small local models** tend to get stuck: they send the same query again and again. So an empty
result says what to try next (English keywords, matching planned bricks, the brick titles), and a
call repeated within 10 minutes with an unchanged answer starts with `REPEATED CALL`; the answer
still follows, in case the first one has left the model's context.

**Usage log:** every tool call is written to the `usage_log` table (tool, arguments, answer size,
bricks served). Turn it off with `GRAPHBRICK_LOG=0`. Read it with `usage_stats`.

## Install

Requires [uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/mogyiii/graph-brick.git
cd graph-brick
uv sync
uv run pytest
```

## Connect to Claude Code

One command sets up a project (adjust the graphbrick path):

```powershell
uv --directory D:/Projects/graphbrick run graphbrick init D:/Projects/my-project
```

It does the four steps below, and skips each one that is already done, so it is safe to run again:

| Step | What it does |
|---|---|
| Graph | creates `.graphbrick/bricks/` (the graph, one file per brick, for git) and the local index `.graphbrick/graphbrick.db`, kept out of git by `.graphbrick/.gitignore`. See [Share the graph through git](#share-the-graph-through-git) |
| MCP server | `claude mcp add -s local graphbrick ...` with absolute paths (only you, only this folder). `--mcp project` writes the project's `.mcp.json` instead (shared with everyone who clones it); `--mcp none` skips this step |
| `CLAUDE.md` | appends the "graphbrick first" block (creates the file if there is none) |
| SessionStart hook | adds `graphbrick-stale` (the module `graphbrick.hooks`) to `.claude/settings.json`, keeping the settings already there |

The server and the hook start with `--no-sync`: a plain `uv run` reinstalls graphbrick after every code
change, and on Windows that fails while a server is still running, so nothing would start. After an
update that changes the dependencies, run `uv sync` in the graphbrick folder. Running `init` again
updates a hook from before 2026-12-25; for the server, first run `claude mcp remove -s local graphbrick`
in the project.

Restart Claude Code in the project afterwards, and commit `.graphbrick/bricks/`. `--db` picks
another database path.

### By hand

One database per project (run this in the project folder; adjust the graphbrick path):

```powershell
claude mcp add graphbrick -e GRAPHBRICK_DB=.graphbrick/graphbrick.db -- uv --directory D:/Projects/graphbrick run --no-sync python -m graphbrick.server
```

A relative `GRAPHBRICK_DB` is resolved from the folder the server starts in. `source` paths are
resolved from the database's folder; override that with `GRAPHBRICK_ROOT`. If your client
cannot set environment variables, pass `--db` and `--root` after `graphbrick` instead (use
absolute paths); they override the variables.

Claude does not reach for MCP tools on its own when it can read files instead. Add this block
to the project's `CLAUDE.md` (`graphbrick init` adds the same one):

```markdown
## Project knowledge: graphbrick first

This project has a graphbrick knowledge graph (MCP tools `mcp__graphbrick__*`). Before reading docs or code to answer a question about the project, call `get_context` with English keywords; read files only for what the graph does not cover, or to verify. If the reply starts with WEAK MATCH, the graph probably lacks the answer: check the code or say it is not documented. When you learn something durable, save it with `add_brick` in terse English.
```

Without such a line Claude never used the graph in our end-to-end test (`evals/agent.py`). With this
block in the project's `CLAUDE.md` and nothing else, it used the graph on all 20 questions, answered all 16 in-graph questions correctly (files only: 13 correct, 3 partial), and
needed 22% less cost and 43% fewer turns than reading the files. See [Evals](#evals).

## Session start: the catalog, unmerged branches and outdated bricks

The `graphbrick-stale` command runs as a Claude Code SessionStart hook. It puts three things into
Claude's context at the start of the session:

- **The catalog:** every brick as `id: title`, then the global wall's, with the instruction to read
  the bricks a task touches before reading code. In real sessions Claude called the graph only 2–11
  times in 20–40 minutes of work, and a keyword search on the prompt cannot pick for it: prompts are
  often in another language than the bricks. From the titles Claude matches by meaning. The catalog is
  capped at 10,000 characters (about 2.5k tokens; ~120 bricks fit). Turn it off with `--no-catalog`
  or `GRAPHBRICK_CATALOG=0`.
- **Unmerged branches:** the branches with commits that are not in the main branch (local and remote,
  newest first, at most 15), each with its date and newest commit subject, so a task that one of them
  already covers starts from that work. The branch checked out now is left out. Turn it off with
  `--no-branches` or `GRAPHBRICK_BRANCHES=0`.
- **Outdated bricks:** if a brick's source file changed or disappeared, the list of them, with the
  instruction to check the brick and fix it (or re-confirm it).

It prints nothing for an empty graph, and on any error it exits 0 quietly, so it never blocks a
session.

In the project's `.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "uv --directory D:/Projects/graphbrick run --no-sync python -m graphbrick.hooks --db D:/Projects/my-project/.graphbrick/graphbrick.db --root D:/Projects/my-project",
            "timeout": 30
          }
        ]
      }
    ]
  }
}
```

`GRAPHBRICK_DB` and `GRAPHBRICK_ROOT` can be used instead of `--db` and `--root`.

## Shelve a branch: keep dropped work findable

Work done on a branch that never got merged is easy to lose: months later nobody remembers which
branch it was on, or why it stopped. `graphbrick shelve` records it before the branch goes:

```
graphbrick shelve exp/wall-repair-off --why "We kept repair to fortifications; this one repairs every building." --delete
```

- tags the branch `archive/<branch>`, so deleting the branch loses nothing (`--delete` removes the
  local branch; push the tag to share it: `git push origin archive/<branch>`);
- writes a brick with status `shelved` on the current branch (normally main): why it was not merged,
  its commits, the files it touched, the bricks written on the branch (they would be lost with it), and
  how to restore it. A brick written by an AI on a branch is stuck there like the code; this brings its
  knowledge over.

A shelved brick is found by `search` and `get_context` like any other, flagged `SHELVED, on an
unmerged branch, not in the code`, so the next similar task starts from what was tried.

## Review a pull / merge request

`graphbrick review` lists the bricks a change makes outdated, at the moment it happens: their source
changed between the base branch and HEAD, but the brick did not follow.

```
graphbrick review                          # HEAD against the main branch
graphbrick review --base origin/develop --format markdown
```

- Only what this change did is listed. Bricks that were outdated before are counted, not blamed on
  it; bricks updated in the same change count as done.
- Sources with an anchor (`docs/x.md#heading`, `src/a.cs#MaxDepth`) count only if that section or
  symbol changed. A moved file is named with its new path.
- It reads git objects only: no database, no checkout of the base. Uncommitted changes do not count.
- Exit code 0; with `--strict` 1 if a brick needs a look; 2 if git fails (e.g. a shallow clone).

It needs the brick files in git ([Share the graph through git](#share-the-graph-through-git)).

GitHub Actions, `.github/workflows/graphbrick.yml`: one comment on the pull request, updated on each
push (on a pull request from a fork the token is read-only, so there it only fills the job summary):

```yaml
name: graphbrick
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: astral-sh/setup-uv@v6
      - run: |
          uvx --from git+https://github.com/mogyiii/graph-brick graphbrick review --format markdown > review.md
          cat review.md >> "$GITHUB_STEP_SUMMARY"
      - if: github.event.pull_request.head.repo.full_name == github.repository
        run: gh pr comment ${{ github.event.pull_request.number }} --body-file review.md --edit-last --create-if-none
        env:
          GH_TOKEN: ${{ github.token }}
```

GitLab CI: the job shows a warning on the merge request, the list is in its log. No token needed:

```yaml
graphbrick:
  image: ghcr.io/astral-sh/uv:python3.12-bookworm
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  variables:
    GIT_DEPTH: 0
  script:
    - uvx --from git+https://github.com/mogyiii/graph-brick graphbrick review --strict
  allow_failure: true
```

## Audit: are the bricks still right?

`check` and `review` notice when a source changes. They cannot notice a brick that was wrong from the
start, or was only half corrected: its source never moves again. `graphbrick audit` picks the bricks
nobody has checked for the longest time and prints them with instructions for an AI to compare them
with the code.

```
graphbrick audit                       # 10 bricks and how to check them
graphbrick audit --kind rule --count 5 # rules: these also turn up code that breaks them
graphbrick audit --list                # only the ids and when each was last checked
graphbrick audit --done id1 id2        # these were right: take others next time
```

In a Claude Code session, ask: "run `graphbrick audit` and follow what it prints". The report lists
problems in the code, wrong bricks and right ones; nothing is changed until you agree.

- The command itself calls no AI and changes no brick.
- "Last checked" is the last commit of the brick file, or a later `--done`. Bricks with the same date
  are drawn at random. The `--done` records are in the local database, so they are not shared through
  git, and are lost if the database is deleted.
- Outdated bricks are left out, `graphbrick check` lists them; so are planned and shelved ones.
- An AI does the checking, so a finding is a claim to verify, and "right" is not a proof.

## Share the graph through git

When several people (or branches) work on a project, the graph lives in git as plain files,
one per brick, in `.graphbrick/bricks/<id>.md`:

```markdown
---
title: Authentication: JWT, refresh tokens, sessions
kind: concept
status: built
tags: auth, security
source:
- src/auth/jwt.py  [984deed3d3685dac]
- docs/security.md#authentication  [b2584928dad84860]
builds_on:
- user-model
---
Access token 15 min, refresh token in an httpOnly cookie ...
```

- **The files are the graph; the database is a local index.** Every write goes to both. When
  files change under it (a pull, a merge, a branch switch), the server notices on its next call
  and reloads them: one folder listing when nothing changed, no LLM work, no rebuild by hand. A
  fresh clone builds its index from the files on first use.
- **Merges are plain git merges.** A brick keeps its outgoing edges (`builds_on`, `part_of`, ...)
  in its own file, items are sorted, one per line, and there are no timestamps or counters. So
  two people adding or linking different bricks never touch the same file; editing the same brick
  is an ordinary text conflict.
- **Staleness travels with the brick.** Each source carries its fingerprint, and the sources are
  in the same commit, so everyone on that commit sees the same outdated bricks.
- **Knowledge changes are reviewed with the code.** A brick updated in the same change shows up
  in the pull request diff.

`graphbrick check` lists what a merge can leave behind: files that cannot be read (conflict
markers), links to bricks that do not exist, cycles in `builds_on` / `part_of`, likely duplicates
(nearly the same title, no edge between them) and outdated sources. It exits with 1 on errors, for
CI. The SessionStart hook reports the same errors to Claude. A file that cannot be read keeps its
last good version in the index until it is fixed.

An existing database moves to files with `graphbrick export --root <project>` (also automatic
once `.graphbrick/bricks/` exists). The usage log stays local.

## Global wall: knowledge for every project

Some knowledge belongs to no single project: technology gotchas, tool behaviour, your own working
rules. `graphbrick init --global` creates a global wall in `~/.graphbrick/global/`
(`GRAPHBRICK_GLOBAL` overrides), laid out like a project graph: `bricks/*.md` (it can be its own
private git repo) and a local index.

- `get_context` and `search` read both walls. Project bricks come first; when the global wall
  matches the topic well, it gets the rest of the budget in its own section. Its bricks have ids
  like `global:git-autocrlf`, which `get_brick`, `link`, `delete_brick` and the rest accept.
- `add_brick(scope="global")` writes there; `overview` and `list_bricks` take `scope` too.
- **Guard:** every project connected with `graphbrick init` (once a global wall exists) goes on a
  local list, `projects.json` (not committed). A global brick that names one of them (folder name,
  or extra names given with `--name`) or contains its path is refused, and its sources may only be
  URLs. So a private project cannot leak into knowledge shared with other projects.
- Without a global wall nothing changes.

## Connect to Claude Desktop (or another MCP client)

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "graphbrick": {
      "command": "uv",
      "args": ["--directory", "D:/Projects/graphbrick", "run", "--no-sync", "python", "-m", "graphbrick.server"],
      "env": {
        "GRAPHBRICK_DB": "D:/Projects/my-project/.graphbrick/graphbrick.db",
        "GRAPHBRICK_ROOT": "D:/Projects/my-project"
      }
    }
  }
}
```

## Try it with MCP Inspector

```powershell
npx @modelcontextprotocol/inspector uv --directory D:/Projects/graphbrick run --no-sync python -m graphbrick.server
```

## Does it help? Measure sessions

`graphbrick measure` reads Claude Code transcripts (`~/.claude/projects/...`) and reports, per
session: active minutes, user turns, model calls, tokens and their input-equivalent cost (cache
write 1.25x, cache read 0.1x, output 5x), and tool use: reads and shell searches, how many
characters they returned, edits (also `sed -i`, redirects and heredoc scripts), graphbrick calls,
and how much was read before the first edit.

```
graphbrick measure --project D:/path/to/project --last 3
graphbrick measure --last 1 --record results.csv --task my-task --arm off
```

To compare the same task with and without the graph, run it twice from the same commit, each on
its own branch, from the command line:

- with the graph: `claude --strict-mcp-config --mcp-config graph-on.json`, where
  `graph-on.json` holds only the graphbrick server (`{"mcpServers": {"graphbrick": {...}}}`, as
  `claude mcp get graphbrick` shows it);
- without: `GRAPHBRICK_OFF=1` in the environment (the SessionStart hook stays silent) and
  `claude --strict-mcp-config --mcp-config off.json` with `{"mcpServers": {}}`.

Alternate which arm goes first, give both the same first message, keep Claude's memory folder the
same for both runs, then `--record` each session and judge the two results yourself before
looking at the numbers. A few pairs show a direction, not proof.

## Evals

**Retrieval** (no LLM, fast): does search find the right brick, and does `get_context` return it in
full?

```powershell
uv run python evals/retrieval.py --db path/to/graphbrick.db --questions questions.json --root path/to/project
```

The questions file is a JSON list. Each question has an `id`, the `question`, the `relevant` brick
ids that hold the answer, `in_graph: false` for a question the graph does not cover, an `expected`
answer (used by the end-to-end judge), optionally a `group` name for the end-to-end report and optionally a `query`: the keywords an LLM would send. It reports hit@1, recall@5, full-text coverage, and how many questions got the weak-match
warning.

**End to end** (`claude -p`, costs usage): does Claude answer project questions better or cheaper
with graphbrick? It runs every question with graphbrick, with graphbrick plus a "use the graph
first" hint, and with file tools only; then a blind judge grades the answers.

```powershell
uv run python evals/agent.py run --project path/to/project --baseline-project path/to/copy-without-graph --db graph-copy.db --questions questions.json --out runs.jsonl
uv run python evals/agent.py judge --questions questions.json --runs runs.jsonl --out verdicts.json
uv run python evals/agent.py report --questions questions.json --runs runs.jsonl --verdicts verdicts.json
```

Write tools are disallowed during the run; pass a copy of the graph anyway. `--baseline-project` is a
copy of the project without `.graphbrick/`, the SessionStart hook and the `CLAUDE.md` block; without
it the files-only runs can find the bricks with a plain file search. In the questions file set
`in_graph: false` only where the project documents no answer at all: there "not documented" is the
right answer.

Latest result, on a game project's graph (128 bricks; 60 questions, one run each; Claude Sonnet 5,
graded blind by Claude Opus, disputed answers checked by hand in the code; 2026-12-25):

| graphbrick vs files only | Right answers | Cost | Turns | Time | Output tokens |
|---|---|---|---|---|---|
| Answer is in the graph (47) | **45** vs 41 | **-16 %** ($0.197 vs $0.234) | -38 % | -29 % | -57 % |
| Answer is only in code or docs (7) | 7 vs 7 | **+21 %** ($0.265 vs $0.219) | +59 % | +36 % | +25 % |
| Documented nowhere (6) | 6 vs 6 | -11 % ($0.218 vs $0.245) | -30 % | -22 % | -52 % |
| All (60) | **58** vs 54 | **-11 %** ($0.207 vs $0.233) | -27 % | -22 % | -49 % |

How to read it:

- Most questions were written from the graph, so the "all" row flatters graphbrick. What you save
  depends on how often your questions hit the graph; a miss costs extra, because the graph is asked
  first and the files are read anyway.
- 95 % intervals for cost (bootstrap over questions): -23 to -8 % for the 47 in-graph questions,
  -24 to +3 % for the 6 undocumented ones. Four more right answers can partly be chance.
- The one plainly wrong answer with the graph came from an imprecise brick, where reading the code
  gave the right number. A wrong brick is worse than a missing one: keep `graphbrick check` and
  `graphbrick audit` in use.
- An earlier run (88 bricks) saved 22 % on 16 in-graph questions; the same 16 now save 21 %. It
  also showed that without the `CLAUDE.md` block Claude does not use the graph on its own.
- These are questions, not coding tasks: three coding tasks run with and without the graph showed
  no saving (2026-12-15).

## Layout

- `src/graphbrick/store.py`: the graph logic (SQLite, recursive CTEs, FTS5). Usable without MCP.
- `src/graphbrick/server.py`: thin MCP layer (`mcp` SDK 2.x, MCPServer) and the usage instructions for the AI.
- `src/graphbrick/hooks.py`: the `graphbrick-stale` SessionStart hook (catalog and outdated bricks).
- `src/graphbrick/init.py`: `graphbrick init`, which connects a project.
- `src/graphbrick/files.py`: the brick file format (one Markdown file per brick, for git).
- `src/graphbrick/commands.py`: `graphbrick export`, `graphbrick check` and `graphbrick upgrade`.
- `src/graphbrick/symbols.py`: where a code symbol's definition starts and ends.
- `src/graphbrick/globalwall.py`: the global wall and its guard.
- `src/graphbrick/measure.py`: `graphbrick measure`, session cost from transcripts.
- `src/graphbrick/branches.py`: unmerged branches for the hook, and `graphbrick shelve`.
- `src/graphbrick/audit.py`: `graphbrick audit`, bricks to compare with the code.
- `evals/`: retrieval and end-to-end evals.
- `tests/`: pytest tests.

## Ideas

- Learn from the usage log: queries with no or weak hits point to missing bricks.
- Importer: brick drafts from code or Markdown docs, with human approval.
- Vector search to find the entry point (hybrid search), for questions that are near misses lexically.

## License

Apache License 2.0. See [LICENSE](LICENSE).
