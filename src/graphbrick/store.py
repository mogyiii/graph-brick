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
import json
import math
import os
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from .files import BrickFileError, parse as parse_brick_file, render as render_brick_file
from .symbols import symbol_lines, symbol_text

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
# built: describes what exists. planned: a feature not built yet (milestone, design);
# hidden from search and get_context unless asked for, so it is never taken as fact.
# shelved: work done on a branch that was not merged (graphbrick shelve); found like any
# brick, so similar work does not start from scratch, but flagged: it is not in the code.
STATUSES = ("built", "planned", "shelved")

# get_context tuning
MIN_CONTEXT_CHARS = 400
HUB_MIN_DEPENDENTS = 5   # a brick this many others build on counts as a hub
HUB_PENALTY = 1.5        # hubs rank as if they were this many layers further away
OMITTED_RESERVE = 160    # room kept for the "Not shown" line
USER_MIN_REL = 0.3       # a brick building on a target joins the context if it matches the topic this well
MIN_TERM_WEIGHT = 0.05   # floor for the IDF weight of a very common query word
SEED_RATIO = 0.75        # free-text targets: hits scoring at least this share of the best
SIMILAR_MIN = 1.0        # a new brick's title matches an existing brick this well -> name it as a possible duplicate
SIMILAR_MAX = 3
DUPLICATE_OVERLAP = 0.8  # graphbrick check: this share of the shorter title's words in the other title -> one idea twice?
WEAK_MATCH = 0.35        # best hit covers less of the query weight than this -> warn: maybe not in the graph
TRUNCATED = " …[truncated; get_brick for the rest]"

# Words that carry no topic in a question (Hungarian and English, accents folded).
STOPWORDS = frozenset("""
a az egy es is hogy mi mit mik mely melyik mennyi mennyit milyen mikor miert hol hova honnan
hogyan ha nem de vagy van vannak volt lesz kell kene kellene lehet ez ezt azt ezek azok meg
mar csak mint ami amit aki ideig tart adjak adj hozza uj ra re ban ben bol
koze kozott kozul alatt felett utan elott mellett szerint nelkul miatt altal fele keresztul
the an of to in on for and or is are was be how what why when where which who do does did
with can should i my me it this that these those new add
""".split())


def fold(text: str) -> str:
    """Lowercase and strip accents (á → a, ő → o), like the FTS tokenizer does."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def query_terms(query: str) -> list[str]:
    """Topic words of a query: folded, deduplicated, without stopwords."""
    words = [w for w in re.findall(r"\w+", fold(query)) if w != "_"]
    terms = [w for w in words if w not in STOPWORDS and len(w) > 1]
    return list(dict.fromkeys(terms or words))


def query_prefixes(query: str) -> list[tuple[str, str]]:
    """(close, loose) prefixes of each topic word of a query. Hungarian suffix rules
    apply only to words written with Hungarian accents (játékosok, jelszavát): on
    English words they would cut real letters (combat → comb)."""
    accented = {fold(w) for w in re.findall(r"\w+", query.lower()) if fold(w) != w}
    return [prefixes(t, hungarian=t in accented) for t in query_terms(query)]


def stem(term: str) -> str:
    """Crude stem: drop the last letters of long words so inflected forms still match
    as a prefix. Hungarian suffixes can change the end of the stem too (jelszó →
    jelszava), so longer words lose more: jelszavat → jelsz, jelszava → jelsz, jelszot → jelsz."""
    if len(term) >= 9:
        return term[:-4]
    if len(term) == 8:
        return term[:-3]
    if len(term) >= 6:
        return term[:-2]
    if len(term) == 5:
        return term[:-1]
    return term


def brick_text(row) -> set[str]:
    """The folded words of a brick's id, title, body and tags."""
    text = " ".join(str(row[k] or "") for k in ("id", "title", "body", "tags"))
    return set(re.findall(r"\w+", fold(text.replace("-", " ").replace(",", " "))))


V_STEM = re.compile(r"^(\w{4,}?)([ao])v[aeiou]\w*$")


def v_base(term: str) -> str | None:
    """The dictionary form of a Hungarian v-stem (folded): a suffix turns a final ó/ő
    into av/ov (jelszó → jelszavát, kő → kövek), so the inflected word no longer starts
    with its own base. Returns jelszo for jelszavat, or None when the rule does not apply."""
    m = V_STEM.match(term)
    return m.group(1) + "o" if m else None


# Common Hungarian case and plural endings (folded), longest first. Stripping one gives
# a lemma-like close prefix, so the weight of a term reflects the word, not its
# inflection: jatekosok → jatekos (common), not jatekoso (rare by accident).
SUFFIXES = sorted("""
    aval evel val vel ban ben bol rol tol nak nek hoz hez nal nel kent
    jat jet ja je at et ot ok ek ak ba be ra re
""".split(), key=len, reverse=True)
MIN_LEMMA = 4


def strip_suffix(term: str) -> str | None:
    """term without one common ending, or None when none applies or too little is left."""
    for suf in SUFFIXES:
        if term.endswith(suf) and len(term) - len(suf) >= MIN_LEMMA:
            return term[: -len(suf)]
    return None


def prefixes(term: str, hungarian: bool = True) -> tuple[str, str]:
    """(close, loose) prefixes of a term: close drops one letter of a 5+ letter word,
    loose is the crude stem. A close match is strong evidence; a loose one is weaker,
    because a short stem also starts unrelated words (jatek… of jateknap / jatekos).
    For a v-stem the close prefix is the restored base (jelszavat → jelszo)."""
    lemma = strip_suffix(term) if hungarian else None
    base = (v_base(term) or (v_base(lemma) if lemma else None)) if hungarian else None
    if base:
        return base, stem(term)
    if lemma:
        return lemma, stem(term)
    return (term[:-1] if len(term) >= 5 else term), stem(term)


SHORT_TERM = 3  # terms this short must match a whole word (jwt, 100), not a prefix


def has(prefix: str, words: set[str]) -> bool:
    """Does some word start with prefix? A very short prefix must be the whole word."""
    if len(prefix) <= SHORT_TERM:
        return prefix in words
    return any(x.startswith(prefix) for x in words)


def fts_term(prefix: str) -> str:
    """The FTS5 query for one prefix, matching the rule of has()."""
    return f'"{prefix}"' if len(prefix) <= SHORT_TERM else f'"{prefix}"*'


