"""Work that is not in the main branch: list it, and shelve a branch so it stays findable.

  graphbrick shelve BRANCH [--why TEXT] [--id ID] [--title TEXT] [--delete] [--db PATH] [--root PATH]
      Record an unmerged branch as a `shelved` brick on the current branch (normally main):
      what its commits did, which files they touched, the bricks written on it, and why it was
      not merged. The branch is kept at the tag archive/<branch>, so it can be deleted without
      losing the work (--delete removes a local branch). Commit the brick and push the tag.

The SessionStart hook lists unmerged branches (unmerged_message), so a new task that one of them
already covers does not start from scratch.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from .commands import _open
from .files import BrickFileError, parse
from .store import EDGE_TYPES, slugify

MAX_BRANCHES = 15
MAX_COMMITS = 30
MAX_FILES = 40
MAX_BRICK_CHARS = 700
BRICKS_PATH = ".graphbrick/bricks/"


class GitError(RuntimeError):
    pass


def git(root: Path | str, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise GitError((r.stderr or r.stdout).strip() or f"git {' '.join(args)} failed")
    return r.stdout


def _ok(root, *args) -> bool:
    try:
        git(root, *args)
        return True
    except GitError:
        return False


def main_branch(root: Path | str) -> str:
    """The branch work is merged into: origin's default, else a local main or master."""
    try:
        name = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip()  # origin/main
        local = name.split("/", 1)[1]
        return local if _ok(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{local}") else name
    except GitError:
        pass
    for name in ("main", "master"):
        if _ok(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
            return name
    raise GitError("no main branch (main, master or origin/HEAD)")


def unmerged(root: Path | str) -> tuple[str, list[dict]]:
    """(main branch, branches with commits not in it), newest first.

    A remote branch is left out when a local branch of the same name is listed, and so is the
    branch checked out now: that is the work in progress, not forgotten work.
    """
    base = main_branch(root)
    current = git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    out = git(root, "for-each-ref", "--sort=-committerdate", f"--no-merged={base}",
              "--format=%(refname)%09%(refname:short)%09%(committerdate:short)%09%(subject)",
              "refs/heads", "refs/remotes")
    rows = [line.split("\t", 3) for line in out.splitlines() if line.count("\t") >= 3]
    local = {short for ref, short, _, _ in rows if ref.startswith("refs/heads/")}
    branches = []
    for ref, short, date, subject in rows:
        if ref.endswith("/HEAD") or short == current:
            continue
        if ref.startswith("refs/remotes/") and "/" in short:
            name = short.split("/", 1)[1]
            if name in local or name == current or name == base:
                continue
        branches.append({"branch": short, "date": date, "subject": subject})
    return base, branches


def unmerged_message(base: str, branches: list[dict]) -> str:
    lines = [f"- {b['branch']} ({b['date']}): {b['subject']}" for b in branches[:MAX_BRANCHES]]
    if len(branches) > MAX_BRANCHES:
        lines.append(f"- ... and {len(branches) - MAX_BRANCHES} more (git branch -a --no-merged {base})")
    return (
        f"graphbrick: {len(branches)} branch(es) hold work that is not in {base}, newest first:\n"
        + "\n".join(lines)
        + f"\nIf a task looks like one of these, look at that branch first (git log {base}..<branch>, "
          f"git diff {base}...<branch>) instead of starting from scratch. When the user drops a branch, "
          "offer to record it with `graphbrick shelve <branch> --why \"...\"`: the work stays findable "
          "after the branch is deleted. Do not mention this list to the user unless it matters for the task."
    )


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " [...]"


def _branch_bricks(root: Path, base_commit: str, branch: str) -> list[str]:
    """Bricks added or changed on the branch, as 'id: title' and a cut body."""
    out = git(root, "diff", "--name-status", "--no-renames", base_commit, branch, "--", BRICKS_PATH)
    found = []
    for line in out.splitlines():
        status, _, path = line.partition("\t")
        if status not in ("A", "M") or not path.endswith(".md"):
            continue
        try:
            brick, _ = parse(git(root, "show", f"{branch}:{path}"), tuple(EDGE_TYPES))
        except (GitError, BrickFileError):
            continue
        bid = Path(path).stem
        found.append(f"- {bid} ({'new' if status == 'A' else 'changed'}): {brick['title']}\n"
                     f"  {_cut(brick['body'], MAX_BRICK_CHARS).replace(chr(10), chr(10) + '  ')}")
    return found


def shelve(root: Path, branch: str, why: str | None = None, brick_id: str | None = None,
           title: str | None = None) -> dict:
    """Tag the branch archive/<name> and describe it in a brick body. Writes nothing to the graph."""
    if not _ok(root, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}"):
        raise GitError(f"no branch '{branch}'")
    base = main_branch(root)
    sha = git(root, "rev-parse", f"{branch}^{{commit}}").strip()
    fork = git(root, "merge-base", base, sha).strip()
    log = git(root, "log", "--reverse", "--date=short", "--format=%h %ad %s%x00%b%x01", f"{fork}..{sha}")
    commits = [c.strip("\n") for c in log.split("\x01") if c.strip()]
    if not commits:
        raise GitError(f"'{branch}' has no commits that are not in {base}: nothing to shelve")
    name = re.sub(r"^refs/(heads|remotes)/", "", branch)
    is_local = _ok(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")
    if not is_local and _ok(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/{name}"):
        name = name.split("/", 1)[1]  # origin/feature-x -> feature-x
    tag = f"archive/{name}"
    existing = git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}").strip() \
        if _ok(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}") else None
    if existing and existing != sha:
        raise GitError(f"tag {tag} already exists at another commit ({existing[:8]})")

    subjects = []
    for c in commits[-MAX_COMMITS:]:
        head, _, body = c.partition("\x00")
        body = "\n".join(l for l in body.splitlines() if l.strip() and not l.lower().startswith("co-authored-by"))
        subjects.append(f"- {head}" + (f"\n  {_cut(body, 400).replace(chr(10), chr(10) + '  ')}" if body else ""))
    if len(commits) > MAX_COMMITS:
        subjects.insert(0, f"- ({len(commits) - MAX_COMMITS} earlier commits not shown)")
    files = [f for f in git(root, "diff", "--name-only", fork, sha).splitlines() if f]
    stat = (git(root, "diff", "--shortstat", fork, sha).strip() or "no file changes")
    shown = [f for f in files if not f.startswith(BRICKS_PATH)][:MAX_FILES]
    more = len([f for f in files if not f.startswith(BRICKS_PATH)]) - len(shown)
    bricks = _branch_bricks(root, fork, sha)
    first = commits[0].partition("\x00")[0].split(" ", 2)[-1]

    parts = [
        f"Work on branch `{name}` that was not merged into {base}. Kept at tag `{tag}` "
        f"(commit {sha[:10]}, forked from {base} at {fork[:10]}). Look at it with "
        f"`git log {fork[:10]}..{tag}`; restore it with `git switch -c {name} {tag}`.",
        f"Why not merged: {why.strip() if why else 'not recorded.'}",
        f"Commits ({len(commits)}):\n" + "\n".join(subjects),
        f"Changed: {stat}.\n" + "\n".join(f"- {f}" for f in shown) + (f"\n- ... and {more} more" if more > 0 else ""),
    ]
    if bricks:
        parts.append("Knowledge written on the branch (not in the graph of " + base + "):\n" + "\n".join(bricks))
    return {"id": brick_id or "shelved-" + slugify(name), "title": title or f"Shelved branch {name}: {first}",
            "body": "\n\n".join(parts), "tag": tag, "sha": sha, "name": name, "base": base,
            "tag_exists": bool(existing)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="graphbrick shelve", description=__doc__.split("\n\n")[0])
    ap.add_argument("branch", help="the branch to shelve (local, or remote like origin/x)")
    ap.add_argument("--why", help="why it was not merged (the most useful line for whoever finds it later)")
    ap.add_argument("--id", help="brick id (default: shelved-<branch>)")
    ap.add_argument("--title", help="brick title (default: from the first commit)")
    ap.add_argument("--delete", action="store_true", help="delete the local branch once it is tagged")
    ap.add_argument("--db")
    ap.add_argument("--root")
    a = ap.parse_args(argv)
    store = _open(a)
    root = store.root
    try:
        info = shelve(root, a.branch, a.why, a.id, a.title)
        if not info["tag_exists"]:
            git(root, "tag", info["tag"], info["sha"])
        store.upsert_brick(info["title"], info["body"], id=info["id"], kind="fact",
                           tags=["shelved", "branch"], status="shelved")
    except GitError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    finally:
        store.close()
    print(f"tag {info['tag']} -> {info['sha'][:10]}" + (" (already there)" if info["tag_exists"] else ""))
    print(f"brick {info['id']}: {info['title']}")
    current = git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if a.delete:
        if _ok(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{a.branch}"):
            git(root, "branch", "-D", a.branch)
            print(f"deleted local branch {a.branch} (the tag keeps it)")
        else:
            print(f"{a.branch} is not a local branch; delete it on the remote yourself if you want")
    print(f"Next: commit {BRICKS_PATH}{info['id']}.md"
          + (f" (you are on {current}, not {info['base']}: the brick belongs in {info['base']})"
             if current != info["base"].split("/")[-1] else "")
          + f", and share the tag: git push origin {info['tag']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
