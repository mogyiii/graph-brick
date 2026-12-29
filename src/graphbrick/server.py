"""MCP server exposing a BrickStore.

Config (environment variables; --db and --root override the first two):
  GRAPHBRICK_DB    path of the SQLite file   (default: ./graphbrick.db)
  GRAPHBRICK_ROOT  folder that relative `source` paths are resolved against
                   (default: the folder of the database file)
  GRAPHBRICK_LOG   set to 0 to stop recording tool calls in the usage_log table
                   (default: on; see the usage_stats tool)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import globalwall
from .store import (BRICK_KINDS, EDGE_TYPES, MIN_CONTEXT_CHARS, STATUSES, WEAK_MATCH, BrickError,
                    BrickStore, norm_source, split_sources)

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
- There may also be a GLOBAL wall: knowledge that belongs to no single project
  (technology gotchas, tool behaviour, the user's working rules). get_context
  and search read it too; its bricks have ids like "global:ef-core-migrations".
  Save such general knowledge with add_brick(scope="global"): no project names,
  paths or files in it (it is refused otherwise), sources only URLs.
  A project brick that turns out to hold for any project: promote(id, ...)
  with the project-specific parts rewritten.
- Plans (milestones, designs not built yet) go in bricks with status="planned".
  They are hidden from search and get_context unless include_planned=true, so
  they are never mistaken for existing code. When the feature is built, rewrite
  the brick to match what was built and set status="built".

Edge types: {", ".join(EDGE_TYPES)}. Brick kinds: {", ".join(BRICK_KINDS)}.
Statuses: {", ".join(STATUSES)}.
"""

mcp = MCPServer("graphbrick", instructions=INSTRUCTIONS)
_store: BrickStore | None = None
_global: BrickStore | None = None
GLOBAL_SHARE = 0.35  # of get_context's budget kept for the global wall when it matches well
READ_TOOLS = {"get_context", "search", "get_brick", "overview", "list_bricks", "check_stale", "impact"}
REPEAT_WINDOW = 600  # seconds in which the same call with the same answer counts as a repeat
MAX_TITLES_CHARS = 2000  # of brick titles listed when nothing was found
_recent: dict[tuple[str, str], tuple[float, int, int]] = {}  # call -> (time, hash of the answer, times asked)


def store() -> BrickStore:
    global _store
    if _store is None:
        db = Path(os.environ.get("GRAPHBRICK_DB") or "graphbrick.db").expanduser().resolve()
        root = os.environ.get("GRAPHBRICK_ROOT") or db.parent
        try:
            db.parent.mkdir(parents=True, exist_ok=True)
            _store = BrickStore(db, root=root)
        except (OSError, sqlite3.Error) as e:
            hint = "" if os.environ.get("GRAPHBRICK_DB") else (
                " No database was configured, so the folder the server started in was used:"
                " start it with --db <file> --root <project folder>, or set GRAPHBRICK_DB and GRAPHBRICK_ROOT.")
            raise BrickError(f"Cannot open the database {db}: {e}.{hint}") from e
    try:
        _store.sync()  # pick up brick files changed by a git pull since the last call
    except OSError:
        pass
    return _store


def global_store() -> BrickStore | None:
    """The global wall, if this machine has one (graphbrick init --global)."""
    global _global
    if _global is None:
        if not globalwall.is_on():
            return None
        _global = globalwall.open_store()
    try:
        _global.sync()
    except OSError:
        pass
    return _global


def _route(brick_id: str) -> tuple[BrickStore, str]:
    """'global:x' -> (global wall, 'x'); anything else -> (project, id)."""
    if brick_id is None:
        raise BrickError("brick_id is required (got None).")
    if brick_id.startswith(globalwall.PREFIX):
        g = global_store()
        if g is None:
            raise BrickError("There is no global wall on this machine (graphbrick init --global).")
        return g, brick_id[len(globalwall.PREFIX):]
    return store(), brick_id


def _scoped(scope: str) -> BrickStore:
    if scope == "global":
        g = global_store()
        if g is None:
            raise BrickError("There is no global wall on this machine (graphbrick init --global).")
        return g
    if scope != "project":
        raise BrickError("scope is 'project' or 'global'.")
    return store()


def _prefixed(result, prefix: str = globalwall.PREFIX):
    """Mark the ids in a global-wall result."""
    if isinstance(result, list):
        return [_prefixed(x, prefix) for x in result]
    if isinstance(result, dict):
        out = dict(result)
        for k in ("id", "deleted"):
            if isinstance(out.get(k), str):
                out[k] = prefix + out[k]
        for k in ("similar", "out_edges", "in_edges", "orphaned_dependents"):
            if k in out:
                out[k] = _prefixed(out[k], prefix)
        if isinstance(out.get("linked"), str):
            out["linked"] = " ".join(prefix + w if i in (0, 2) else w
                                     for i, w in enumerate(out["linked"].split(" ")))
        return out
    if isinstance(result, str):
        return prefix + result
    return result