Weights = list[tuple[float, float]]


def brick_head(row) -> set[str]:
    """The folded words of a brick's id, title and tags: what the brick is about."""
    text = " ".join(str(row[k] or "") for k in ("id", "title", "tags"))
    return set(re.findall(r"\w+", fold(text.replace("-", " ").replace(",", " "))))


TITLE_BONUS = 1.0  # a close match in the title or tags counts this much extra
TITLE_MIN_WEIGHT = 1.5  # ...for a word at least this rare: a generic one (szerver) in a title says little


def coverage(terms: list[tuple[str, str]], words: set[str], weights: Weights | None = None,
             head: set[str] | None = None) -> float:
    """Query terms found in a brick. A close match scores the close weight, a loose one
    half the loose weight. Without weights every term weighs 1. With head (see
    brick_head()), a close match there adds TITLE_BONUS times the close weight: a brick
    titled with the word is about it, one that mentions it in passing is not."""
    score = 0.0
    for i, (close, loose) in enumerate(terms):
        w_close, w_loose = weights[i] if weights else (1.0, 1.0)
        if has(close, words):
            score += w_close
            if head is not None and w_close >= TITLE_MIN_WEIGHT and has(close, head):
                score += TITLE_BONUS * w_close
        elif has(loose, words):
            score += 0.5 * w_loose
    return score


