---
title: Fingerprint sections and symbols, not whole files
kind: decision
status: built
tags: hash, source, staleness
source:
- src/graphbrick/store.py#fingerprint  [6e69444dc1059fa1]
- src/graphbrick/store.py#HASH_FORMAT  [00b902aba023e4ea]
builds_on:
- graphbrick-overview
---
Sources can be file, file.md#heading, code#Symbol. Why: whole-file hashes flagged 12-14 bricks after a round of work, mostly for unrelated edits; narrow ones 2-5, all real. CRLF is normalized (HASH_FORMAT 2) because autocrlf checkouts flagged everything. Untrackable sources (folder, missing file or anchor) are reported at save. Limit: code#Symbol hashes only the lines that name the symbol, so a change inside its body can pass unnoticed; cite the whole file when the body matters.
