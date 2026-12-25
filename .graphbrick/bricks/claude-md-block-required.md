---
title: CLAUDE.md block is needed: Claude does not use the graph on its own
kind: fact
status: built
tags: adoption, claude-md, eval, init
source:
- src/graphbrick/init.py#CLAUDE_MD_BLOCK  [4485bdf571f6c0db]
- README.md#evals  [256bf5d45ec26b6b]
builds_on:
- graphbrick-overview
---
End-to-end eval (evals/agent.py): without an instruction Claude never called the graph; with the "graphbrick first" block it did on 20 of 20 questions: 16/16 correct (files only 13 correct, 3 partial), 22 % less cost, 43 % fewer turns. Hence init appends the block. Later 60-question run: see qa-eval-savings. Holds for question answering only; for coding tasks see coding-experiment.
