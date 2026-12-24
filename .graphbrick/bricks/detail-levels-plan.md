---
title: Plan: detail levels for bricks, waiting for the usage check
kind: decision
status: planned
tags: branch, detail, get_context, summary
builds_on:
- session-start-catalog
---
Built on branch feat/detail-levels, not merged: one-line summary field, detail_of edges, get_context(level=summary|normal|full), catalog counts detail bricks instead of listing them. Merge only after the check around 2026-12-30: compare sessions before and after 2026-12-15 with `graphbrick measure` (graph calls per session, reads before the first edit). Calls clearly up: merge and run 2-3 new experiment pairs. Not up: rethink how knowledge reaches the session first.