def matched(terms: list[tuple[str, str]], words: set[str]) -> int:
    """How many query terms a brick contains at all (close or loose)."""
    return sum(1 for _, loose in terms if has(loose, words))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bricks(
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'concept',
    status      TEXT NOT NULL DEFAULT 'built',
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
CREATE TABLE IF NOT EXISTS usage_log(
    id           INTEGER PRIMARY KEY,
    ts           TEXT NOT NULL,
    tool         TEXT NOT NULL,
    args         TEXT NOT NULL DEFAULT '{}',
    result_chars INTEGER NOT NULL,
    brick_ids    TEXT NOT NULL DEFAULT '',
    empty        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS brick_files(
    id   TEXT PRIMARY KEY,
    hash TEXT NOT NULL
);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS bricks_fts USING fts5(
    id UNINDEXED, title, body, tags,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


# ---------------------------------------------------------------- sources
# A brick's `source` holds one or more references, ';'-separated. Each is a URL (not tracked),
# a file ('src/a.py', 'src/a.py:42': the whole file), a Markdown section ('docs/x.md#heading')
# or a code symbol ('src/a.cs#MaxDepth': its definition and the lines that name it). source_hash keeps one
# fingerprint per reference, in the same order.
MARKDOWN = {".md", ".markdown"}
UNTRACKED = "-"
# PRAGMA user_version: 1 = whole-file hashes of anchored sources migrated,
# 2 = whole-file hashes ignore line endings (CRLF / LF)
HASH_FORMAT = 2


def split_sources(source: str | None) -> list[str]:
    return [s.strip() for s in (source or "").split(";") if s.strip()]


def norm_source(source: str | list[str] | None) -> str | None:
    if source is None or isinstance(source, str):
        return source
    return "; ".join(s.strip() for s in source if s and s.strip())


def anchor_slug(text: str) -> str:
    """GitHub-like heading anchor, accents folded: 'E.5: Look and sound' -> 'e5-look-and-sound'."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9 _-]", "", text).strip().replace(" ", "-")
    return re.sub(r"-+", "-", text)


def md_section(text: str, anchor: str) -> str | None:
    """The Markdown section whose heading matches anchor: heading to the next heading of the
    same or a higher level. The anchor may also be the start of the heading's slug, cut at a
    word ('v20-addendum' for 'v2.0 Addendum (2026-11-18) — ...'). An exact match wins, else
    the first heading that starts with it. None if no heading matches."""
    want = anchor_slug(anchor)
    lines = text.splitlines()
    headings, fence = [], False  # (line index, level, slug)
    for i, line in enumerate(lines):
        line = re.sub(r"^(?:\s{0,3}>)+", "", line)  # headings and fences may sit in a blockquote
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        m = None if fence else re.match(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if m:
            headings.append((i, len(m.group(1)), anchor_slug(m.group(2))))
    chosen = (next((h for h in headings if h[2] == want), None)
              or next((h for h in headings if h[2].startswith(want + "-")), None))
    if chosen is None:
        return None
    start, level, _ = chosen
    end = next((i for i, lv, _ in headings if i > start and lv <= level), len(lines))
    return "\n".join(lines[start:end])


def split_anchor(src: str) -> tuple[str | None, str | None]:
    """One source reference -> (path, anchor). 'src/a.py:42' -> whole file; 'docs/x.md#intro' ->
    the 'intro' section; 'src/a.cs#MaxDepth' -> the symbol MaxDepth. URLs -> (None, None):
    not tracked."""
    if re.match(r"^[a-z][a-z0-9+.-]*://", src, re.I):
        return None, None
    path, _, anchor = src.partition("#")
    path = re.sub(r":\d+(-\d+)?$", "", path.strip().strip("\"'`"))
    return path, anchor.strip().strip("\"'`") or None


def fingerprint(data: bytes, name: str, anchor: str | None, raw: bool = False,
                lines_only: bool = False) -> tuple[str | None, str]:
    """(hash, problem) of a file's content, or of its section / symbol named by anchor;
    problem: '' | 'anchor' (not in the file). Line endings do not count: a git checkout that
    turns LF into CRLF changes nothing. raw=True hashes a whole file byte for byte, as before
    HASH_FORMAT 2. lines_only=True: a symbol as before 2026-12-25, without its definition's body."""
    if anchor:
        text = data.decode("utf-8", "replace")
        suffix = Path(name).suffix.lower()
        part = (md_section(text, anchor) if suffix in MARKDOWN
                else symbol_lines(text, anchor) if lines_only else symbol_text(text, anchor, suffix))
        if part is None:
            return None, "anchor"
        data = part.encode("utf-8")
    elif not raw:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:16], ""


def is_current(recorded: str, data: bytes, name: str, anchor: str | None) -> tuple[bool, str]:
    """(does the recorded fingerprint still match, problem). A symbol fingerprint from before
    definitions were covered counts as long as the lines naming the symbol are the same: such a
    brick is not outdated just because graphbrick now looks at more."""
    now, problem = fingerprint(data, name, anchor)
    if now is None or now == recorded:
        return now is not None, problem
    return is_lines_only(recorded, data, name, anchor), ""


def is_lines_only(recorded: str, data: bytes, name: str, anchor: str | None) -> bool:
    """Is this an up-to-date symbol fingerprint of the old kind, blind to the body?"""
    if not anchor or Path(name).suffix.lower() in MARKDOWN:
        return False
    return (fingerprint(data, name, anchor, lines_only=True)[0] == recorded
            != fingerprint(data, name, anchor)[0])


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
    def __init__(self, db_path: str | Path = ":memory:", root: str | Path | None = None,
                 bricks_dir: str | Path | None = None):
        self.db_path = str(db_path)
        self.root = Path(root) if root else Path.cwd()
        # Brick files (one per brick, the form the graph takes in git). Used once the folder
        # exists; the database is then a local index that sync() keeps up with the files.
        if bricks_dir is None and self.db_path != ":memory:":
            bricks_dir = Path(self.db_path).parent / "bricks"
        self.bricks_dir = Path(bricks_dir) if bricks_dir else None
        self._signature: list | None = None  # folder listing at the last sync
        self.sync_problems: list[str] = []
        # Called with a brick's would-be fields before every write; returns problems that
        # refuse it (the global wall uses this to keep project names out).
        self.write_guard = None
        self._lock = threading.RLock()
        self.match_strength: float | None = None  # see resolve()
        self.last_ids: list[str] | None = None  # bricks the last read call returned, for the usage log
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(_SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(bricks)")}
        if "status" not in cols:  # database from before planned bricks
            self.conn.execute("ALTER TABLE bricks ADD COLUMN status TEXT NOT NULL DEFAULT 'built'")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            self._migrate_hashes()  # its new hashes already ignore line endings
        elif version < 2:
            self._migrate_line_endings()
        try:
            self.conn.executescript(_FTS_SCHEMA)
            self.fts = True
        except sqlite3.OperationalError:  # SQLite built without FTS5
            self.fts = False
        self.conn.commit()
        self.sync()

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

    def _source_path(self, src: str) -> tuple[Path | None, str | None]:
        """One source reference -> (local file, anchor); see split_anchor()."""
        path, anchor = split_anchor(src)
        if path is None:
            return None, None
        p = Path(path)
        return p if p.is_absolute() else self.root / p, anchor

    def _fingerprint(self, src: str, raw: bool = False) -> tuple[str | None, str]:
        """(hash, problem) of one source. hash None = nothing to track;
        problem: '' | 'missing' (no such file) | 'anchor' (section / symbol not in the file)."""
        p, anchor = self._source_path(src)
        if p is None:
            return None, ""
        if not p.is_file():
            return None, "missing"
        return fingerprint(p.read_bytes(), p.name, anchor, raw)

    def _hash_source(self, source: str | None) -> str | None:
        """Fingerprints of a brick's sources, ';'-joined in source order ('-' = not tracked)."""
        hashes = [self._fingerprint(s)[0] for s in split_sources(source)]
        if not any(hashes):
            return None
        return ";".join(h or UNTRACKED for h in hashes)

    def _legacy_hash(self, source: str | None) -> str | None:
        """Fingerprint as stored before anchors and lists: the whole file of the one source."""
        if not source or re.match(r"^[a-z][a-z0-9+.-]*://", source, re.I):
            return None
        path = re.sub(r":\d+(-\d+)?$", "", re.sub(r"#.*$", "", source))
        p = Path(path) if Path(path).is_absolute() else self.root / path
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.is_file() else None

    def _migrate_hashes(self) -> None:
        """Move whole-file hashes of anchored sources to section / symbol hashes, but only
        where the brick was up to date: a stale brick stays stale."""
        done = False
        with self.conn:
            for r in self.conn.execute("SELECT id, source, source_hash FROM bricks"
                                       " WHERE source_hash IS NOT NULL").fetchall():
                legacy = self._legacy_hash(r["source"])
                if legacy is None:
                    continue
                done = True
                new = self._hash_source(r["source"])
                if legacy == r["source_hash"] and new and new != legacy:
                    self.conn.execute("UPDATE bricks SET source_hash=? WHERE id=?", (new, r["id"]))
            has_rows = self.conn.execute("SELECT 1 FROM bricks WHERE source_hash IS NOT NULL").fetchone()
            if done or not has_rows:  # files not found (wrong root?): try again next time
                self.conn.execute(f"PRAGMA user_version = {HASH_FORMAT}")

    def _migrate_line_endings(self) -> None:
        """Re-hash whole-file sources so line endings do not count, one source at a time and
        only where the stored hash still matched the file: a changed file stays changed."""
        found = False
        with self.conn:
            rows = self.conn.execute("SELECT id, source, source_hash FROM bricks"
                                     " WHERE source_hash IS NOT NULL").fetchall()
            for r in rows:
                sources, stored = split_sources(r["source"]), r["source_hash"].split(";")
                if len(sources) != len(stored):
                    continue
                new = list(stored)
                for i, src in enumerate(sources):
                    old, _ = self._fingerprint(src, raw=True)
                    if old is None:
                        continue
                    found = True
                    if old == stored[i]:
                        new[i] = self._fingerprint(src)[0] or old
                if new != stored:
                    self.conn.execute("UPDATE bricks SET source_hash=? WHERE id=?", (";".join(new), r["id"]))
            if found or not rows:  # files not found (wrong root?): try again next time
                self.conn.execute(f"PRAGMA user_version = {HASH_FORMAT}")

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

    # ------------------------------------------------------------ brick files
    def files_on(self) -> bool:
        return self.bricks_dir is not None and self.bricks_dir.is_dir()

    @staticmethod
    def _text_hash(data: bytes) -> str:
        return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()[:16]

    def _write_file(self, brick_id: str) -> None:
        """Write one brick's file from the database (or remove it if the brick is gone)."""
        if not self.files_on():
            return
        self._signature = None  # the folder changed under the last listing
        path = self.bricks_dir / f"{brick_id}.md"
        row = self.conn.execute("SELECT * FROM bricks WHERE id=?", (brick_id,)).fetchone()
        if row is None:
            path.unlink(missing_ok=True)
            self.conn.execute("DELETE FROM brick_files WHERE id=?", (brick_id,))
            return
        edges = [(r["type"], r["dst"], r["note"]) for r in self.conn.execute(
            "SELECT type, dst, note FROM edges WHERE src=?", (brick_id,))]
        data = render_brick_file(dict(row), edges).encode("utf-8")
        if not path.is_file() or self._text_hash(path.read_bytes()) != self._text_hash(data):
            path.write_bytes(data)
        self.conn.execute("INSERT INTO brick_files(id, hash) VALUES (?,?)"
                          " ON CONFLICT(id) DO UPDATE SET hash=excluded.hash", (brick_id, self._text_hash(data)))

    def _write_files(self, ids) -> None:
        with self.conn:
            for brick_id in dict.fromkeys(ids):
                self._write_file(brick_id)

    def sync(self) -> bool:
        """Bring the database up to date with the brick files (after a git pull, merge,
        checkout...). Cheap when nothing changed: one folder listing. True if it reloaded."""
        if not self.files_on():
            return False
        with self._lock:
            listing = sorted((e.name, e.stat().st_mtime_ns, e.stat().st_size)
                             for e in os.scandir(self.bricks_dir) if e.name.endswith(".md") and e.is_file())
            if listing == self._signature:
                return False
            known = dict(self.conn.execute("SELECT id, hash FROM brick_files").fetchall())
            in_db = {r[0] for r in self.conn.execute("SELECT id FROM bricks")}
            on_disk = {name[:-3] for name, _, _ in listing}
            unwritten = in_db - set(known) - on_disk
            if unwritten:  # bricks from before files were used: write them out first
                self._write_files(sorted(unwritten))
                self._signature = None
                return self.sync() or True
            texts = {}
            for name, _, _ in listing:
                texts[name[:-3]] = (self.bricks_dir / name).read_bytes()
            hashes = {i: self._text_hash(b) for i, b in texts.items()}
            if hashes == known:
                self._signature = listing
                return False
            self._reload(texts, hashes, known)
            self._signature = listing
            return True

    def _reload(self, texts: dict[str, bytes], hashes: dict[str, str], known: dict[str, str]) -> None:
        problems, parsed = [], {}
        for brick_id, data in sorted(texts.items()):
            try:
                parsed[brick_id] = parse_brick_file(data.decode("utf-8", "replace"), tuple(EDGE_TYPES))
            except BrickFileError as e:
                problems.append(f"{brick_id}.md: {e} (the brick keeps its last good version)")
        now = _now()
        with self.conn:
            for brick_id in set(known) - set(texts):  # file deleted (by a pull, or by hand)
                self.conn.execute("DELETE FROM bricks WHERE id=?", (brick_id,))
                self.conn.execute("DELETE FROM brick_files WHERE id=?", (brick_id,))
                if self.fts:
                    self.conn.execute("DELETE FROM bricks_fts WHERE id=?", (brick_id,))
            for brick_id, (b, _) in parsed.items():
                if known.get(brick_id) == hashes[brick_id]:
                    continue
                if b["kind"] not in BRICK_KINDS:
                    problems.append(f"{brick_id}.md: unknown kind '{b['kind']}'")
                if b["status"] not in STATUSES:
                    problems.append(f"{brick_id}.md: unknown status '{b['status']}'")
                self.conn.execute(
                    "INSERT INTO bricks(id,title,kind,status,body,tags,source,source_hash,created_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,"
                    " kind=excluded.kind, status=excluded.status, body=excluded.body, tags=excluded.tags,"
                    " source=excluded.source, source_hash=excluded.source_hash, version=version+1,"
                    " updated_at=excluded.updated_at",
                    (brick_id, b["title"], b["kind"], b["status"], b["body"], b["tags"], b["source"],
                     b["source_hash"], now, now))
                self._fts_sync(brick_id)
                self.conn.execute("INSERT INTO brick_files(id, hash) VALUES (?,?)"
                                  " ON CONFLICT(id) DO UPDATE SET hash=excluded.hash", (brick_id, hashes[brick_id]))
            # Edges live in the files of their source bricks: rebuild them all, so an edge to a
            # brick that only arrives later (another pull) appears then.
            failed = set(texts) - set(parsed)
            self.conn.execute(f"DELETE FROM edges WHERE src NOT IN ({','.join('?' * len(failed))})",
                              tuple(failed))
            ids = {r[0] for r in self.conn.execute("SELECT id FROM bricks")}
            for src, (_, edges) in parsed.items():
                for type_, dst, note in edges:
                    if dst == src:
                        problems.append(f"{src}.md: links to itself ({type_})")
                    elif dst not in ids:
                        problems.append(f"{src}.md: {type_} -> '{dst}', no such brick")
                    else:
                        self.conn.execute("INSERT OR REPLACE INTO edges(src,dst,type,note) VALUES (?,?,?,?)",
                                          (src, dst, type_, note))
        self.sync_problems = problems

    def check(self) -> dict:
        """Problems a merge can leave behind: unreadable files, links to missing bricks,
        cycles in the wall, likely duplicates, and bricks whose sources changed."""
        self._signature = None
        self.sync()
        errors = list(self.sync_problems)
        graph: dict[str, list[str]] = {}
        for r in self.conn.execute(f"SELECT src, dst FROM edges WHERE type IN ({','.join('?' * len(STRUCTURAL))})"
                                   " ORDER BY src, dst", STRUCTURAL):
            graph.setdefault(r[0], []).append(r[1])
        state: dict[str, int] = {}
        cycles = []

        def visit(node: str, path: list[str]) -> None:
            state[node] = 1
            for nxt in graph.get(node, []):
                if state.get(nxt) == 1:
                    cycles.append(path[path.index(nxt):] + [nxt] if nxt in path else [node, nxt])
                elif nxt not in state:
                    visit(nxt, path + [nxt])
            state[node] = 2

        for node in sorted(graph):
            if node not in state:
                visit(node, [node])
        errors += [f"cycle in builds_on / part_of: {' -> '.join(c)}" for c in cycles]
        # Likely duplicates (two branches wrote up the same idea): nearly the same title words,
        # and no edge says the writer knew about both (supersedes, related...).
        words = {r["id"]: {stem(w) for w in query_terms(r["title"])}
                 for r in self.conn.execute("SELECT id, title FROM bricks")}
        linked = {tuple(sorted(e)) for e in self.conn.execute("SELECT src, dst FROM edges")}
        ids = sorted(words)
        duplicates = [f"{a} ~ {b}" for i, a in enumerate(ids) for b in ids[i + 1:]
                      if min(len(words[a]), len(words[b])) >= 2 and (a, b) not in linked
                      and len(words[a] & words[b]) / min(len(words[a]), len(words[b])) >= DUPLICATE_OVERLAP]
        return {"errors": errors, "possible_duplicates": duplicates, "stale": self.check_stale()}

    # ----------------------------------------------------------------- bricks
    def upsert_brick(
        self,
        title: str | None = None,
        body: str | None = None,
        *,
        id: str | None = None,
        kind: str | None = None,
        tags: str | list[str] | None = None,
        source: str | list[str] | None = None,
        builds_on: list[str] | None = None,
        part_of: list[str] | None = None,
        status: str | None = None,
    ) -> dict:
        """Create a brick, or update the given fields of an existing one."""
        source = norm_source(source)
        self.sync()
        with self._lock, self.conn:
            if kind is not None and kind not in BRICK_KINDS:
                raise BrickError(f"Unknown kind '{kind}'. Use one of: {', '.join(BRICK_KINDS)}")
            if status is not None and status not in STATUSES:
                raise BrickError(f"Unknown status '{status}'. Use one of: {', '.join(STATUSES)}")
            brick_id = id or (slugify(title) if title else None)
            if not brick_id:
                raise BrickError("Give either an id (to update) or a title (to create).")
            existing = self.conn.execute("SELECT * FROM bricks WHERE id=?", (brick_id,)).fetchone()
            if self.write_guard:
                merged = dict(existing) if existing else {}
                merged.update({k: v for k, v in {"id": brick_id, "title": title, "body": body,
                               "tags": _norm_tags(tags) if tags is not None else None,
                               "source": source}.items() if v is not None})
                problems = self.write_guard(merged)
                if problems:
                    raise BrickError("Refused: " + " ".join(problems))
            now = _now()
            if existing is None:
                if not title:
                    raise BrickError(f"No brick '{brick_id}' yet; a title is needed to create it.")
                self.conn.execute(
                    "INSERT INTO bricks(id,title,kind,status,body,tags,source,source_hash,created_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (brick_id, title, kind or "concept", status or "built", body or "", _norm_tags(tags),
                     source, self._hash_source(source), now, now),
                )
                created = True
            else:
                fields = {
                    "title": title, "kind": kind, "body": body,
                    "tags": _norm_tags(tags) if tags is not None else None,
                    "source": source, "status": status,
                }
                fields = {k: v for k, v in fields.items() if v is not None}
                if source is not None or (set(fields) - {"status"} and existing["source"]):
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
            self._write_file(brick_id)
            row = self.conn.execute("SELECT id, version FROM bricks WHERE id=?", (brick_id,)).fetchone()
            out = {"id": row["id"], "version": row["version"], "created": created}
            if created:
                similar = self._similar(brick_id, title)
                if similar:
                    out["similar"] = similar
                    out["note"] = ("Existing bricks look like this one (planned ones too). If one of them"
                                   " covers the same idea, update it (same id; a built plan -> status=built)"
                                   " and delete this new brick.")
            if source is not None:
                untracked = self.source_problems(source)
                if untracked:
                    out["untracked_sources"] = untracked
            return out

    def source_problems(self, source: str | list[str] | None) -> list[str]:
        """Local sources that cannot be tracked for staleness, each with the reason."""
        out = []
        for src in split_sources(norm_source(source)):
            p, anchor = self._source_path(src)
            if p is None:
                continue  # URL: not tracked on purpose
            if p.is_dir():
                out.append(f"{src}: a folder, not tracked. List the files that matter instead"
                           " (file, file#Symbol or doc.md#section).")
            elif not p.is_file():
                out.append(f"{src}: no such file (paths are relative to the project root). Fix the path.")
            elif anchor and self._fingerprint(src)[1] == "anchor":
                out.append(f"{src}: no Markdown heading / no line naming '{anchor}' in the file. Fix the anchor.")
        return out

    def _similar(self, brick_id: str, title: str) -> list[dict]:
        """Bricks whose text matches a new brick's title strongly: likely duplicates."""
        hits, _ = self._search_scored(title, SIMILAR_MAX + 1, include_planned=True)
        out = []
        for h in hits:
            if h["id"] != brick_id and h["strength"] >= SIMILAR_MIN:
                status = self.conn.execute("SELECT status FROM bricks WHERE id=?", (h["id"],)).fetchone()[0]
                out.append({"id": h["id"], "title": h["title"], "status": status})
        return out[:SIMILAR_MAX]

    def get_brick(self, brick_id: str) -> dict:
        row = self._require(brick_id)
        out = dict(row)
        out["out_edges"] = [dict(r) for r in self.conn.execute(
            "SELECT e.type, e.dst AS id, b.title, e.note FROM edges e JOIN bricks b ON b.id=e.dst"
            " WHERE e.src=? ORDER BY e.type, e.dst", (brick_id,))]
        out["in_edges"] = [dict(r) for r in self.conn.execute(
            "SELECT e.type, e.src AS id, b.title, e.note FROM edges e JOIN bricks b ON b.id=e.src"
            " WHERE e.dst=? ORDER BY e.type, e.src", (brick_id,))]
        self.last_ids = [brick_id]
        return out

    def delete_brick(self, brick_id: str) -> dict:
        self.sync()
        with self._lock, self.conn:
            self._require(brick_id)
            dependents = [r[0] for r in self.conn.execute(
                "SELECT src FROM edges WHERE dst=? AND type IN (?,?)", (brick_id, *STRUCTURAL))]
            linking = [r[0] for r in self.conn.execute("SELECT DISTINCT src FROM edges WHERE dst=?", (brick_id,))]
            self.conn.execute("DELETE FROM bricks WHERE id=?", (brick_id,))
            if self.fts:
                self.conn.execute("DELETE FROM bricks_fts WHERE id=?", (brick_id,))
            for src in [brick_id, *linking]:  # their files listed an edge to it
                self._write_file(src)
            return {"deleted": brick_id, "orphaned_dependents": dependents}

    def list_bricks(self, kind: str | None = None, tag: str | None = None, limit: int = 50,
                    status: str | None = None) -> list[dict]:
        sql, args = "SELECT id, title, kind, status, tags FROM bricks WHERE 1=1", []
        if status:
            sql += " AND status=?"
            args.append(status)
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
        self.sync()
        with self._lock, self.conn:
            self._link(src, dst, type, note)
            self._write_file(src)
            return {"linked": f"{src} -{type}-> {dst}"}

    def unlink(self, src: str, dst: str, type: str | None = None) -> dict:
        self.sync()
        with self._lock, self.conn:
            if type:
                cur = self.conn.execute("DELETE FROM edges WHERE src=? AND dst=? AND type=?", (src, dst, type))
            else:
                cur = self.conn.execute("DELETE FROM edges WHERE src=? AND dst=?", (src, dst))
            if cur.rowcount:
                self._write_file(src)
            return {"removed": cur.rowcount}

    # ----------------------------------------------------------------- search
    def _search_scored(self, query: str, limit: int, include_planned: bool = False) -> tuple[list[dict], int]:
        """Hits ranked by how many query terms they cover, then by bm25. Returns (hits, n_terms).

        Each hit carries `covered` (see coverage()). Terms are matched as prefixes, so an
        inflected word still finds its brick (jelszó / jelszót / jelszava).
        """
        terms = query_prefixes(query)
        if not terms:
            return [], 0
        if self.fts:
            match = " OR ".join(fts_term(loose) for _, loose in terms)
            rows = self.conn.execute(
                "SELECT b.id, b.title, b.kind, b.status, b.body, b.tags,"
                " snippet(bricks_fts, 2, '[', ']', '…', 12) AS snippet,"
                " bm25(bricks_fts, 0, 5.0, 1.0, 3.0) AS rank"
                " FROM bricks_fts JOIN bricks b ON b.id = bricks_fts.id"
                " WHERE bricks_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, max(200, limit * 5)),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, title, kind, status, body, tags, substr(body,1,80) AS snippet, 0 AS rank FROM bricks"
            ).fetchall()
        weights = self._term_weights(terms, None if self.fts else rows)
        hits = []
        for r in rows:
            if r["status"] == "planned" and not include_planned:
                continue
            words = brick_text(r)
            covered = coverage(terms, words, weights, brick_head(r))
            if covered:
                hits.append({"id": r["id"], "title": r["title"], "kind": r["kind"],
                             "snippet": r["snippet"], "covered": covered,
                             "terms": matched(terms, words), "_rank": r["rank"]})
                if r["status"] != "built":
                    hits[-1]["status"] = r["status"]
        hits.sort(key=lambda h: (-h["covered"], h["_rank"], h["id"]))
        total = sum(w for w, _ in weights) or 1.0
        for h in hits:
            del h["_rank"]
            # Share of the query's weight the hit covers; above 1 with title matches.
            h["strength"] = h["covered"] / total
        return hits[:limit], len(terms)

    def _term_weights(self, terms: list[tuple[str, str]], rows=None) -> Weights:
        """IDF weights (close, loose) of each query term: a word that few bricks contain
        says more about the topic than one that nearly all contain (kliens, szerver…).
        The loose stem gets its own weight, because it can be far more common than the
        exact form (tarolj… is rare, tarol… is everywhere)."""
        n = self.conn.execute("SELECT COUNT(*) FROM bricks").fetchone()[0]

        def idf(prefix: str) -> float:
            if rows is None:
                df = self.conn.execute(
                    "SELECT COUNT(*) FROM bricks_fts WHERE bricks_fts MATCH ?", (fts_term(prefix),)).fetchone()[0]
            else:
                df = sum(1 for r in rows if has(prefix, brick_text(r)))
            return max(math.log((n + 1) / (df + 0.5)), MIN_TERM_WEIGHT)

        return [(idf(close), idf(loose)) for close, loose in terms]

    def search(self, query: str, limit: int = 10, include_planned: bool = False) -> list[dict]:
        hits, n = self._search_scored(query, limit, include_planned)
        for h in hits:
            h["score"] = round(h.pop("covered"), 2)
            h["strength"] = round(h["strength"], 2)
            h["matched"] = f"{h.pop('terms')}/{n} terms"
        self.last_ids = [h["id"] for h in hits]
        return hits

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

    def resolve(self, target: str, max_seeds: int = 3, include_planned: bool = False) -> list[str]:
        """A brick id as is (planned or not); for free text, the hits that cover the most query terms."""
        self.match_strength = None
        if self._exists(target):
            return [target]
        hits, _ = self._search_scored(target, limit=10, include_planned=include_planned)
        if not hits:
            return []
        self.match_strength = hits[0]["strength"]
        best = hits[0]["covered"]
        return [h["id"] for h in hits if h["covered"] >= SEED_RATIO * best][:max_seeds]

    def _dependents_count(self, ids) -> dict[str, int]:
        q = ",".join("?" * len(ids))
        return {r[0]: r[1] for r in self.conn.execute(
            f"SELECT dst, COUNT(*) FROM edges WHERE type IN ({','.join('?' * len(STRUCTURAL))})"
            f" AND dst IN ({q}) GROUP BY dst", (*STRUCTURAL, *ids))}

    def get_context(
        self,
        target: str,
        depth: int = 3,
        max_chars: int = 6000,
        include_related: bool = True,
        include_planned: bool = False,
        id_prefix: str = "",
        heading: str | None = None,
        warn_weak: bool = True,
    ) -> str:
        """Minimal, foundations-first context for a brick id or a free-text topic.

        The whole answer stays within max_chars. Full text goes to the bricks that matter
        most: the targets, then prerequisites ranked by closeness and by how well they
        match the topic. Hubs (bricks that many others build on, like a project overview)
        are pushed back, because nearly every query reaches them. Bricks that do not fit
        are listed by id only. Planned bricks (not built yet) are left out unless
        include_planned is set or the target names one by id.
        """
        max_chars = max(max_chars, MIN_CONTEXT_CHARS)
        seeds = self.resolve(target, include_planned=include_planned)
        if not seeds:
            self.last_ids = []
            return f"Nothing found for '{target}'. Try search() with other words, or overview()."
        seed_rank = {b: i for i, b in enumerate(seeds)}
        dist = self._closure(seeds, depth, downward=True)
        # Bricks that build directly on a target (login-flow on password-hashing) are
        # candidates too: they show the target in use. They stay only if they match the topic.
        sq = ",".join("?" * len(seeds))
        users = {r["src"] for r in self.conn.execute(
            f"SELECT src FROM edges WHERE type IN ({','.join('?' * len(STRUCTURAL))}) AND dst IN ({sq})",
            (*STRUCTURAL, *seeds))} - set(dist)
        ph = ",".join("?" * (len(dist) + len(users)))
        rows = {r["id"]: r for r in self.conn.execute(
            f"SELECT * FROM bricks WHERE id IN ({ph})", (*dist, *users))}
        if not include_planned:
            for bid in [b for b, r in rows.items() if r["status"] == "planned" and dist.get(b) != 0]:
                del rows[bid]
                dist.pop(bid, None)
                users.discard(bid)

        # Relevance of every brick in the closure to the topic (0..1).
        topic = rows[target]["title"] + " " + rows[target]["tags"] if target in rows else target
        terms = query_prefixes(topic)
        weights = self._term_weights(terms, None if self.fts else list(rows.values())) if terms else []
        total = sum(w for w, _ in weights) or 1.0
        rel = {bid: coverage(terms, brick_text(rows[bid]), weights) / total for bid in rows}
        users = {u for u in users if rel[u] >= USER_MIN_REL}
        dist.update({u: 1 for u in users})
        ph = ",".join("?" * len(dist))
        dependents = self._dependents_count(tuple(dist))

        def priority(bid: str) -> tuple:
            if dist[bid] == 0:
                return (-1.0, seed_rank[bid], bid)
            hub = HUB_PENALTY if dependents.get(bid, 0) >= HUB_MIN_DEPENDENTS else 0.0
            return (dist[bid] + hub - rel[bid], 0, bid)

        superseded = {r["dst"]: r["src"] for r in self.conn.execute(
            f"SELECT src, dst FROM edges WHERE type='supersedes' AND dst IN ({ph})", tuple(dist))}
        stale = {bid for bid in dist if self._is_stale(rows[bid])}

        def block(bid: str) -> str:
            r = rows[bid]
            flags = []
            if dist[bid] == 0:
                flags.append("TARGET")
            if r["status"] == "planned":
                flags.append("PLANNED, not built yet")
            if r["status"] == "shelved":
                flags.append("SHELVED, on an unmerged branch, not in the code")
            if bid in users:
                flags.append("builds on the target")
            if bid in superseded:
                flags.append(f"OUTDATED, superseded by {superseded[bid]}")
            if bid in stale:
                flags.append("SOURCE CHANGED, may be stale")
            flag = f" [{'; '.join(flags)}]" if flags else ""
            lines = [f"\n## {r['title']} ({id_prefix}{bid}, {r['kind']}){flag}"]
            if r["body"]:
                lines.append(r["body"])
            if r["source"]:
                lines.append(f"source: {r['source']}")
            return "\n".join(lines)

        header = heading or (f"# Context for: {target}\n"
                             f"{len(dist)} bricks (depth <= {depth}); full text for the most relevant, foundations first.")
        strength = self.match_strength
        if warn_weak and strength is not None and strength < WEAK_MATCH:
            header += (f"\nWEAK MATCH: the best brick covers only {strength:.0%} of the query. The answer"
                       " is probably not in the graph: say so rather than guess, or search other words.")
        ranked = sorted(dist, key=priority)
        blocks: dict[str, str] = {}
        used = len(header)
        for i, bid in enumerate(ranked):
            text = block(bid)
            reserve = OMITTED_RESERVE if i < len(ranked) - 1 else 0
            if used + 1 + len(text) + reserve <= max_chars:
                blocks[bid] = text
                used += 1 + len(text)
            elif not blocks and dist[bid] == 0:
                # The target alone is over budget: cut it rather than return nothing.
                room = max_chars - used - 1 - reserve - len(TRUNCATED)
                blocks[bid] = text[:max(room, 0)] + TRUNCATED
                used += 1 + len(blocks[bid])
            elif len(text) <= max_chars // 2:
                # Stop here: filling the rest with lower-ranked bricks would show a less
                # relevant brick (often a hub) in full while this one is left out.
                # Only an unusually large brick is skipped over.
                break

        order = self._foundations_first(set(blocks), dist)
        out = header + "".join("\n" + blocks[b] for b in order)

        def fit(line: str) -> bool:
            nonlocal out
            if len(out) + 1 + len(line) <= max_chars:
                out += "\n" + line
                return True
            return False

        omitted = [b for b in ranked if b not in blocks]
        if omitted:
            prefix = "\n## Not shown (get_brick to read): "
            shown: list[str] = []
            for k, bid in enumerate(omitted):
                rest = len(omitted) - k - 1
                tail = f", +{rest} more" if rest else ""
                if len(out) + 1 + len(prefix) + len(", ".join(shown + [id_prefix + bid])) + len(tail) > max_chars:
                    break
                shown.append(id_prefix + bid)
            more = len(omitted) - len(shown)
            fit(prefix + ", ".join(shown) + (f", +{more} more" if more and shown else f"{more} bricks" if more else ""))

        if include_related:
            q = ",".join("?" * len(seeds))
            rel_edges = self.conn.execute(
                f"""SELECT e.type, e.src, e.dst FROM edges e
                    WHERE (e.src IN ({q}) OR e.dst IN ({q}))
                      AND NOT (e.type IN ('builds_on','part_of') AND e.src IN ({q}))
                      AND (? OR NOT EXISTS (SELECT 1 FROM bricks p WHERE p.id IN (e.src, e.dst)
                                            AND p.status = 'planned' AND p.id NOT IN ({q})))
                    ORDER BY e.type, e.src, e.dst LIMIT 30""",
                (*seeds, *seeds, *seeds, int(include_planned), *seeds),
            ).fetchall()
            if rel_edges and fit("\n## Nearby (not expanded)"):
                for e in rel_edges:
                    if e["src"] in blocks and e["dst"] in blocks:
                        continue  # both shown in full: the edge says nothing new
                    if not fit(f"- {id_prefix}{e['src']} -{e['type']}-> {id_prefix}{e['dst']}"):
                        break
        self.last_ids = list(blocks)
        return out

    def impact(self, brick_id: str, depth: int = 5) -> list[dict]:
        """Bricks that (transitively) build on brick_id: what to re-check if it changes."""
        self._require(brick_id)
        dist = self._closure([brick_id], depth, downward=False)
        dist.pop(brick_id, None)
        if not dist:
            self.last_ids = []
            return []
        rows = self.conn.execute(
            f"SELECT id, title, kind FROM bricks WHERE id IN ({','.join('?' * len(dist))})", tuple(dist))
        out = sorted(({**dict(r), "distance": dist[r["id"]]} for r in rows),
                     key=lambda x: (x["distance"], x["id"]))
        self.last_ids = [x["id"] for x in out]
        return out

    # ------------------------------------------------------------------ usage
    def log_usage(self, tool: str, args: dict, result: str, brick_ids: list[str] | None) -> None:
        """Record one tool call: what was asked, how big the answer was, which bricks it gave."""
        empty = (result.startswith(("Nothing found", "Error:")) or result.strip() in ("[]", "{}")
                 or brick_ids == [])
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO usage_log(ts, tool, args, result_chars, brick_ids, empty) VALUES (?,?,?,?,?,?)",
                (_now(), tool, json.dumps(args, ensure_ascii=False, default=str), len(result),
                 ",".join(brick_ids or []), int(empty)),
            )

    def usage_stats(self, days: int | None = None, limit: int = 10) -> dict:
        """What the log says about real use: calls per tool, answer sizes, popular and
        never-served bricks, and queries that found nothing."""
        where, args = "", []
        if days:
            cutoff = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - days * 86400, timezone.utc)
            where, args = "WHERE ts >= ?", [cutoff.isoformat(timespec="seconds")]
        rows = self.conn.execute(f"SELECT * FROM usage_log {where} ORDER BY id", args).fetchall()
        by_tool: dict[str, dict] = {}
        served: dict[str, int] = {}
        for r in rows:
            t = by_tool.setdefault(r["tool"], {"calls": 0, "chars": 0, "empty": 0})
            t["calls"] += 1
            t["chars"] += r["result_chars"]
            t["empty"] += r["empty"]
            if r["tool"] in ("get_context", "get_brick"):
                for bid in filter(None, r["brick_ids"].split(",")):
                    served[bid] = served.get(bid, 0) + 1
        for t in by_tool.values():
            t["avg_chars"] = round(t["chars"] / t["calls"])
        all_ids = [r[0] for r in self.conn.execute("SELECT id FROM bricks ORDER BY id")]
        never = [b for b in all_ids if b not in served]
        empties = [json.loads(r["args"]) | {"tool": r["tool"]} for r in rows
                   if r["empty"] and r["tool"] in ("get_context", "search")][-limit:]
        return {
            "calls": len(rows),
            "since": rows[0]["ts"] if rows else None,
            "by_tool": by_tool,
            "most_served": sorted(served.items(), key=lambda kv: (-kv[1], kv[0]))[:limit],
            "never_served": {"count": len(never), "ids": never[:limit * 2]},
            "empty_queries": empties,
        }

    # -------------------------------------------------------------- staleness
    def _stale_reasons(self, row: sqlite3.Row) -> list[tuple[str, str]]:
        """(source, reason) for each source of the brick that changed since it was written."""
        if not row["source_hash"]:
            return []
        srcs, olds = split_sources(row["source"]), row["source_hash"].split(";")
        if len(srcs) != len(olds):
            return [(row["source"], "source list changed")]
        out = []
        for src, old in zip(srcs, olds):
            if old == UNTRACKED:
                continue
            p, anchor = self._source_path(src)
            if p is None:
                continue
            if not p.is_file():
                out.append((src, "source file missing"))
                continue
            current, problem = is_current(old, p.read_bytes(), p.name, anchor)
            if problem == "anchor":
                out.append((src, "section / symbol not found"))
            elif not current:
                out.append((src, "section changed" if anchor else "source file changed"))
        return out

    def lines_only_symbols(self) -> list[tuple[str, str]]:
        """(brick id, source) of the up-to-date symbol fingerprints from before definitions were
        covered: a change inside such a function goes unnoticed until it gets the new kind."""
        out = []
        for r in self.conn.execute("SELECT id, source, source_hash FROM bricks"
                                   " WHERE source_hash IS NOT NULL ORDER BY id").fetchall():
            srcs, olds = split_sources(r["source"]), r["source_hash"].split(";")
            for src, old in zip(srcs, olds) if len(srcs) == len(olds) else ():
                p, anchor = self._source_path(src)
                if p is not None and anchor and p.is_file() and is_lines_only(old, p.read_bytes(), p.name, anchor):
                    out.append((r["id"], src))
        return out

    def refresh_source(self, brick_id: str, source: str) -> None:
        """Give one source of a brick the fingerprint of the file as it is now; the brick and
        its other fingerprints stay as they are."""
        with self._lock, self.conn:
            row = self._require(brick_id)
            srcs, hashes = split_sources(row["source"]), row["source_hash"].split(";")
            new = self._fingerprint(source)[0]
            if new and source in srcs:
                hashes[srcs.index(source)] = new
                self.conn.execute("UPDATE bricks SET source_hash=? WHERE id=?", (";".join(hashes), brick_id))
                self._write_file(brick_id)

    def _is_stale(self, row: sqlite3.Row) -> bool:
        return bool(self._stale_reasons(row))

    def check_stale(self) -> list[dict]:
        out = []
        for r in self.conn.execute("SELECT * FROM bricks WHERE source_hash IS NOT NULL ORDER BY id"):
            reasons = self._stale_reasons(r)
            if reasons:
                out.append({"id": r["id"], "source": "; ".join(s for s, _ in reasons),
                            "reason": "; ".join(dict.fromkeys(x for _, x in reasons))})
        return out

    # --------------------------------------------------------------- overview
    def overview(self, limit: int = 15) -> dict:
        c = self.conn
        kinds = {r[0]: r[1] for r in c.execute("SELECT kind, COUNT(*) FROM bricks GROUP BY kind")}
        statuses = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM bricks GROUP BY status")}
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
            "by_status": statuses,
            "edges": edges,
            "foundations": foundations,
            "top_tags": dict(top_tags),
            "edge_types": EDGE_TYPES,
            "brick_kinds": list(BRICK_KINDS),
        }
