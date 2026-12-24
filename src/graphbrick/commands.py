"""`graphbrick export`, `graphbrick check` and `graphbrick upgrade`.

  graphbrick export [--db PATH] [--root PATH]
      Write every brick of the database as a file in .graphbrick/bricks/ (next to the
      database). From then on the files are the graph, kept in git; the database is a local
      index that follows them.

  graphbrick check [--db PATH] [--root PATH]
      After a merge: files that cannot be read (conflict markers...), links to bricks that
      do not exist, cycles in builds_on / part_of, likely duplicates, outdated sources.
      Exit code 1 if there are errors (not for duplicates or outdated sources), for CI.

  graphbrick upgrade [--db PATH] [--root PATH] [--dry-run]
      Symbol sources (src/a.cs#Name) saved before graphbrick covered a symbol's whole
      definition notice only changes of the lines naming it. Gives them the new fingerprint,
      but only where git shows that the definition is the same as when the brick was last
      committed; the others are listed, because the brick may have become wrong unnoticed.

--db and --root default to GRAPHBRICK_DB / GRAPHBRICK_ROOT, then .graphbrick/graphbrick.db
and the current folder.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .store import BrickStore, fingerprint, split_anchor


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
        old_kind = len(store.lines_only_symbols())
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
    if old_kind:
        print(f"{old_kind} symbol source(s) do not cover the symbol's definition yet: run `graphbrick upgrade`.")
    return 1 if result["errors"] else 0


def _same_since_saved(root: Path, brick_id: str, source: str) -> bool | None:
    """Is the symbol's definition the same as in the commit that last changed the brick's file?
    None if git cannot tell (not committed yet, a source outside the project)."""
    from .branches import BRICKS_PATH, GitError, git  # it imports this module
    path, anchor = split_anchor(source)
    if Path(path).is_absolute():
        try:
            path = Path(path).relative_to(root).as_posix()
        except ValueError:
            return None
    try:
        commit = git(root, "log", "-1", "--format=%H", "--", f"{BRICKS_PATH}{brick_id}.md").strip()
        if not commit:
            return None
        then = git(root, "show", f"{commit}:./{path}").encode("utf-8")
        return fingerprint(then, path, anchor)[0] == fingerprint((root / path).read_bytes(), path, anchor)[0]
    except (GitError, OSError):
        return None


def upgrade(a: argparse.Namespace) -> int:
    store = _open(a)
    try:
        store.sync()
        done, changed, unknown = 0, [], []
        for brick_id, source in store.lines_only_symbols():
            same = _same_since_saved(store.root, brick_id, source)
            if same:
                done += 1
                if not a.dry_run:
                    store.refresh_source(brick_id, source)
            else:
                (unknown if same is None else changed).append(f"  {brick_id} ({source})")
    finally:
        store.close()
    print(f"{done} symbol source(s) {'can be' if a.dry_run else 'were'} upgraded"
          + (" (commit .graphbrick/bricks/)." if done and not a.dry_run else "."))
    if changed:
        print("The definition changed after the brick was saved; check the brick, then save it again:")
        print("\n".join(changed))
    if unknown:
        print("Not in git, so not compared; check the brick, then save it again:")
        print("\n".join(unknown))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="graphbrick", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name, fn in (("export", export), ("check", check), ("upgrade", upgrade)):
        p = sub.add_parser(name)
        p.add_argument("--db")
        p.add_argument("--root")
        if name == "upgrade":
            p.add_argument("--dry-run", action="store_true", help="only say what would be done")
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
