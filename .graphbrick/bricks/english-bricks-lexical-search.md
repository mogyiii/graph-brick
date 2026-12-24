---
title: English bricks + English keywords; search stays lexical
kind: decision
status: built
tags: eval, fts5, language, search
source:
- README.md#how-it-behaves  [d49320b5980e9cd4]
builds_on:
- graphbrick-overview
---
Search = FTS5 prefixes + IDF weights; no synonyms, no translation. Instead of embeddings the server instructions make the LLM write terse English bricks and query with 4-10 English keywords in any user language. Why: on a real graph hit@1 0.38 -> 0.90, recall@5 0.67 -> 0.98 against Hungarian bricks + raw questions, with no model or extra dependency. Vector search is only an idea for lexical near misses. Hungarian suffix stripping applies to accented words only (it cut English words: combat -> comb).
