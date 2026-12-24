---
title: Global wall refuses anything that names a project
kind: decision
status: built
tags: global, guard, privacy
source:
- src/graphbrick/globalwall.py#leaks  [a0f2b06bea28959a]
- src/graphbrick/globalwall.py#register  [e603090ea7bc064b]
builds_on:
- graphbrick-overview
---
~/.graphbrick/global holds knowledge shared by all projects. Bricks naming a connected project or its path are refused, sources may only be URLs. Why: private project facts must not leak through shared knowledge. init always puts the project on the guard list (projects.json, local). This repo is deliberately NOT on it: otherwise no global brick could mention graphbrick. So do not run plain `graphbrick init` here.
