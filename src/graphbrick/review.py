"""`graphbrick review`: which bricks does a pull / merge request make outdated?

  graphbrick review [--base REF] [--head REF] [--format text|markdown] [--strict] [--root PATH]
      Compare HEAD with the point where it left the base branch, and list the bricks whose
      sources changed in between while the brick did not follow. Bricks that were outdated
      before are only counted: they are not this change's doing.

Everything is read from git objects: no database, no checkout of the base, and uncommitted
changes do not count. --base defaults to the target branch in GitHub Actions and GitLab CI, else
to the main branch. Exit code 0; with --strict 1 if a brick needs a look; 2 if git fails.
"""
from __future__ import annotations

import argparse
import os
import posixpath
import subprocess
import sys
from pathlib import Path

from .branches import BRICKS_PATH, GitError, git, main_branch
from .files import BrickFileError, parse
from .store import EDGE_TYPES, UNTRACKED, is_current, split_anchor, split_sources


class Tree:
    """The files of one commit, by path from the top of the repository."""

    def __init__(self, root: Path, ref: str):
        self.root, self.ref = root, ref
        # --full-tree: the whole repository, also when root is a folder inside it
        self.names = [n for n in git(root, "ls-tree", "-r", "-z", "--full-tree", "--name-only", ref).split("\0") if n]
        self._exact = set(self.names)
        self._folded = {n.casefold(): n for n in self.names}
        self._data: dict[str, bytes] = {}

    def find(self, path: str) -> str | None:
        """The file's name in git. Case may differ: on Windows such a source works."""
        return path if path in self._exact else self._folded.get(path.casefold())

    def load(self, paths) -> None:
        """Read many files with one git process."""
        want = [p for p in dict.fromkeys(paths) if p in self._exact and p not in self._data and "\n" not in p]
        if not want:
            return
        r = subprocess.run(["git", "-C", str(self.root), "cat-file", "--batch"], capture_output=True,
                           input="".join(f"{self.ref}:{p}\n" for p in want).encode("utf-8"))
        if r.returncode != 0:
            raise GitError(r.stderr.decode("utf-8", "replace").strip() or "git cat-file failed")
        out, pos = r.stdout, 0
        for p in want:
            end = out.index(b"\n", pos)
            header = out[pos:end].split()
            pos = end + 1
            if len(header) == 3 and header[2].isdigit():  # "<sha> blob <size>"; else "... missing"
                size = int(header[2])
                if header[1] == b"blob":
                    self._data[p] = out[pos:pos + size]
                pos += size + 1

    def read(self, path: str) -> bytes | None:
        self.load([path])
        return self._data.get(path)


def default_base(root: Path) -> str:
    """The branch this change goes into: from CI's variables, else the main branch."""
    if os.environ.get("CI_MERGE_REQUEST_DIFF_BASE_SHA"):  # GitLab
        return os.environ["CI_MERGE_REQUEST_DIFF_BASE_SHA"]
    if os.environ.get("GITHUB_BASE_REF"):  # GitHub, on pull_request events
        return "origin/" + os.environ["GITHUB_BASE_REF"]
    return main_branch(root)


def _changes(root: Path, fork: str, head: str) -> tuple[set[str], dict[str, str]]:
    """(paths added, changed or deleted; old name -> new name of moved files)."""
    fields = git(root, "diff", "--name-status", "-z", "-M", fork, head).split("\0")
    changed, moved, i = set(), {}, 0
    while i < len(fields) and fields[i]:
        if fields[i][0] in "RC":
            old, new = fields[i + 1], fields[i + 2]
            if fields[i][0] == "R":
                moved[old] = new
                changed.add(old)
            changed.add(new)
            i += 3
        else:
            changed.add(fields[i + 1])
            i += 2
    return changed, moved


