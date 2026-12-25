---
title: CLAUDE.md block: always ask the graph first, do not gate on catalog titles
kind: decision
status: built
tags: catalog, claude-md, cost, eval
source:
- src/graphbrick/init.py#CLAUDE_MD_BLOCK  [4485bdf571f6c0db]
builds_on:
- qa-eval-savings
- session-start-catalog
---
Tried 2026-12-25: a block saying "read a brick only if a catalog title covers the question, else go straight to the files". 83 questions, cost against the current block: answer in graph (47) +5 % (95 %: +2..+8), because the graph was skipped on 9 questions it could answer; number lookups in uncovered code (20) -7 % (-23..+7), about 0 without one outlier; how/why from code (10) -4 % (-12..+5). Right answers unchanged (41/46 and 17/20 in both). Why it fails: a title does not tell what the brick holds; Claude saw a fitting title for 17 of 30 questions meant to be uncovered. So the block stays "graph first". Neither reply content (shelved-signpost) nor routing makes misses reliably cheaper. What decides is the share of questions the graph can answer: break-even about 55-60 % (a hit saves about 0.04 $, a miss costs 0.05-0.06 $).
