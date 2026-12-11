"""The global wall: knowledge that belongs to no single project.

Technology gotchas, tool knowledge, the user's own working rules: things worth knowing in
every project. It lives outside the projects, in ~/.graphbrick/global/ (GRAPHBRICK_GLOBAL
overrides), with the same layout as a project graph: bricks/*.md (can be its own private git
repo) and a local index. It is used once its bricks/ folder exists (`graphbrick init --global`).

The guard: every project connected with `graphbrick init` is listed in projects.json (kept
out of the global repo). A global brick that names one of them (its name or its path) is
refused, and its sources may only be URLs: a project file would leak a path and cannot be
tracked from another project anyway.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .store import BrickStore, split_sources

PREFIX = "global:"
GITIGNORE = ("# local index, usage log and the list of connected projects (private);\n"
             "# only bricks/ (the global graph) goes into git\n"
             "*.db\n*.db-wal\n*.db-shm\nprojects.json\n")


def global_dir() -> Path:
    return Path(os.environ.get("GRAPHBRICK_GLOBAL") or Path.home() / ".graphbrick" / "global").expanduser()


def is_on(folder: Path | None = None) -> bool:
    return ((folder or global_dir()) / "bricks").is_dir()


def create(folder: Path | None = None) -> Path:
    folder = folder or global_dir()
    (folder / "bricks").mkdir(parents=True, exist_ok=True)
    if not (folder / ".gitignore").exists():
        (folder / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    return folder


def _registry_path(folder: Path) -> Path:
    return folder / "projects.json"


def projects(folder: Path | None = None) -> list[dict]:
    path = _registry_path(folder or global_dir())
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [p for p in data.get("projects", []) if isinstance(p, dict) and p.get("path")]
    except (OSError, ValueError):
        return []


def register(project: Path, names: list[str] | None = None, folder: Path | None = None) -> list[str]:
    """Add a project to the guard list; returns the names it is known by."""
    folder = folder or global_dir()
    project = project.resolve()
    entries = projects(folder)
    entry = next((p for p in entries if Path(p["path"]).resolve() == project), None)
    if entry is None:
        entry = {"path": project.as_posix(), "names": []}
        entries.append(entry)
    for n in [project.name, *(names or [])]:
        if n and n.strip() and n.strip() not in entry["names"]:
            entry["names"].append(n.strip())
    folder.mkdir(parents=True, exist_ok=True)
    _registry_path(folder).write_text(json.dumps({"projects": entries}, indent=1, ensure_ascii=False) + "\n",
                                      encoding="utf-8")
    return entry["names"]


def leaks(fields: dict, folder: Path | None = None) -> list[str]:
    """Why these brick fields may not go into the global wall (empty if they may)."""
    text = " ".join(str(fields.get(k) or "") for k in ("id", "title", "body", "tags", "source"))
    low = text.lower().replace("\\", "/")
    out = []
    for p in projects(folder):
        path = p["path"].lower().replace("\\", "/").rstrip("/")
        for n in p.get("names", []):
            if re.search(r"(?<![a-z0-9])" + re.escape(n.lower()) + r"(?![a-z0-9])", low):
                out.append(f"it names the project '{n}'.")
        if path and path in low:
            out.append(f"it contains the project path '{p['path']}'.")
    for src in split_sources(fields.get("source")):
        if not re.match(r"^[a-z][a-z0-9+.-]*://", src, re.I):
            out.append(f"source '{src}' is not a URL (global bricks may only cite URLs).")
    if out:
        out.append("Global bricks hold general knowledge only: rewrite it without project names, "
                   "paths or files, or save it in the project (scope='project').")
    return list(dict.fromkeys(out))


def open_store(folder: Path | None = None) -> BrickStore:
    folder = folder or global_dir()
    store = BrickStore(folder / "graphbrick.db", root=folder, bricks_dir=folder / "bricks")
    store.write_guard = lambda fields: leaks(fields, folder)
    return store
