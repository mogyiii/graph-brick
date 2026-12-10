"""Brick files: one brick per Markdown file, the form a graph takes in git.

`.graphbrick/bricks/<id>.md`:

    ---
    title: Authentication: JWT, refresh tokens, sessions
    kind: concept
    status: built
    tags: auth, security
    source:
    - backend/Api/JwtMiddleware.cs  [a1b2c3d4e5f60718]
    - docs/SECURITY.md#authentication  [9f8e7d6c5b4a3921]
    - https://example.org/spec  [-]
    builds_on:
    - api-conventions
    - user-entity | refresh flow reuses the user lockout
    ---
    Access token 15 min, refresh token in an httpOnly cookie, ...

The file name is the id. A brick keeps its outgoing edges (builds_on, part_of, ...) in its
own file, so two people linking different bricks never touch the same file. One item per
line, sorted, and no timestamps or counters: git merges what can be merged and shows a
plain text conflict otherwise. Each source carries its fingerprint, so every checkout of
the same commit sees the same staleness.
"""
from __future__ import annotations

import re

FENCE = "---"
HASH_RE = re.compile(r"^(.*?)\s+\[([0-9a-f]{16}|-)\]$")
CONFLICT_RE = re.compile(r"^(<{7}|={7}|>{7})( |$)", re.M)


class BrickFileError(ValueError):
    """A brick file that cannot be read (bad header, merge conflict markers...)."""


def render(brick: dict, edges: list[tuple[str, str, str]]) -> str:
    """brick: id, title, kind, status, tags ('a,b'), source ('x; y'), source_hash ('h1;h2'), body.
    edges: (type, dst, note) of the brick's outgoing edges."""
    lines = [FENCE, f"title: {_one_line(brick['title'])}", f"kind: {brick['kind']}",
             f"status: {brick['status']}"]
    tags = [t for t in (brick.get("tags") or "").split(",") if t]
    if tags:
        lines.append("tags: " + ", ".join(tags))
    sources = [s.strip() for s in (brick.get("source") or "").split(";") if s.strip()]
    if sources:
        hashes = (brick.get("source_hash") or "").split(";")
        if len(hashes) != len(sources):
            hashes = ["-"] * len(sources)
        lines.append("source:")
        lines += [f"- {_one_line(s)}  [{h or '-'}]" for s, h in zip(sources, hashes)]
    by_type: dict[str, list[tuple[str, str]]] = {}
    for type_, dst, note in edges:
        by_type.setdefault(type_, []).append((dst, note))
    for type_ in sorted(by_type):
        lines.append(f"{type_}:")
        for dst, note in sorted(by_type[type_]):
            lines.append(f"- {dst} | {_one_line(note)}" if note else f"- {dst}")
    lines.append(FENCE)
    body = (brick.get("body") or "").strip("\n")
    return "\n".join(lines) + "\n" + (body + "\n" if body else "")


def parse(text: str, edge_types: tuple[str, ...]) -> tuple[dict, list[tuple[str, str, str]]]:
    """The inverse of render: (brick fields, outgoing edges). Raises BrickFileError."""
    text = text.replace("\r\n", "\n")
    if CONFLICT_RE.search(text):
        raise BrickFileError("unresolved git merge conflict")
    lines = text.split("\n")
    if not lines or lines[0].strip() != FENCE:
        raise BrickFileError("does not start with a '---' header")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == FENCE)
    except StopIteration:
        raise BrickFileError("header is not closed with '---'") from None
    fields: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    key = None
    for n, line in enumerate(lines[1:end], start=2):
        if not line.strip():
            continue
        if line.startswith("- ") or line == "-":
            if key is None or key not in lists:
                raise BrickFileError(f"line {n}: list item outside a list")
            lists[key].append(line[2:].strip())
            continue
        m = re.match(r"^([a-z_]+):\s*(.*)$", line)
        if not m:
            raise BrickFileError(f"line {n}: expected 'key: value'")
        key, value = m.group(1), m.group(2).strip()
        if value:
            fields[key] = value
        else:
            lists[key] = []
    if not fields.get("title"):
        raise BrickFileError("no title")
    sources, hashes = [], []
    for item in lists.get("source", []):
        m = HASH_RE.match(item)
        sources.append(m.group(1).strip() if m else item)
        hashes.append(m.group(2) if m else "-")
    brick = {
        "title": fields["title"],
        "kind": fields.get("kind", "concept"),
        "status": fields.get("status", "built"),
        "tags": ",".join(sorted({t.strip().lower() for t in fields.get("tags", "").split(",") if t.strip()})),
        "source": "; ".join(sources) or None,
        "source_hash": ";".join(hashes) if any(h != "-" for h in hashes) else None,
        "body": "\n".join(lines[end + 1:]).strip("\n"),
    }
    edges = []
    for type_ in edge_types:
        for item in lists.get(type_, []):
            dst, _, note = item.partition("|")
            if dst.strip():
                edges.append((type_, dst.strip(), note.strip()))
    unknown = set(lists) - set(edge_types) - {"source"}
    if unknown:
        raise BrickFileError(f"unknown list(s): {', '.join(sorted(unknown))}")
    return brick, edges


def _one_line(text: str) -> str:
    return " ".join((text or "").split())
