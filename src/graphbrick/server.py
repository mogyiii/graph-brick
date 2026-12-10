"""MCP server exposing a BrickStore.

Config (environment variables):
  GRAPHBRICK_DB    path of the SQLite file   (default: ./graphbrick.db)
  GRAPHBRICK_ROOT  folder that relative `source` paths are resolved against
                   (default: the folder of the database file)
  GRAPHBRICK_LOG   set to 0 to stop recording tool calls in the usage_log table
                   (default: on; see the usage_stats tool)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .store import BRICK_KINDS, EDGE_TYPES, STATUSES, BrickError, BrickStore

INSTRUCTIONS = f"""\
graphbrick is a layered knowledge graph. Knowledge is stored as small "bricks"
linked by typed edges; `builds_on` / `part_of` edges form an acyclic wall where
each brick rests on its prerequisites.

How to use it well:
- Before reading lots of files or docs about a topic, call get_context(topic).
  It returns only the bricks needed, foundations first, within a size budget.
- Search is lexical (keyword prefixes, rare words weigh more); it knows no
  synonyms and no translation. So query with 4-10 ENGLISH keywords, whatever
  language the user speaks: the key concepts, the technical terms and code
  names the docs likely use, and a synonym or two (e.g. "Spearman counter
  strong weak", not "Kik ellen jó a lándzsás?").
- Call overview() once to see what the graph covers.
- When you learn something durable (a design decision, how a module works, a
  rule, a gotcha), save it with add_brick: one idea per brick, a `source`
  and `builds_on` links to prerequisites. Sources: a file, a Markdown section
  (docs/x.md#heading), a code symbol (src/a.cs#MaxDepth) or a URL; list every
  file whose change would make the brick wrong, as narrow as possible.
- Write bricks in English, terse, telegraphic: facts, numbers, code names and
  the reason in a short clause; no filler ("Tick 100 ms. Slow tick > 80 ms ->
  log. Why: ..."). Use the words a reader would search for.
- Prefer updating an existing brick (same id) over creating a near-duplicate;
  search(include_planned=true) first. If add_brick answers with `similar`,
  check those bricks and merge into one.
- If get_context starts with WEAK MATCH, the graph probably does not hold the
  answer: try other keywords once, then say it is not documented; do not
  answer from loosely related bricks.
- If get_context flags a brick as OUTDATED or SOURCE CHANGED, verify it against
  the source and update it.
- Plans (milestones, designs not built yet) go in bricks with status="planned".
  They are hidden from search and get_context unless include_planned=true, so
  they are never mistaken for existing code. When the feature is built, rewrite
  the brick to match what was built and set status="built".

Edge types: {", ".join(EDGE_TYPES)}. Brick kinds: {", ".join(BRICK_KINDS)}.
Statuses: {", ".join(STATUSES)}.
"""

mcp = MCPServer("graphbrick", instructions=INSTRUCTIONS)
_store: BrickStore | None = None


def store() -> BrickStore:
    global _store
    if _store is None:
        db = Path(os.environ.get("GRAPHBRICK_DB", "graphbrick.db")).expanduser().resolve()
        db.parent.mkdir(parents=True, exist_ok=True)
        root = os.environ.get("GRAPHBRICK_ROOT") or db.parent
        _store = BrickStore(db, root=root)
    try:
        _store.sync()  # pick up brick files changed by a git pull since the last call
    except OSError:
        pass
    return _store


def _ok(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1)


def _logging_on() -> bool:
    return os.environ.get("GRAPHBRICK_LOG", "1").lower() not in ("0", "false", "no", "off")


def _safe(fn, *args, **kwargs) -> str:
    """Run a store call for the tool that called this; turn errors into text; log the call."""
    caller = sys._getframe(1)
    tool, tool_args = caller.f_code.co_name, dict(caller.f_locals)
    st = store()
    st.last_ids = None
    try:
        result = fn(*args, **kwargs)
        text = result if isinstance(result, str) else _ok(result)
    except BrickError as e:
        text = f"Error: {e}"
    if _logging_on() and tool != "usage_stats":
        try:
            st.log_usage(tool, tool_args, text, st.last_ids)
        except Exception:  # the log must never break a tool
            pass
    return text


@mcp.tool()
def get_context(topic: str, depth: int = 3, max_chars: int = 6000, include_related: bool = True,
                include_planned: bool = False) -> str:
    """Get the minimal knowledge needed for a topic, foundations first.

    topic: a brick id, or English keywords (the best matching bricks are used as targets).
    depth: how many prerequisite layers to follow down.
    max_chars: size budget; bricks beyond it are listed by title only.
    include_planned: also use planned bricks (features not built yet), e.g. when
                     starting work on a milestone.
    """
    return _safe(store().get_context, topic, depth=depth, max_chars=max_chars,
                 include_related=include_related, include_planned=include_planned)


@mcp.tool()
def search(query: str, limit: int = 10, include_planned: bool = False) -> str:
    """Keyword search over brick titles, bodies and tags (use English keywords). Returns ids and snippets.

    include_planned: also return planned bricks (features not built yet).
    """
    return _safe(store().search, query, limit=limit, include_planned=include_planned)


@mcp.tool()
def get_brick(id: str) -> str:
    """Read one brick in full, with its incoming and outgoing edges."""
    return _safe(store().get_brick, id)


@mcp.tool()
def add_brick(
    title: str | None = None,
    body: str | None = None,
    id: str | None = None,
    kind: str | None = None,
    tags: list[str] | None = None,
    source: str | list[str] | None = None,
    builds_on: list[str] | None = None,
    part_of: list[str] | None = None,
    status: str | None = None,
) -> str:
    """Create a brick, or update an existing one (pass its id; only given fields change).

    One idea per brick, body ideally under ~1000 characters, in terse English.
    kind: concept | api | decision | rule | howto | example | fact | doc
    source: where this comes from: one reference or a list. "src/auth.py" (whole file),
            "docs/rules.md#heading" (one section), "src/sim.cs#MaxDepth" (lines naming a
            symbol), or a URL. Local ones are fingerprinted, so a later change marks the
            brick as possibly stale. Prefer a section or symbol over a big file, and list
            every file whose change would make the brick wrong. Folders are not tracked:
            if the reply has `untracked_sources`, fix those references.
    builds_on: ids of prerequisite bricks. part_of: ids of bricks this is a component of.
    status: built (default) | planned (a milestone or design not built yet; hidden
            from search and get_context unless asked for).
    """
    return _safe(store().upsert_brick, title, body, id=id, kind=kind, tags=tags,
                 source=source, builds_on=builds_on, part_of=part_of, status=status)


@mcp.tool()
def link(src: str, dst: str, type: str = "builds_on", note: str = "") -> str:
    """Connect two bricks: src --type--> dst.

    builds_on: src needs dst first | part_of: src is a component of dst |
    example_of | supersedes: src replaces dst | contradicts | related
    """
    return _safe(store().link, src, dst, type, note)


@mcp.tool()
def unlink(src: str, dst: str, type: str | None = None) -> str:
    """Remove the edge(s) from src to dst (all types if type is omitted)."""
    return _safe(store().unlink, src, dst, type)


@mcp.tool()
def impact(id: str, depth: int = 5) -> str:
    """List bricks that build on this one, directly or indirectly: what to re-check if it changes."""
    return _safe(store().impact, id, depth=depth)


@mcp.tool()
def overview() -> str:
    """Size of the graph, kinds, edge counts, main foundation bricks and top tags."""
    return _safe(store().overview)


@mcp.tool()
def list_bricks(kind: str | None = None, tag: str | None = None, limit: int = 50,
                status: str | None = None) -> str:
    """List brick ids and titles, optionally filtered by kind, tag or status (built | planned)."""
    return _safe(store().list_bricks, kind=kind, tag=tag, limit=limit, status=status)


@mcp.tool()
def check_stale() -> str:
    """List bricks whose source file changed or disappeared since the brick was written."""
    return _safe(store().check_stale)


@mcp.tool()
def delete_brick(id: str) -> str:
    """Delete a brick and its edges. Reports bricks that built on it."""
    return _safe(store().delete_brick, id)


@mcp.tool()
def usage_stats(days: int | None = None) -> str:
    """How the graph has really been used: calls and answer sizes per tool, the bricks
    served most and never, and queries that found nothing (gaps worth filling).

    days: only the last N days (default: everything logged).
    """
    return _safe(store().usage_stats, days=days)


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "init":
        from .init import main as init_main
        sys.exit(init_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("check", "export"):
        from .commands import main as command_main
        sys.exit(command_main(sys.argv[1:]))
    mcp.run()


if __name__ == "__main__":
    main()
