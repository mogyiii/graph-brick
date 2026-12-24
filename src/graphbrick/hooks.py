"""Claude Code hook: at session start, show Claude what the graph holds and what may be out of date.

The catalog lists every brick by id and title. Claude rarely calls the graph on its own, and a
keyword search cannot do it for Claude: prompts are often in another language than the bricks.
From the catalog Claude can pick the bricks that touch the task by meaning and read them.

A brick whose `source` file changed (or vanished) since it was written may describe old
behaviour. This hook lists them too, so Claude re-checks them against the source and fixes
or re-confirms them while it works.

Register as a SessionStart hook:
  uv --directory /path/to/graphbrick run --no-sync python -m graphbrick.hooks --db .graphbrick/graphbrick.db --root .

It never blocks a session: on any error it prints nothing and exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import globalwall
from .branches import unmerged, unmerged_message
from .store import BrickStore

MAX_LISTED = 20
MAX_CATALOG_CHARS = 10000  # about 2.5k tokens: the whole catalog of a graph of ~120 bricks


def catalog_message(bricks: list[dict], general: list[dict] = ()) -> str:
    """Every brick as `- id: title`, project first, then the global wall, within MAX_CATALOG_CHARS."""
    lines = [f"- {b['id']}: {b['title']}" + (f" [{b['status']}]" if b["status"] != "built" else "")
             for b in bricks]
    if general:
        lines.append("General knowledge (global wall, not specific to this project):")
        lines += [f"- {globalwall.PREFIX}{b['id']}: {b['title']}" for b in general]
    head = (
        f"graphbrick: this project's knowledge graph holds {len(bricks)} brick(s): the decisions, rules "
        "and pitfalls that the code does not show. Before you start a task, find the bricks below "
        "that it touches (titles are in English: match them by meaning, whatever language the task "
        "is in) and read them with get_brick, or get_context(<id>) for a brick with its "
        "foundations. Do this before reading code; skip it for a task the list does not touch. "
        "Do not mention this list to the user.\n"
    )
    out, used = [], len(head)
    for i, line in enumerate(lines):
        if used + len(line) + 1 > MAX_CATALOG_CHARS:
            out.append(f"- ... and {len(lines) - i} more (list_bricks or search shows them)")
            break
        out.append(line)
        used += len(line) + 1
    return head + "\n".join(out)


def stale_message(stale: list[dict]) -> str:
    lines = [f"- {s['id']} ({s['source']}: {s['reason']})" for s in stale[:MAX_LISTED]]
    if len(stale) > MAX_LISTED:
        lines.append(f"- ... and {len(stale) - MAX_LISTED} more (graphbrick check_stale lists all)")
    return (
        f"graphbrick: {len(stale)} brick(s) may be out of date, their source changed since they were written:\n"
        + "\n".join(lines)
        + "\nWhen a task touches one of these, or when there is a quiet moment, compare the brick with its "
          "source (get_brick, then read the source). If the brick is wrong, fix it with add_brick (same id). "
          "If it is still right, re-confirm it with add_brick(id=..., source=<same source>): that records "
          "the current version of the file. Do not mention this list to the user unless it matters for the task."
    )


def errors_message(errors: list[str]) -> str:
    return (
        "graphbrick: the brick files (.graphbrick/bricks/, kept in git) have problems, probably "
        "from a merge:\n" + "\n".join(f"- {e}" for e in errors[:MAX_LISTED])
        + "\nFix them when there is a quiet moment: resolve conflict markers in the file, "
          "re-point or remove links to missing bricks (unlink / add_brick), break cycles. "
          "Do not mention this to the user unless it matters for the task."
    )


def _env_on(name: str) -> bool:
    return os.environ.get(name, "1").lower() not in ("0", "false", "no", "off")


def _branches(root) -> str:
    """The unmerged-branches message, or nothing (no git, no main branch, nothing unmerged)."""
    try:
        base, found = unmerged(root)
    except Exception:
        return ""
    return unmerged_message(base, found) if found else ""


def _all_bricks(store: BrickStore) -> list[dict]:
    return [dict(r) for r in store.conn.execute("SELECT id, title, status FROM bricks ORDER BY id")]


def _global_bricks() -> list[dict]:
    """The global wall's bricks, or none: a broken global wall must not hide the project's catalog."""
    try:
        if not globalwall.is_on():
            return []
        g = globalwall.open_store()
        try:
            return [b for b in _all_bricks(g) if b["status"] != "planned"]
        finally:
            g.close()
    except Exception:
        return []


def session_start(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="List stale graphbrick bricks as SessionStart context.")
    ap.add_argument("--db", default=os.environ.get("GRAPHBRICK_DB"))
    ap.add_argument("--root", default=os.environ.get("GRAPHBRICK_ROOT"))
    ap.add_argument("--no-catalog", action="store_true", help="leave out the list of bricks")
    ap.add_argument("--no-branches", action="store_true", help="leave out the unmerged branches")
    a = ap.parse_args(argv)
    if os.environ.get("GRAPHBRICK_OFF"):  # a session run without the graph (experiments)
        return 0
    catalog_on = not a.no_catalog and _env_on("GRAPHBRICK_CATALOG")
    branches_on = not a.no_branches and _env_on("GRAPHBRICK_BRANCHES")
    try:
        # a fresh clone has the brick files but no database yet: the store builds it from them
        if not a.db or not (Path(a.db).is_file() or (Path(a.db).parent / "bricks").is_dir()):
            return 0
        store = BrickStore(a.db, root=a.root or Path(a.db).parent)
        try:
            errors = store.check()["errors"] if store.files_on() else []
            stale = store.check_stale()
            bricks = _all_bricks(store) if catalog_on else []
        finally:
            store.close()
        general = _global_bricks() if bricks else []
        branches = _branches(a.root or Path(a.db).parent) if branches_on else ""
        parts = ([catalog_message(bricks, general)] if bricks else []) + ([branches] if branches else []) \
            + ([errors_message(errors)] if errors else []) + ([stale_message(stale)] if stale else [])
        if parts:
            out = {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                          "additionalContext": "\n\n".join(parts)}}
            # ASCII JSON: a Windows console encoding cannot fail on a Hungarian commit subject
            sys.stdout.write(json.dumps(out))
    except Exception:  # a broken graph must never break the session
        return 0
    return 0


def main() -> None:
    sys.exit(session_start())


if __name__ == "__main__":
    main()
