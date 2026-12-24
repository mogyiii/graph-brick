---
title: review and audit call no AI themselves
kind: decision
status: built
tags: audit, ci, cost, review
source:
- src/graphbrick/review.py  [1db092e99f7c46a1]
- src/graphbrick/audit.py#INSTRUCTIONS  [814286b7bdd088ec]
builds_on:
- narrow-source-fingerprints
---
review (merge requests) compares git objects only: no database, no key, no cost, so it runs in any CI. audit prints the longest-unchecked bricks plus instructions; the user's own AI session does the checking. Why: no API key or vendor in the tool. audit exists because fingerprints cannot see a brick that was wrong from the start. Its findings are claims to verify.
