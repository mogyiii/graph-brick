---
title: Signpost: file lines in get_context, to make misses cheaper
kind: fact
status: shelved
tags: branch, shelved
builds_on:
- qa-eval-savings
---
Work on branch `feat/signpost` that was not merged into main. Kept at tag `archive/feat/signpost` (commit db23722e8f, forked from main at c5e9b9811f). Look at it with `git log c5e9b9811f..archive/feat/signpost`; restore it with `git switch -c feat/signpost archive/feat/signpost`.

Why not merged: Measured 2026-12-25 on 20 questions written from code the graph does not cover: files only 0.196 $, graph 0.255 (+30 %), graph + signpost 0.234 (+20 %), signpost with tools loaded up front (alwaysLoad) 0.229 (+17 %, 95 %: +8..+29). Gain over the plain graph came mostly from one outlier question. Hits did not get cheaper (+2 %), and it still gave wrong answers (2 of 40; files only 0 of 40, plain graph 2 of 20). A plain file search is already about 3 turns, so an extra call plus ~6000 characters of unrelated bricks cannot win: it can only break even. The alternative, skipping the graph when no catalog title fits, was measured too: see ask-graph-always.

Commits (1):
- db23722 2026-12-25 Prototype: get_context also returns matching file lines (signpost)
  Meant to make a miss in the graph cheaper: the reply ends with path:line hits
  from the project's git-tracked files. Measured on 20 questions the graph does
  not answer: still +17..20 % cost against plain file search, so not merged.

Changed: 3 files changed, 289 insertions(+), 6 deletions(-).
- src/graphbrick/server.py
- src/graphbrick/signpost.py
- tests/test_signpost.py