def _bricks(tree: Tree, folder: str) -> tuple[dict[str, dict], dict[str, str]]:
    """(id -> brick, id -> why its file cannot be read)."""
    paths = [n for n in tree.names
             if n.startswith(folder) and n.endswith(".md") and "/" not in n[len(folder):]]
    tree.load(paths)
    bricks, unreadable = {}, {}
    for p in paths:
        bid = p[len(folder):-3]
        try:
            bricks[bid] = parse((tree.read(p) or b"").decode("utf-8"), tuple(EDGE_TYPES))[0]
        except (BrickFileError, UnicodeDecodeError) as e:
            unreadable[bid] = str(e)
    return bricks, unreadable


def _recorded(brick: dict | None) -> dict[str, str]:
    """source -> the fingerprint written in the brick, for the sources that are tracked."""
    if not brick or not brick["source_hash"]:
        return {}
    return {s: h for s, h in zip(split_sources(brick["source"]), brick["source_hash"].split(";"))
            if h != UNTRACKED}


def _commit(root: Path, ref: str) -> str:
    try:
        return git(root, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    except GitError as e:
        raise GitError(f"no commit '{ref}' here ({e}); fetch it first, or name another --base / --head") from None


def review(root: Path, base: str, head: str = "HEAD") -> dict:
    """What the commits from base to head mean for the graph."""
    head_sha, base_sha = _commit(root, head), _commit(root, base)
    try:
        fork = git(root, "merge-base", base_sha, head_sha).strip()
    except GitError:
        raise GitError(f"{base} and {head} have no common commit here; in CI, fetch the full history "
                       "(GitHub: fetch-depth: 0, GitLab: GIT_DEPTH: 0)") from None
    prefix = git(root, "rev-parse", "--show-prefix").strip()  # root inside the repository, 'app/' or ''
    changed, moved = _changes(root, fork, head_sha)
    old, new = Tree(root, fork), Tree(root, head_sha)
    folder = prefix + BRICKS_PATH
    bricks, unreadable = _bricks(new, folder)
    before, _ = _bricks(old, folder)

    def locate(src: str) -> tuple[str | None, str | None]:
        path, anchor = split_anchor(src)
        if path is None:
            return None, None
        if Path(path).is_absolute():
            try:
                path = Path(path).relative_to(root).as_posix()
            except ValueError:
                return None, None  # outside the project: not in git
        return posixpath.normpath(prefix + path.replace("\\", "/")), anchor

    def state(tree: Tree, path: str, anchor: str | None, recorded: str) -> tuple[bool, str]:
        """(does the recorded fingerprint match the file in this tree, problem)."""
        name = tree.find(path)
        data = tree.read(name) if name else None
        return (False, "missing") if data is None else is_current(recorded, data, name, anchor)

    todo = []  # (id, source, path, anchor, recorded hash): what this change may have touched
    touched = set()  # bricks with a source in a changed file
    for bid, brick in bricks.items():
        own_file = f"{folder}{bid}.md" in changed
        for src, recorded in _recorded(brick).items():
            path, anchor = locate(src)
            if path is None:
                continue
            hit = {path, new.find(path), old.find(path)} & changed
            if hit:
                touched.add(bid)
            if hit or own_file:
                todo.append((bid, src, path, anchor, recorded))
    for tree in (old, new):
        tree.load(n for n in (tree.find(t[2]) for t in todo) if n)

    affected: dict[str, list[dict]] = {}
    already = set()
    for bid, src, path, anchor, recorded in todo:
        current, problem = state(new, path, anchor, recorded)
        if current:
            continue
        if _recorded(before.get(bid)).get(src) == recorded and not state(old, path, anchor, recorded)[0]:
            already.add(bid)
            continue
        if problem == "missing":
            target = moved.get(old.find(path) or path)
            reason = f"file moved to {target[len(prefix):] if target.startswith(prefix) else target}" if target \
                else "file missing"
        elif problem == "anchor":
            reason = "section / symbol not found"
        else:
            reason = "section / symbol changed" if anchor else "file changed"
        affected.setdefault(bid, []).append({"source": src, "reason": reason})
    return {
        "base": base, "fork": fork, "head": head_sha, "files": len(changed), "bricks": len(bricks),
        "affected": [{"id": b, "title": bricks[b]["title"], "sources": affected[b]} for b in sorted(affected)],
        "updated": sorted(b for b in touched - set(affected) - already if f"{folder}{b}.md" in changed),
        "already_outdated": sorted(already - set(affected)),
        # only what this change did; `graphbrick check` lists every unreadable file
        "unreadable": [{"id": b, "problem": p} for b, p in sorted(unreadable.items())
                       if f"{folder}{b}.md" in changed],
    }


HOW = ("Check each against the change: correct the brick if it is wrong now, or save it again as it is to "
       "confirm it (add_brick with its id, title, body and source), and commit the file in .graphbrick/bricks/.")


def _counts(r: dict) -> str:
    parts = [f"{r['files']} changed files, {r['bricks']} bricks"]
    if r["updated"]:
        parts.append(f"{len(r['updated'])} updated along with their sources")
    if r["already_outdated"]:
        parts.append(f"{len(r['already_outdated'])} touched but outdated before this change")
    return "; ".join(parts) + "."


def as_text(r: dict) -> str:
    lines = []
    if r["unreadable"]:
        lines += ["Brick files that cannot be read:"] + [f"  {u['id']}: {u['problem']}" for u in r["unreadable"]]
    if r["affected"]:
        lines.append(f"{len(r['affected'])} brick(s) may be outdated by this change:")
        for b in r["affected"]:
            lines.append(f"  {b['id']}: {b['title']}")
            lines += [f"      {s['source']} ({s['reason']})" for s in b["sources"]]
        lines.append(HOW)
    if not lines:
        lines.append("OK: this change leaves no brick outdated.")
    return "\n".join(lines + [_counts(r)])


def _cell(text: str) -> str:
    """Plain text for a Markdown table: no HTML, no extra column, nobody pinged by an @name."""
    text = " ".join(text.split()).replace("&", "&amp;").replace("<", "&lt;").replace("|", "\\|")
    return text.replace("@", "@\u200b")


def _code(text: str) -> str:
    return "`" + " ".join(text.split()).replace("`", "'").replace("|", "\\|") + "`"


def as_markdown(r: dict) -> str:
    lines = ["### graphbrick: knowledge touched by this change", ""]
    if r["unreadable"]:
        lines += ["**Brick files that cannot be read:**", ""]
        lines += [f"- {_code(u['id'])}: {_cell(u['problem'])}" for u in r["unreadable"]] + [""]
    if r["affected"]:
        lines += [f"**{len(r['affected'])} brick(s) may be outdated:**", "", "| Brick | Title | Changed source |",
                  "|---|---|---|"]
        for b in r["affected"]:
            where = "<br>".join(f"{_code(s['source'])} ({_cell(s['reason'])})" for s in b["sources"])
            lines.append(f"| {_code(b['id'])} | {_cell(b['title'])} | {where} |")
        lines += ["", HOW, ""]
    elif not r["unreadable"]:
        lines += ["This change leaves no brick outdated.", ""]
    return "\n".join(lines + [f"<sub>{_counts(r)}</sub>"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="graphbrick review", description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", help="branch or commit the change goes into (default: CI's target branch, "
                                   "else the main branch)")
    ap.add_argument("--head", default="HEAD", help="the change (default: HEAD)")
    ap.add_argument("--format", choices=("text", "markdown"), default="text")
    ap.add_argument("--strict", action="store_true", help="exit with 1 if a brick needs a look")
    ap.add_argument("--root", help="project folder (default: GRAPHBRICK_ROOT, then the current folder)")
    a = ap.parse_args(argv)
    root = Path(a.root or os.environ.get("GRAPHBRICK_ROOT") or ".").resolve()
    try:
        r = review(root, a.base or default_base(root), a.head)
    except GitError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    if hasattr(sys.stdout, "reconfigure"):  # a redirected stdout on Windows is not UTF-8
        sys.stdout.reconfigure(encoding="utf-8")
    print(as_markdown(r) if a.format == "markdown" else as_text(r))
    return 1 if a.strict and (r["affected"] or r["unreadable"]) else 0


if __name__ == "__main__":
    sys.exit(main())