def _call(brick_id: str, fn_name: str, *args, **kwargs):
    st, local = _route(brick_id)
    result = getattr(st, fn_name)(local, *args, **kwargs)
    return _prefixed(result) if st is not store() else result


def _context(topic: str, depth: int, max_chars: int, include_related: bool, include_planned: bool) -> str:
    """Project context first; the global wall gets the rest of the budget when it matches well."""
    p = store()
    g = global_store()
    if topic is None:
        raise BrickError("topic is required (got None).")
    if topic.startswith(globalwall.PREFIX):
        if g is None:
            raise BrickError("There is no global wall on this machine (graphbrick init --global).")
        return g.get_context(topic[len(globalwall.PREFIX):], depth=depth, max_chars=max_chars,
                             include_related=include_related, include_planned=include_planned,
                             id_prefix=globalwall.PREFIX)
    g_strong = False
    if g is not None and g.conn.execute("SELECT 1 FROM bricks LIMIT 1").fetchone():
        g.resolve(topic, include_planned=include_planned)
        g_strong = g.match_strength is not None and g.match_strength >= WEAK_MATCH
    budget = int(max_chars * (1 - GLOBAL_SHARE)) if g_strong else max_chars
    out = p.get_context(topic, depth=depth, max_chars=budget, include_related=include_related,
                        include_planned=include_planned, warn_weak=not g_strong)
    if not g_strong:
        return _nothing_found(topic, include_planned) if out.startswith("Nothing found") else out
    project_ids = p.last_ids
    if out.startswith("Nothing found"):
        out = f"# Context for: {topic}\nNothing in this project's graph."
    room = max_chars - len(out) - 2
    if room >= MIN_CONTEXT_CHARS:
        heading = "# General knowledge (global wall, not specific to this project)"
        out += "\n\n" + g.get_context(topic, depth=depth, max_chars=room, include_related=include_related,
                                       include_planned=include_planned, id_prefix=globalwall.PREFIX,
                                       heading=heading, warn_weak=False)
    p.last_ids = project_ids
    return out


def _nothing_found(query: str, include_planned: bool) -> str:
    """What to do next, instead of an empty answer: small models send the same query again on "[]"."""
    st = store()
    bricks = st.list_bricks(limit=100_000)
    if not bricks:
        return f"Nothing found for '{query}': this project's graph is empty. Read the code or the docs instead."
    out = [f"Nothing found for '{query}'. The same query will find nothing again. Search matches words, not "
           "meaning, and bricks are in English: use other ENGLISH keywords, or read a brick below with "
           "get_brick(id). If none fits, the graph does not hold the answer: look in the code."]
    ids = [] if include_planned else [h["id"] for h in st.search(query, limit=5, include_planned=True)]
    if ids:
        out.append(f"Planned bricks (not built yet) do match: {', '.join(ids)}. "
                   "Read them with get_brick, or pass include_planned=true.")
    used = 0
    for i, b in enumerate(bricks):
        line = f"- {b['id']}: {b['title']}" + (f" [{b['status']}]" if b["status"] != "built" else "")
        if used + len(line) > MAX_TITLES_CHARS:
            out.append(f"- ... and {len(bricks) - i} more (list_bricks shows them)")
            break
        out.append(line)
        used += len(line) + 1
    st.last_ids = []  # nothing was served: the log counts this as an empty answer
    return "\n".join(out)


def _repeat_note(tool: str, args: dict, text: str) -> str:
    """A line for the top of the answer if this very call just gave this very answer, else "".

    The answer itself still follows: the first one may have dropped out of the model's context."""
    if tool not in READ_TOOLS:
        return ""
    now = time.monotonic()
    for k in [k for k, v in _recent.items() if now - v[0] > REPEAT_WINDOW]:
        _recent.pop(k, None)
    plain = {k: v.strip().lower() if isinstance(v, str) else v for k, v in args.items() if not callable(v)}
    key = (tool, json.dumps(plain, sort_keys=True, default=str))
    before = _recent.get(key)
    times = before[2] + 1 if before and before[1] == hash(text) else 1
    _recent[key] = (now, hash(text), times)
    if times == 1:
        return ""
    return (f"REPEATED CALL: you have now made this {tool} call {times} times, the last one "
            f"{round(now - before[0])} s ago, and the answer has not changed. Do not send it again: work with the "
            "answer below, or ask something else.\n\n")


