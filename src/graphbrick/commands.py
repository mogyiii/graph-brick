"""`graphbrick export` and `graphbrick check`.

  graphbrick export [--db PATH] [--root PATH]
      Write every brick of the database as a file in .graphbrick/bricks/ (next to the
      database). From then on the files are the graph, kept in git; the database is a local
      index that follows them.

  graphbrick check [--db PATH] [--root PATH]
      After a merge: files that cannot be read (conflict markers...), links to bricks that
      do not exist, cycles in builds_on / part_of, likely duplicates, outdated sources.
      Exit code 1 if there are errors (not for duplicates or outdated sources), for CI.

--db and --root default to GRAPHBRICK_DB / GRAPHBRICK_ROOT, then .graphbrick/graphbrick.db
and the current folder.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .store import BrickStore


def _open(a: argparse.Namespace) -> BrickStore:
    root = Path(a.root or os.environ.get("GRAPHBRICK_ROOT") or ".").resolve()
    db = Path(a.db or os.environ.get("GRAPHBRICK_DB") or root / ".graphbrick" / "graphbrick.db")
    if not db.is_absolute():
        db = root / db
    return BrickStore(db, root=root)


def export(a: argparse.Namespace) -> int:
    store = _open(a)
    try:
        store.bricks_dir.mkdir(parents=True, exist_ok=True)
        store.sync()
        n = store.conn.execute("SELECT count(*) FROM bricks").fetchone()[0]
        print(f"{n} bricks in {store.bricks_dir}")
        gitignore = store.bricks_dir.parent / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text("# local index and usage log; the bricks/ folder is the graph\n"
                                 "*.db\n*.db-wal\n*.db-shm\n", encoding="utf-8")
            print(f"wrote {gitignore} (keeps the database out of git)")
        print("Commit the bricks/ folder. If .graphbrick/ is in the project's .gitignore, "
              "remove that line (the .graphbrick/.gitignore keeps the database out).")
    finally:
        store.close()
    return 0


def check(a: argparse.Namespace) -> int:
    store = _open(a)
    try:
        if not store.files_on():
            print(f"No brick files ({store.bricks_dir}); run `graphbrick export` first.")
            return 0
        result = store.check()
    finally:
        store.close()
    for title, key in (("Errors", "errors"), ("Possible duplicates", "possible_duplicates")):
        if result[key]:
            print(f"{title}:")
            print("\n".join(f"  {x}" for x in result[key]))
    if result["stale"]:
        print("Outdated sources:")
        print("\n".join(f"  {s['id']} ({s['source']}: {s['reason']})" for s in result["stale"]))
    if not any(result.values()):
        print("OK")
    return 1 if result["errors"] else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="graphbrick", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name, fn in (("export", export), ("check", check)):
        p = sub.add_parser(name)
        p.add_argument("--db")
        p.add_argument("--root")
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
