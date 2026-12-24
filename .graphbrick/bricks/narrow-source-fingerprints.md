---
title: Fingerprint sections and symbols, not whole files
kind: decision
status: built
tags: hash, source, staleness
source:
- src/graphbrick/store.py#fingerprint  [908474f706309541]
- src/graphbrick/store.py#is_current  [e37e05e3e0d10971]
- src/graphbrick/store.py#HASH_FORMAT  [ba4b946d206d2405]
- src/graphbrick/symbols.py#symbol_text  [9060c68a89d2ffcd]
builds_on:
- graphbrick-overview
---
Sources can be file, file.md#heading, code#Symbol. Why: whole-file hashes flagged 12-14 bricks after a round of work, mostly for unrelated edits; narrow ones 2-5, all real. A symbol covers its naming lines plus its whole definition (symbols.py) since 2026-12-25: naming lines alone missed changes inside a function (over 60 commits of a game project 15 of 139 symbol sources flagged, with definitions 23, whole files 106). No parser on purpose: brackets + indentation, no dependency; if unsure, naming lines only. Classes: naming lines only. Old fingerprints stay valid until `graphbrick upgrade`, so an update does not flag every brick at once. CRLF is normalized (HASH_FORMAT 2) because autocrlf checkouts flagged everything. Untrackable sources (folder, missing file or anchor) are reported at save.
