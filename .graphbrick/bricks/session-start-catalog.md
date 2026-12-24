---
title: SessionStart shows the brick catalog, not prompt-matched bricks
kind: decision
status: built
tags: adoption, catalog, hook
source:
- src/graphbrick/hooks.py#MAX_CATALOG_CHARS  [bf4203bb95b69e51]
- src/graphbrick/hooks.py#catalog_message  [6c21a8d1b6713135]
builds_on:
- coding-experiment
---
Since 2026-12-15 the hook lists every brick as id: title. Rejected: injecting bricks matched to the prompt; prompts were Hungarian, bricks English, best hit covered 2-4 % of the prompt. Claude matches titles by meaning instead, so titles must say the point. Cap 10,000 characters (~120 bricks); a bigger graph needs shorter titles or detail levels. The hook never blocks a session: any error exits 0 quietly.
