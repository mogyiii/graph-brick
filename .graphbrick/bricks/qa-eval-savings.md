---
title: Questions: graph saves cost only when it holds the answer; a miss costs extra
kind: fact
status: built
tags: cost, eval, measure, questions
source:
- README.md#evals  [256bf5d45ec26b6b]
- evals/agent.py  [41608ff491938b3d]
builds_on:
- claude-md-block-required
---
2026-12-25, 60 questions on a real project's graph (128 bricks), with graph vs files only, one run each. Answer in graph (47): 45 vs 41 right, -16 % cost (95 %: -23..-8), -57 % output tokens. Answer only in code/docs (7): both all right, but +21 % cost, +59 % turns: graph asked first, files read anyway. Second set the same day, 20 questions written from uncovered code: +30 % (95 %: +15..+53), 17 vs 20 right; adding file lines to the reply did not fix it (shelved-signpost). Growing from 88 to 128 bricks did not change the saving on the same 16 questions (-22 %, now -21 %). The one plainly wrong graph answer came from an imprecise brick (base values given without saying a bonus applies). Consequences: brick accuracy matters more than brick count; say what a number is (base or final, unit); do not quote the all-questions figure alone, most questions were written from the graph. Method pitfalls: baseline needs a project copy without .graphbrick, hook and CLAUDE.md block; answer keys written from bricks repeat the bricks' errors, so check disputed answers in the code.
