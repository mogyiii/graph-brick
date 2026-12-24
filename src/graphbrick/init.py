"""`graphbrick init`: connect a project to graphbrick in one step.

  graphbrick init [PROJECT] [--mcp local|project|none] [--db PATH]

It sets up, in PROJECT (default: the current folder):
  1. the graph:     .graphbrick/bricks/ (one file per brick, for git) and the local
                    index .graphbrick/graphbrick.db, kept out of git by .graphbrick/.gitignore;
  2. the MCP server: `claude mcp add -s local` (default), or the project's .mcp.json;
  3. CLAUDE.md:      the "graphbrick first" block that makes Claude use the graph;
  4. .claude/settings.json: the SessionStart hook that lists outdated bricks;
  5. the global wall (--global creates it): the project goes on its guard list, so no
     global brick can name it.

Every step is skipped if it is already done, so running it again is safe.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from . import globalwall
from .store import BrickStore

SERVER_NAME = "graphbrick"
MODULES = {"graphbrick": "graphbrick.server", "graphbrick-stale": "graphbrick.hooks"}
OLD_HOOK = "run graphbrick-stale "  # before 2026-12-25, see launcher()
CLAUDE_MD_MARKER = "graphbrick first"
CLAUDE_MD_BLOCK = """## Project knowledge: graphbrick first

