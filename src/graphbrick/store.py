"""SQLite-backed brick graph.

A *brick* is a small, self-contained unit of knowledge (a concept, an API,
a decision, a rule...). Bricks are connected by typed edges. The two
"structural" edge types, ``builds_on`` and ``part_of``, form a directed
acyclic graph: to understand a brick you first need the bricks it builds on.
``get_context`` walks that graph downwards and returns the minimal set of
bricks needed, foundations first, within a character budget.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

# src --type--> dst
EDGE_TYPES: dict[str, str] = {
    "builds_on": "src needs dst to be understood first (dst is a prerequisite)",
    "part_of": "src is a component of dst",
    "example_of": "src is an example / illustration of dst",
    "supersedes": "src replaces dst (dst is outdated)",
    "contradicts": "src and dst disagree; needs resolution",
    "related": "loosely related",
}
# Edge types that form the layered "wall": followed by get_context, kept acyclic.
STRUCTURAL = ("builds_on", "part_of")

BRICK_KINDS = ("concept", "api", "decision", "rule", "howto", "example", "fact", "doc")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bricks(
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'concept',
    body        TEXT NOT NULL DEFAULT '',
    tags        TEXT NOT NULL DEFAULT '',
    source      TEXT,
    source_hash TEXT,
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS edges(
    src  TEXT NOT NULL REFERENCES bricks(id) ON DELETE CASCADE ON UPDATE CASCADE,
    dst  TEXT NOT NULL REFERENCES bricks(id) ON DELETE CASCADE ON UPDATE CASCADE,
    type TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (src, dst, type)
);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst, type);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS bricks_fts USING fts5(
    id UNINDEXED, title, body, tags,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


class BrickError(ValueError):
    """User-facing error (bad id, bad edge, cycle...)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:60] or "brick"


def _norm_tags(tags: str | list[str] | None) -> str:
    if tags is None:
        return ""
    if isinstance(tags, str):
        tags = re.split(r"[,\s]+", tags)
    return ",".join(sorted({t.strip().lower() for t in tags if t.strip()}))


