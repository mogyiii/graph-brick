---
title: Detail levels for bricks: one-line summaries, detail bricks, get_context(level)
kind: fact
status: shelved
tags: branch, shelved
builds_on:
- real-usage-check
- session-start-catalog
---
Work on branch `feat/detail-levels` that was not merged into main. Kept at tag `archive/feat/detail-levels` (commit 28b4f3c4d1, forked from main at 810aa9d75a). Look at it with `git log 810aa9d75a..archive/feat/detail-levels`; restore it with `git switch -c feat/detail-levels archive/feat/detail-levels`.

Why not merged: It was to be merged only if the session-start catalog clearly raised graph use. Checked 2026-12-30: it did not (see real-usage-check). Detail levels make room for more content, and more content is not what is missing. Take it up again if a graph outgrows the catalog cap (~120 bricks) and shorter titles do not help.

Commits (1):
- 28b4f3c 2026-12-22 Add levels of detail: brick summaries, detail bricks, get_context(level)
  - summary: an optional one-line field; the first sentences of the body
    stand in without one
  - detail_of: details live in bricks of their own; the main brick names them
  - get_context(level=summary|normal|full); bricks past the budget now get
    one line each while there is room
  - the session-start catalog counts detail bricks instead of listing them

Changed: 9 files changed, 421 insertions(+), 59 deletions(-).
- README.md
- evals/retrieval.py
- src/graphbrick/commands.py
- src/graphbrick/files.py
- src/graphbrick/globalwall.py
- src/graphbrick/hooks.py
- src/graphbrick/server.py
- src/graphbrick/store.py
- tests/test_levels.py