This project has a graphbrick knowledge graph (MCP tools `mcp__graphbrick__*`). Before reading docs or code to answer a question about the project, call `get_context` with English keywords; read files only for what the graph does not cover, or to verify. If the reply starts with WEAK MATCH, the graph probably lacks the answer: check the code or say it is not documented. When you learn something durable, save it with `add_brick` in terse English.
"""

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def _run(cmd: list[str], cwd: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def launcher(program: str) -> list[str]:
    """The command that starts one of graphbrick's programs from any folder.

    From a checkout: the module, without syncing. A plain `uv run` reinstalls the package after
    every code change, and on Windows that fails while a server still runs from the .exe it has
    to replace: no hook and no server would start in any project."""
    repo = Path(__file__).resolve().parents[2]
    if (repo / "pyproject.toml").is_file():  # running from a checkout
        return ["uv", "--directory", repo.as_posix(), "run", "--no-sync", "python", "-m", MODULES[program]]
    found = shutil.which(program)
    return [Path(found).as_posix() if found else program]


def _quote(arg: str) -> str:
    return f'"{arg}"' if any(c in arg for c in ' "&|<>^') else arg


def _posix(p: Path) -> str:
    return p.resolve().as_posix()


DB_GITIGNORE = "# local index and usage log; the bricks/ folder is the graph\n*.db\n*.db-wal\n*.db-shm\n"


def init_db(db: Path) -> str:
    """The brick files folder (the graph, kept in git) and the database (a local index)."""
    bricks = db.parent / "bricks"
    had = bricks.is_dir()
    bricks.mkdir(parents=True, exist_ok=True)
    gitignore = db.parent / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(DB_GITIGNORE, encoding="utf-8")
    existed = db.is_file()
    BrickStore(db, root=db.parent).close()  # writes the bricks of an older database as files
    if had and existed:
        return f"graph: already there ({bricks})"
    return f"graph: {bricks} (commit it) + local index {db.name}"


def init_mcp(project: Path, db: Path, mode: str, run: Runner = _run) -> str:
    env = {"GRAPHBRICK_DB": _posix(db), "GRAPHBRICK_ROOT": _posix(project)}
    cmd = launcher("graphbrick")
    if mode == "none":
        return "MCP server: skipped (--mcp none)"
    if mode == "project":
        path = project / ".mcp.json"
        data = _read_json(path)
        if data is None:
            return f"MCP server: NOT set, {path} is not valid JSON; fix it and run init again"
        servers = data.setdefault("mcpServers", {})
        if SERVER_NAME in servers:
            return f"MCP server: already in {path}"
        servers[SERVER_NAME] = {"type": "stdio", "command": cmd[0], "args": cmd[1:], "env": env}
        _write_json(path, data)
        return f"MCP server: added to {path}"
    # local: the user's own config for this folder, via the Claude Code CLI
    claude = shutil.which("claude")
    add = ["claude", "mcp", "add", "-s", "local", SERVER_NAME]
    for k, v in env.items():
        add += ["-e", f"{k}={v}"]
    add += ["--", *cmd]
    manual = " ".join(_quote(a) for a in add)
    if not claude:
        return f"MCP server: NOT set, the claude CLI was not found. Run this in {project}:\n  {manual}"
    if run([claude, "mcp", "get", SERVER_NAME], project).returncode == 0:
        return "MCP server: already registered for this folder (claude mcp get graphbrick)"
    res = run([claude, *add[1:]], project)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip()
        return f"MCP server: NOT set ({msg}). Run this in {project}:\n  {manual}"
    return "MCP server: registered with claude mcp add -s local"


def init_claude_md(project: Path) -> str:
    path = project / "CLAUDE.md"
    if not path.is_file():
        path.write_text("# CLAUDE.md\n\n" + CLAUDE_MD_BLOCK, encoding="utf-8")
        return f"CLAUDE.md: created with the graphbrick block"
    raw = path.read_bytes().decode("utf-8")
    if CLAUDE_MD_MARKER in raw.lower():
        return "CLAUDE.md: graphbrick block already there"
    nl = "\r\n" if "\r\n" in raw else "\n"
    block = CLAUDE_MD_BLOCK.replace("\n", nl)
    sep = "" if raw.endswith(nl + nl) else (nl if raw.endswith(nl) else nl + nl)
    path.write_bytes((raw + sep + block).encode("utf-8"))
    return "CLAUDE.md: graphbrick block appended"


def init_hook(project: Path, db: Path) -> str:
    path = project / ".claude" / "settings.json"
    data = _read_json(path)
    if data is None:
        return f"SessionStart hook: NOT set, {path} is not valid JSON; fix it and run init again"
    command = " ".join(_quote(a) for a in [*launcher("graphbrick-stale"),
                                            "--db", _posix(db), "--root", _posix(project)])
    groups = data.setdefault("hooks", {}).setdefault("SessionStart", [])
    for g in groups:
        for h in g.get("hooks", []):
            old = str(h.get("command", ""))
            if OLD_HOOK in old and "graphbrick.hooks" in command:
                h["command"] = old.replace(OLD_HOOK, "run --no-sync python -m graphbrick.hooks ")
                _write_json(path, data)
                return f"SessionStart hook: updated in {path} (starts without reinstalling)"
            if "graphbrick-stale" in old or "graphbrick.hooks" in old:
                return f"SessionStart hook: already in {path}"
    groups.append({"hooks": [{"type": "command", "command": command, "timeout": 30}]})
    _write_json(path, data)
    return f"SessionStart hook: added to {path}"


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def init_global(project: Path, create: bool, names: list[str] | None) -> str:
    """Create the global wall if asked, and put the project on its guard list (always, once
    a global wall exists), so its name can never end up in a global brick."""
    folder = globalwall.global_dir()
    if create and not globalwall.is_on(folder):
        globalwall.create(folder)
        made = f"created {folder}, "
    elif globalwall.is_on(folder):
        made = ""
    else:
        return "global wall: none on this machine (graphbrick init --global creates one)"
    known = globalwall.register(project, names, folder)
    return f"global wall: {made}this project is guarded as {', '.join(known)}"


def init_project(project: Path, db: Path | None = None, mcp: str = "local",
                 run: Runner = _run, global_wall: bool = False,
                 names: list[str] | None = None) -> list[str]:
    project = project.resolve()
    if not project.is_dir():
        raise SystemExit(f"graphbrick init: no such folder: {project}")
    db = (project / (db or Path(".graphbrick/graphbrick.db"))).resolve()
    return [init_db(db), init_mcp(project, db, mcp, run), init_claude_md(project),
            init_hook(project, db), init_global(project, global_wall, names)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="graphbrick init", description=__doc__.split("\n\n")[0])
    ap.add_argument("project", nargs="?", default=".", help="project folder (default: current)")
    ap.add_argument("--db", type=Path, help="database path, relative to the project "
                                             "(default: .graphbrick/graphbrick.db)")
    ap.add_argument("--mcp", choices=["local", "project", "none"], default="local",
                    help="where to register the MCP server: local = `claude mcp add -s local` "
                         "(only you, this folder; default), project = .mcp.json (shared), none")
    ap.add_argument("--global", dest="global_wall", action="store_true",
                    help="also create the global wall (~/.graphbrick/global, or GRAPHBRICK_GLOBAL): "
                         "knowledge shared by all your projects")
    ap.add_argument("--name", action="append", default=[],
                    help="another name the project is known by (repeatable); global bricks may not "
                         "contain it. The folder name is always on the list")
    a = ap.parse_args(argv)
    for line in init_project(Path(a.project), a.db, a.mcp, global_wall=a.global_wall, names=a.name):
        print(line)
    print("Done. Restart Claude Code in the project so it loads the server and the hook. "
          "Commit .graphbrick/bricks/ (the graph); .graphbrick/.gitignore keeps the database out.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
