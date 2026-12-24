---
title: Brick files are the graph, SQLite is a local index
kind: decision
status: built
tags: git, merge, sqlite, storage
source:
- src/graphbrick/files.py#render  [bb1992378168a4a7]
- src/graphbrick/store.py#sync  [c67b269a47da2e52]
- README.md#share-the-graph-through-git  [428d39d3a83b741a]
builds_on:
- graphbrick-overview
---
Since 2026-12-10 each brick is .graphbrick/bricks/<id>.md; graphbrick.db is a rebuildable index, not in git. Why: a binary database cannot be merged or reviewed; branches need their own graph state. Format chosen for conflict-free merges: outgoing edges in the source brick's file, items sorted one per line, no timestamps or counters. Every write goes to both; sync() reloads changed files on the next call. Only the usage log and audit --done records live in the db alone: lost if it is deleted.