def _search(query: str, limit: int, include_planned: bool) -> list[dict] | str:
    if query is None:
        raise BrickError("query is required (got None).")
    hits = [dict(h, wall="project") for h in store().search(query, limit=limit, include_planned=include_planned)]
    g = global_store()
    if g is not None:
        hits += [dict(_prefixed(h), wall="global") for h in g.search(query, limit=limit,
                                                                     include_planned=include_planned)]
        hits.sort(key=lambda h: -h["strength"])
    return hits[:limit] or _nothing_found(query, include_planned)


def _ok(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1)


def _logging_on() -> bool:
    return os.environ.get("GRAPHBRICK_LOG", "1").lower() not in ("0", "false", "no", "off")


def _safe(fn, *args, **kwargs) -> str:
    """Run a store call for the tool that called this; turn errors into text; log the call."""
    caller = sys._getframe(1)
    tool, tool_args = caller.f_code.co_name, dict(caller.f_locals)
    try:
        st = store()
    except BrickError as e:  # nowhere to log it either
        return f"Error: {e}"
    st.last_ids = None
    try:
        result = fn(*args, **kwargs)
        text = result if isinstance(result, str) else _ok(result)
    except BrickError as e:
        text = f"Error: {e}"
    except sqlite3.Error as e:  # e.g. locked by another process; the SDK would hide the reason
        text = f"Error: database error: {e} (project database: {st.db_path})."
    note = _repeat_note(tool, tool_args, text)
    if _logging_on() and tool != "usage_stats":
        try:
            st.log_usage(tool, tool_args, text, st.last_ids)
        except Exception:  # the log must never break a tool
            pass
    return note + text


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
    return _safe(_context, topic, depth, max_chars, include_related, include_planned)


@mcp.tool()
def search(query: str, limit: int = 10, include_planned: bool = False) -> str:
    """Keyword search over brick titles, bodies and tags (use English keywords). Returns ids and snippets.

    include_planned: also return planned bricks (features not built yet).
    """
    return _safe(_search, query, limit, include_planned)


