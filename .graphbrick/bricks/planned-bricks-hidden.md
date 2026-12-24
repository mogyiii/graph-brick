---
title: Planned bricks are hidden unless asked for
kind: decision
status: built
tags: planned, search, shelved, status
source:
- src/graphbrick/store.py#STATUSES  [cd320816cbcca453]
builds_on:
- graphbrick-overview
---
status planned stays out of search and get_context unless include_planned or named by id. Why: the AI took plans for existing code. When built: rewrite the same brick and set built, no second brick. shelved (dropped branch work) is NOT hidden, only flagged, because its purpose is to be found before the work is redone.
