---
title: This checkout must stay on main and working
kind: rule
status: built
tags: git, hook, workflow, worktree
source:
- src/graphbrick/init.py#launcher  [f554d47668f587d7]
builds_on:
- graphbrick-overview
---
Run from a checkout, init writes `uv --directory <this repo> run ...` into other projects' hooks and MCP config (init.launcher). So whatever is checked out here is live for every connected project. A broken state is silent: the SessionStart hook exits 0 on any error, the catalog is just missing. Do feature work in a separate git worktree, merge when tests pass. Start commands use `uv run --no-sync python -m graphbrick.<module>`, not `uv run graphbrick`: cache-keys (needed for uvx) make a plain uv run reinstall after every code change, and on Windows that fails while any server runs from the .exe, so no hook or server started in any project (2026-12-25). Cost: run `uv sync` by hand when dependencies change.
