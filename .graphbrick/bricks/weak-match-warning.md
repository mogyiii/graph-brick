---
title: WEAK MATCH below 35 % coverage instead of guessing
kind: decision
status: built
tags: eval, get_context, search, threshold
source:
- src/graphbrick/store.py#WEAK_MATCH  [61a422bc18bb19ee]
builds_on:
- english-bricks-lexical-search
---
get_context starts with WEAK MATCH if the best brick covers < 0.35 of the query's IDF weight. Why: the AI answered from loosely related bricks when the graph lacked the answer. Threshold is a trade-off measured on the eval: flags 7 of 14 uncovered questions, 1 of 46 covered ones. Re-run evals/retrieval.py before changing it.
