"""Claude Code hook: at session start, tell Claude which bricks may be out of date.

A brick whose `source` file changed (or vanished) since it was written may describe old
behaviour. This hook lists them as extra context for the session, so Claude re-checks them
against the source and fixes or re-confirms them while it works.

Register as a SessionStart hook:
  uv --directory /path/to/graphbrick run graphbrick-stale --db .graphbrick/graphbrick.db --root .

It never blocks a session: on any error it prints nothing and exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .store import BrickStore

MAX_LISTED = 20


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


def session_start(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="List stale graphbrick bricks as SessionStart context.")
    ap.add_argument("--db", default=os.environ.get("GRAPHBRICK_DB"))
    ap.add_argument("--root", default=os.environ.get("GRAPHBRICK_ROOT"))
    a = ap.parse_args(argv)
    if os.environ.get("GRAPHBRICK_OFF"):  # a session run without the graph (experiments)
        return 0
    try:
        # a fresh clone has the brick files but no database yet: the store builds it from them
        if not a.db or not (Path(a.db).is_file() or (Path(a.db).parent / "bricks").is_dir()):
            return 0
        store = BrickStore(a.db, root=a.root or Path(a.db).parent)
        try:
            errors = store.check()["errors"] if store.files_on() else []
            stale = store.check_stale()
        finally:
            store.close()
        parts = ([errors_message(errors)] if errors else []) + ([stale_message(stale)] if stale else [])
        if parts:
            out = {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                          "additionalContext": "\n\n".join(parts)}}
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
    except Exception:  # a broken graph must never break the session
        return 0
    return 0


def main() -> None:
    sys.exit(session_start())


if __name__ == "__main__":
    main()
