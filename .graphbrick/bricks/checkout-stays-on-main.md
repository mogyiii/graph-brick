---
title: This checkout must stay on main and working
kind: rule
status: built
tags: git, hook, workflow, worktree
source:
- src/graphbrick/init.py#launcher  [4a3c205c1dcbb447]
builds_on:
- graphbrick-overview
---
Run from a checkout, init writes `uv --directory <this repo> run ...` into other projects' hooks and MCP config (init.launcher). So whatever is checked out here is live for every connected project. A broken state is silent: the SessionStart hook exits 0 on any error, the catalog is just missing. Do feature work in a separate git worktree, merge when tests pass.