@mcp.tool()
def get_brick(id: str) -> str:
    """Read one brick in full, with its incoming and outgoing edges ("global:x" for the global wall)."""
    return _safe(_call, id, "get_brick")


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
    scope: str = "project",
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
            from search and get_context unless asked for) | shelved (work on a branch that
            was not merged; normally written by `graphbrick shelve`).
    scope: project (default) | global: general knowledge useful in any project (no
           project names, paths or files; sources only URLs). An id "global:x" also
           means the global wall.
    """
    if id and id.startswith(globalwall.PREFIX):
        scope, id = "global", id[len(globalwall.PREFIX):]
    strip = lambda ids: [i[len(globalwall.PREFIX):] if i.startswith(globalwall.PREFIX) else i for i in ids or []]

    def run():
        st = _scoped(scope)
        if scope == "global":
            result = st.upsert_brick(title, body, id=id, kind=kind, tags=tags, source=source,
                                     builds_on=strip(builds_on) or None, part_of=strip(part_of) or None,
                                     status=status)
            return _prefixed(result)
        for ref in [*(builds_on or []), *(part_of or [])]:
            if ref.startswith(globalwall.PREFIX):
                raise BrickError("Links from a project brick to the global wall come in a later version; "
                                 "mention the global brick in the body for now.")
        return st.upsert_brick(title, body, id=id, kind=kind, tags=tags, source=source,
                               builds_on=builds_on, part_of=part_of, status=status)
    return _safe(run)


@mcp.tool()
def link(src: str, dst: str, type: str = "builds_on", note: str = "") -> str:
    """Connect two bricks: src --type--> dst.

    builds_on: src needs dst first | part_of: src is a component of dst |
    example_of | supersedes: src replaces dst | contradicts | related
    """
    def run():
        (s1, a), (s2, b) = _route(src), _route(dst)
        if s1 is not s2:
            raise BrickError("Both bricks must be in the same wall (project or global) for now.")
        result = s1.link(a, b, type, note)
        return _prefixed(result) if s1 is not store() else result
    return _safe(run)


@mcp.tool()
def unlink(src: str, dst: str, type: str | None = None) -> str:
    """Remove the edge(s) from src to dst (all types if type is omitted)."""
    def run():
        (s1, a), (s2, b) = _route(src), _route(dst)
        if s1 is not s2:
            raise BrickError("Both bricks must be in the same wall (project or global).")
        return s1.unlink(a, b, type)
    return _safe(run)


@mcp.tool()
def impact(id: str, depth: int = 5) -> str:
    """List bricks that build on this one, directly or indirectly: what to re-check if it changes."""
    return _safe(_call, id, "impact", depth=depth)


@mcp.tool()
def overview(scope: str = "project") -> str:
    """Size of the graph, kinds, edge counts, main foundation bricks and top tags.

    scope: project (default) | global (the global wall, if there is one).
    """
    def run():
        result = _scoped(scope).overview()
        if scope == "project" and global_store() is not None:
            result = dict(result, global_wall=global_store().conn.execute("SELECT count(*) FROM bricks").fetchone()[0])
        return result
    return _safe(run)


@mcp.tool()
def list_bricks(kind: str | None = None, tag: str | None = None, limit: int = 50,
                status: str | None = None, scope: str = "project") -> str:
    """List brick ids and titles, optionally filtered by kind, tag or status (built | planned).

    scope: project (default) | global.
    """
    def run():
        result = _scoped(scope).list_bricks(kind=kind, tag=tag, limit=limit, status=status)
        return _prefixed(result) if scope == "global" else result
    return _safe(run)


@mcp.tool()
def check_stale() -> str:
    """List bricks whose source file changed or disappeared since the brick was written."""
    return _safe(lambda: store().check_stale())


@mcp.tool()
def promote(
    id: str,
    title: str | None = None,
    body: str | None = None,
    tags: list[str] | None = None,
    source: str | list[str] | None = None,
    new_id: str | None = None,
    remove_from_project: bool = False,
) -> str:
    """Copy a project brick into the global wall: knowledge that holds in any project.

    Rewrite what is project-specific: give title / body / tags without project names, paths
    or files (the global wall refuses them). Sources: only URLs carry over; give new ones
    (docs, issues) in `source`. new_id: the global id, if the project id is project-specific.
    remove_from_project: delete the project brick afterwards (refused while other project
    bricks build on it: keep it then, it may say what is specific to this project).
    """
    def run():
        g = _scoped("global")
        p = store()
        row = p._require(id)
        sources = source if source is not None else [
            s for s in split_sources(row["source"]) if re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I)]
        dropped = [s for s in split_sources(row["source"]) if s not in split_sources(norm_source(sources))]
        gid = new_id[len(globalwall.PREFIX):] if new_id and new_id.startswith(globalwall.PREFIX) else (new_id or id)
        if g.conn.execute("SELECT 1 FROM bricks WHERE id=?", (gid,)).fetchone():
            raise BrickError(f"global:{gid} exists already; update it with add_brick(id='global:{gid}') "
                             "or pick another new_id.")
        dependents = [r[0] for r in p.conn.execute("SELECT DISTINCT src FROM edges WHERE dst=?", (id,))]
        if remove_from_project and dependents:
            raise BrickError(f"Not removed: {', '.join(dependents)} link to it. Promote without "
                             "remove_from_project, and keep the project brick for what is specific here.")
        out = g.upsert_brick(title or row["title"], body if body is not None else row["body"], id=gid,
                             kind=row["kind"], tags=tags if tags is not None else row["tags"],
                             source=sources or None, status=row["status"])
        out = _prefixed(out)
        if dropped:
            out["dropped_sources"] = dropped
        if remove_from_project:
            p.delete_brick(id)
            out["removed_from_project"] = id
        return out
    return _safe(run)


@mcp.tool()
def delete_brick(id: str) -> str:
    """Delete a brick and its edges. Reports bricks that built on it ("global:x" for the global wall)."""
    return _safe(_call, id, "delete_brick")


@mcp.tool()
def usage_stats(days: int | None = None) -> str:
    """How the graph has really been used: calls and answer sizes per tool, the bricks
    served most and never, and queries that found nothing (gaps worth filling).

    days: only the last N days (default: everything logged).
    """
    return _safe(lambda: store().usage_stats(days=days))


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "init":
        from .init import main as init_main
        sys.exit(init_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("check", "export", "upgrade"):
        from .commands import main as command_main
        sys.exit(command_main(sys.argv[1:]))
    if len(sys.argv) > 1 and sys.argv[1] == "shelve":
        from .branches import main as shelve_main
        sys.exit(shelve_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "review":
        from .review import main as review_main
        sys.exit(review_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "audit":
        from .audit import main as audit_main
        sys.exit(audit_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "measure":
        from .measure import main as measure_main
        sys.exit(measure_main(sys.argv[2:]))
    # Unknown arguments stop the start: ignoring them hid a missing database until the first call.
    ap = argparse.ArgumentParser(prog="graphbrick", allow_abbrev=False, description=(
        "Run the MCP server (stdio). Other commands: init, check, review, audit, upgrade, export, shelve, "
        "measure."))
    ap.add_argument("--db", help="path of the SQLite file (default: GRAPHBRICK_DB, then ./graphbrick.db)")
    ap.add_argument("--root", help="folder that relative source paths are resolved against "
                                   "(default: GRAPHBRICK_ROOT, then the folder of the database)")
    a = ap.parse_args()
    if a.db:
        os.environ["GRAPHBRICK_DB"] = a.db
    if a.root:
        os.environ["GRAPHBRICK_ROOT"] = a.root
    mcp.run()


if __name__ == "__main__":
    main()