class BrickStore:
    def __init__(self, db_path: str | Path = ":memory:", root: str | Path | None = None):
        self.db_path = str(db_path)
        self.root = Path(root) if root else Path.cwd()
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(_SCHEMA)
        try:
            self.conn.executescript(_FTS_SCHEMA)
            self.fts = True
        except sqlite3.OperationalError:  # SQLite built without FTS5
            self.fts = False
        self.conn.commit()

    # ------------------------------------------------------------------ utils
    def close(self) -> None:
        self.conn.close()

    def _exists(self, brick_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM bricks WHERE id=?", (brick_id,)).fetchone() is not None

    def _require(self, brick_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM bricks WHERE id=?", (brick_id,)).fetchone()
        if row is None:
            hint = self.search(brick_id, limit=3)
            msg = f"No brick with id '{brick_id}'."
            if hint:
                msg += " Did you mean: " + ", ".join(h["id"] for h in hint) + "?"
            raise BrickError(msg)
        return row

    def _source_file(self, source: str | None) -> Path | None:
        """Map a source reference like 'src/a.py:42' or 'docs/x.md#intro' to a local file."""
        if not source or re.match(r"^[a-z][a-z0-9+.-]*://", source, re.I):
            return None
        path = re.sub(r"#.*$", "", source)
        path = re.sub(r":\d+(-\d+)?$", "", path)
        p = Path(path)
        if not p.is_absolute():
            p = self.root / p
        return p

    def _hash_source(self, source: str | None) -> str | None:
        p = self._source_file(source)
        if p is None or not p.is_file():
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]

    def _fts_sync(self, brick_id: str) -> None:
        if not self.fts:
            return
        self.conn.execute("DELETE FROM bricks_fts WHERE id=?", (brick_id,))
        row = self.conn.execute("SELECT id,title,body,tags FROM bricks WHERE id=?", (brick_id,)).fetchone()
        if row:
            self.conn.execute(
                "INSERT INTO bricks_fts(id,title,body,tags) VALUES (?,?,?,?)",
                (row["id"], row["title"], row["body"], row["tags"].replace(",", " ")),
            )

    # ----------------------------------------------------------------- bricks
    def upsert_brick(
        self,
        title: str | None = None,
        body: str | None = None,
        *,
        id: str | None = None,
        kind: str | None = None,
        tags: str | list[str] | None = None,
        source: str | None = None,
        builds_on: list[str] | None = None,
        part_of: list[str] | None = None,
    ) -> dict:
        """Create a brick, or update the given fields of an existing one."""
        with self._lock, self.conn:
            if kind is not None and kind not in BRICK_KINDS:
                raise BrickError(f"Unknown kind '{kind}'. Use one of: {', '.join(BRICK_KINDS)}")
            brick_id = id or (slugify(title) if title else None)
            if not brick_id:
                raise BrickError("Give either an id (to update) or a title (to create).")
            existing = self.conn.execute("SELECT * FROM bricks WHERE id=?", (brick_id,)).fetchone()
            now = _now()
            if existing is None:
                if not title:
                    raise BrickError(f"No brick '{brick_id}' yet; a title is needed to create it.")
                self.conn.execute(
                    "INSERT INTO bricks(id,title,kind,body,tags,source,source_hash,created_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (brick_id, title, kind or "concept", body or "", _norm_tags(tags),
                     source, self._hash_source(source), now, now),
                )
                created = True
            else:
                fields = {
                    "title": title, "kind": kind, "body": body,
                    "tags": _norm_tags(tags) if tags is not None else None,
                    "source": source,
                }
                fields = {k: v for k, v in fields.items() if v is not None}
                if source is not None or (fields and existing["source"]):
                    # Re-hash: the writer has (re)checked the brick against its source.
                    fields["source_hash"] = self._hash_source(source if source is not None else existing["source"])
                if fields:
                    sets = ", ".join(f"{k}=?" for k in fields)
                    self.conn.execute(
                        f"UPDATE bricks SET {sets}, version=version+1, updated_at=? WHERE id=?",
                        (*fields.values(), now, brick_id),
                    )
                created = False
            self._fts_sync(brick_id)
            for dst in builds_on or []:
                self._link(brick_id, dst, "builds_on", "")
            for dst in part_of or []:
                self._link(brick_id, dst, "part_of", "")
            row = self.conn.execute("SELECT id, version FROM bricks WHERE id=?", (brick_id,)).fetchone()
            return {"id": row["id"], "version": row["version"], "created": created}

    def get_brick(self, brick_id: str) -> dict:
        row = self._require(brick_id)
        out = dict(row)
        out["out_edges"] = [dict(r) for r in self.conn.execute(
            "SELECT e.type, e.dst AS id, b.title, e.note FROM edges e JOIN bricks b ON b.id=e.dst"
            " WHERE e.src=? ORDER BY e.type, e.dst", (brick_id,))]
        out["in_edges"] = [dict(r) for r in self.conn.execute(
            "SELECT e.type, e.src AS id, b.title, e.note FROM edges e JOIN bricks b ON b.id=e.src"
            " WHERE e.dst=? ORDER BY e.type, e.src", (brick_id,))]
        return out

    def delete_brick(self, brick_id: str) -> dict:
        with self._lock, self.conn:
            self._require(brick_id)
            dependents = [r[0] for r in self.conn.execute(
                "SELECT src FROM edges WHERE dst=? AND type IN (?,?)", (brick_id, *STRUCTURAL))]
            self.conn.execute("DELETE FROM bricks WHERE id=?", (brick_id,))
            if self.fts:
                self.conn.execute("DELETE FROM bricks_fts WHERE id=?", (brick_id,))
            return {"deleted": brick_id, "orphaned_dependents": dependents}

    def list_bricks(self, kind: str | None = None, tag: str | None = None, limit: int = 50) -> list[dict]:
        sql, args = "SELECT id, title, kind, tags FROM bricks WHERE 1=1", []
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if tag:
            sql += " AND (',' || tags || ',') LIKE ?"
            args.append(f"%,{tag.lower()},%")
        sql += " ORDER BY id LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.conn.execute(sql, args)]

    # ------------------------------------------------------------------ edges
    def _reaches(self, start: str, goal: str) -> bool:
        """True if goal is reachable from start along structural edges."""
        row = self.conn.execute(
            f"""WITH RECURSIVE r(id) AS (
                    SELECT ? UNION
                    SELECT e.dst FROM edges e JOIN r ON e.src=r.id
                    WHERE e.type IN ({",".join("?" * len(STRUCTURAL))})
                ) SELECT 1 FROM r WHERE id=? LIMIT 1""",
            (start, *STRUCTURAL, goal),
        ).fetchone()
        return row is not None

    def _link(self, src: str, dst: str, type: str, note: str) -> None:
        if type not in EDGE_TYPES:
            raise BrickError(f"Unknown edge type '{type}'. Use one of: {', '.join(EDGE_TYPES)}")
        if src == dst:
            raise BrickError("A brick cannot link to itself.")
        self._require(src)
        self._require(dst)
        if type in STRUCTURAL and self._reaches(dst, src):
            raise BrickError(
                f"Linking {src} -{type}-> {dst} would create a cycle: '{dst}' already builds on '{src}'."
            )
        self.conn.execute(
            "INSERT INTO edges(src,dst,type,note) VALUES (?,?,?,?)"
            " ON CONFLICT(src,dst,type) DO UPDATE SET note=excluded.note",
            (src, dst, type, note or ""),
        )

    def link(self, src: str, dst: str, type: str = "builds_on", note: str = "") -> dict:
        with self._lock, self.conn:
            self._link(src, dst, type, note)
            return {"linked": f"{src} -{type}-> {dst}"}

    def unlink(self, src: str, dst: str, type: str | None = None) -> dict:
        with self._lock, self.conn:
            if type:
                cur = self.conn.execute("DELETE FROM edges WHERE src=? AND dst=? AND type=?", (src, dst, type))
            else:
                cur = self.conn.execute("DELETE FROM edges WHERE src=? AND dst=?", (src, dst))
            return {"removed": cur.rowcount}

    # ----------------------------------------------------------------- search
    def search(self, query: str, limit: int = 10) -> list[dict]:
        terms = re.findall(r"\w+", query, re.UNICODE)
        if not terms:
            return []
        if self.fts:
            for joiner in (" AND ", " OR "):
                match = joiner.join(f'"{t}"*' for t in terms)
                rows = self.conn.execute(
                    "SELECT b.id, b.title, b.kind, snippet(bricks_fts, 2, '[', ']', '…', 12) AS snippet"
                    " FROM bricks_fts JOIN bricks b ON b.id = bricks_fts.id"
                    " WHERE bricks_fts MATCH ? ORDER BY bm25(bricks_fts, 0, 5.0, 1.0, 3.0) LIMIT ?",
                    (match, limit),
                ).fetchall()
                if rows:
                    return [dict(r) for r in rows]
            return []
        like = [f"%{t}%" for t in terms]
        cond = " OR ".join("(title LIKE ? OR body LIKE ? OR tags LIKE ? OR id LIKE ?)" for _ in terms)
        args = [x for l in like for x in (l, l, l, l)]
        return [dict(r) for r in self.conn.execute(
            f"SELECT id, title, kind, substr(body,1,80) AS snippet FROM bricks WHERE {cond} LIMIT ?",
            (*args, limit))]

    # -------------------------------------------------------------- traversal
    def _closure(self, seeds: list[str], depth: int, downward: bool) -> dict[str, int]:
        """Brick ids reachable from seeds along structural edges -> min distance.

        downward=True follows prerequisites (src -> dst); False follows dependents.
        """
        a, b = ("src", "dst") if downward else ("dst", "src")
        q = ",".join("?" * len(seeds))
        rows = self.conn.execute(
            f"""WITH RECURSIVE walk(id, d) AS (
                    SELECT id, 0 FROM bricks WHERE id IN ({q})
                    UNION
                    SELECT e.{b}, w.d + 1 FROM edges e JOIN walk w ON e.{a} = w.id
                    WHERE w.d < ? AND e.type IN ({",".join("?" * len(STRUCTURAL))})
                ) SELECT id, MIN(d) AS d FROM walk GROUP BY id""",
            (*seeds, depth, *STRUCTURAL),
        ).fetchall()
        return {r["id"]: r["d"] for r in rows}

    def _foundations_first(self, ids: set[str], dist: dict[str, int]) -> list[str]:
        """Topological order inside the subgraph: prerequisites before dependents."""
        q = ",".join("?" * len(ids))
        edges = self.conn.execute(
            f"SELECT src, dst FROM edges WHERE type IN ({','.join('?' * len(STRUCTURAL))})"
            f" AND src IN ({q}) AND dst IN ({q})",
            (*STRUCTURAL, *ids, *ids),
        ).fetchall()
        needs = {i: set() for i in ids}
        for e in edges:
            needs[e["src"]].add(e["dst"])
        order, done = [], set()
        while len(order) < len(ids):
            ready = [i for i in ids if i not in done and needs[i] <= done]
            if not ready:  # should not happen (graph is kept acyclic)
                ready = [i for i in ids if i not in done]
            # deepest foundations first, then alphabetical for stability
            ready.sort(key=lambda i: (-dist[i], i))
            order.append(ready[0])
            done.add(ready[0])
        return order

    def resolve(self, target: str, max_seeds: int = 3) -> list[str]:
        if self._exists(target):
            return [target]
        return [h["id"] for h in self.search(target, limit=max_seeds)]

    def get_context(
        self,
        target: str,
        depth: int = 3,
        max_chars: int = 6000,
        include_related: bool = True,
    ) -> str:
        """Minimal, foundations-first context for a brick id or a free-text topic."""
        seeds = self.resolve(target)
        if not seeds:
            return f"Nothing found for '{target}'. Try search() with other words, or overview()."
        dist = self._closure(seeds, depth, downward=True)
        rows = {r["id"]: r for r in self.conn.execute(
            f"SELECT * FROM bricks WHERE id IN ({','.join('?' * len(dist))})", tuple(dist))}
        order = self._foundations_first(set(dist), dist)

        # Spend the budget on the closest bricks first; the rest shown as headlines only.
        full: set[str] = set()
        used = 0
        for bid in sorted(dist, key=lambda i: (dist[i], i)):
            cost = len(rows[bid]["body"]) + len(rows[bid]["title"]) + 40
            if used + cost <= max_chars or dist[bid] == 0 and not full:
                full.add(bid)
                used += cost

        superseded = {r["dst"]: r["src"] for r in self.conn.execute(
            f"SELECT src, dst FROM edges WHERE type='supersedes' AND dst IN ({','.join('?' * len(dist))})",
            tuple(dist))}
        stale = {bid for bid in dist if self._is_stale(rows[bid])}

        out = [f"# Context for: {target}",
               f"{len(dist)} bricks, foundations first (depth <= {depth})."]
        for bid in order:
            r = rows[bid]
            flags = []
            if dist[bid] == 0:
                flags.append("TARGET")
            if bid in superseded:
                flags.append(f"OUTDATED, superseded by {superseded[bid]}")
            if bid in stale:
                flags.append("SOURCE CHANGED, may be stale")
            flag = f" [{'; '.join(flags)}]" if flags else ""
            head = f"\n## {r['title']} ({bid}, {r['kind']}){flag}"
            if bid in full:
                out.append(head)
                if r["body"]:
                    out.append(r["body"])
                if r["source"]:
                    out.append(f"source: {r['source']}")
            else:
                out.append(head + " - body omitted (budget); get_brick to read")

        if include_related:
            q = ",".join("?" * len(seeds))
            rel = self.conn.execute(
                f"""SELECT e.type, e.src, e.dst, b1.title AS st, b2.title AS dt FROM edges e
                    JOIN bricks b1 ON b1.id=e.src JOIN bricks b2 ON b2.id=e.dst
                    WHERE (e.src IN ({q}) OR e.dst IN ({q}))
                      AND NOT (e.type IN ('builds_on','part_of') AND e.src IN ({q}))
                    ORDER BY e.type LIMIT 30""",
                (*seeds, *seeds, *seeds),
            ).fetchall()
            if rel:
                out.append("\n## Nearby (not expanded)")
                for e in rel:
                    out.append(f"- {e['src']} -{e['type']}-> {e['dst']}  ({e['st']} → {e['dt']})")
        return "\n".join(out)

    def impact(self, brick_id: str, depth: int = 5) -> list[dict]:
        """Bricks that (transitively) build on brick_id: what to re-check if it changes."""
        self._require(brick_id)
        dist = self._closure([brick_id], depth, downward=False)
        dist.pop(brick_id, None)
        if not dist:
            return []
        rows = self.conn.execute(
            f"SELECT id, title, kind FROM bricks WHERE id IN ({','.join('?' * len(dist))})", tuple(dist))
        return sorted(({**dict(r), "distance": dist[r["id"]]} for r in rows),
                      key=lambda x: (x["distance"], x["id"]))

    # -------------------------------------------------------------- staleness
    def _is_stale(self, row: sqlite3.Row) -> bool:
        if not row["source_hash"]:
            return False
        return self._hash_source(row["source"]) != row["source_hash"]

    def check_stale(self) -> list[dict]:
        out = []
        for r in self.conn.execute("SELECT * FROM bricks WHERE source_hash IS NOT NULL ORDER BY id"):
            p = self._source_file(r["source"])
            if p is None or not p.is_file():
                out.append({"id": r["id"], "source": r["source"], "reason": "source file missing"})
            elif self._is_stale(r):
                out.append({"id": r["id"], "source": r["source"], "reason": "source file changed"})
        return out

    # --------------------------------------------------------------- overview
    def overview(self, limit: int = 15) -> dict:
        c = self.conn
        kinds = {r[0]: r[1] for r in c.execute("SELECT kind, COUNT(*) FROM bricks GROUP BY kind")}
        edges = {r[0]: r[1] for r in c.execute("SELECT type, COUNT(*) FROM edges GROUP BY type")}
        foundations = [dict(r) for r in c.execute(
            """SELECT b.id, b.title, COUNT(e.src) AS built_on_by FROM bricks b
               JOIN edges e ON e.dst=b.id AND e.type IN ('builds_on','part_of')
               WHERE NOT EXISTS (SELECT 1 FROM edges x WHERE x.src=b.id AND x.type IN ('builds_on','part_of'))
               GROUP BY b.id ORDER BY built_on_by DESC, b.id LIMIT ?""", (limit,))]
        tags: dict[str, int] = {}
        for (t,) in c.execute("SELECT tags FROM bricks WHERE tags<>''"):
            for tag in t.split(","):
                tags[tag] = tags.get(tag, 0) + 1
        top_tags = sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        return {
            "bricks": sum(kinds.values()),
            "by_kind": kinds,
            "edges": edges,
            "foundations": foundations,
            "top_tags": dict(top_tags),
            "edge_types": EDGE_TYPES,
            "brick_kinds": list(BRICK_KINDS),
        }
