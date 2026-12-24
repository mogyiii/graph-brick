---
title: graphbrick: what it is and what this graph holds
kind: concept
status: built
tags: architecture, overview
source:
- src/graphbrick/server.py#INSTRUCTIONS  [c256b861aadbfd34]
---
MCP server: layered knowledge graph ("wall") of small bricks for LLMs. store.py = all graph logic (SQLite, FTS5), usable without MCP; server.py = thin MCP layer. This graph holds only decisions, their reasons and rejected options; how the code works is in README.md and the source (about 3300 lines, quick to read). Do not add bricks that only describe code.
