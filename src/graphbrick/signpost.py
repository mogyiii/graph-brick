"""Signpost: lines in the project's own files that match a topic.

A question the graph does not answer used to cost more than having no graph: ask the graph, then
search the files from scratch. get_context therefore ends with a few `file:line` hits, so a miss
is already the first file search. The index lives in memory: git-tracked text files, cut into
windows of lines, re-read when a file changes.
"""
from __future__ import annotations

import math
import re
import sqlite3
import subprocess
import time
from pathlib import Path

MAX_FILE_BYTES = 1_000_000
MAX_FILES = 5000
WINDOW, STEP = 16, 12  # lines per window; neighbours overlap, so a hit is not cut in two
MAX_CHARS = 1400       # the whole section
MAX_LINE = 200
MAX_SPOTS, PER_FILE, LINES_PER_SPOT = 6, 2, 2
MIN_SHARE = 0.4        # a window must cover this much of the query's weight...
TOP_SHARE = 0.6        # ...and this much of what the best window covers
RECHECK_SECONDS = 5.0
TEXT = {".md", ".txt", ".rst", ".cs", ".py", ".gd", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".java",
        ".kt", ".kts", ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".cc", ".swift", ".rb", ".php", ".sql", ".sh",
        ".ps1", ".cmd", ".bat", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".xml", ".html", ".css",
        ".scss", ".vue", ".svelte", ".razor", ".gradle", ".properties", ".service", ".timer", ".conf",
        ".gdshader", ".gdshaderinc", ".glsl", ".proto", ".tf", ".lua", ".dart", ".scala", ".ex", ".exs", ""}
# In Claude's context already, the graph itself, or noise that matches everything.
SKIP = re.compile(r"(^|/)(\.graphbrick|\.claude|node_modules|vendor|dist|build)/|(^|/)CLAUDE\.md$"
                  r"|(^|/)(package-lock\.json|yarn\.lock|uv\.lock|poetry\.lock)$|\.min\.(js|css)$", re.I)
MINOR = re.compile(r"(^|/)(tests?|__tests__|spec|examples?)/|(^|/)(test|smoke)_|[._-](test|spec)s?\.\w+$|changelog", re.I)
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def split_words(text: str) -> str:
    """BeamHalfWidth, BEAM_WIDTH → words that a query for 'beam' matches; the original stays too."""
    return text + " " + CAMEL.sub(" ", text).replace("_", " ") if CAMEL.search(text) or "_" in text else text


class FileIndex:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute("CREATE VIRTUAL TABLE spots USING fts5(path UNINDEXED, first UNINDEXED, name, body,"
                          " tokenize='unicode61 remove_diacritics 2')")
        self.seen: dict[str, tuple[int, int]] = {}  # path -> (mtime_ns, size)
        self.checked = 0.0

    def files(self) -> list[str]:
        try:
            out = subprocess.run(["git", "-C", str(self.root), "ls-files", "-z"], capture_output=True,
                                 stdin=subprocess.DEVNULL, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        names = [n for n in out.decode("utf-8", "replace").split("\0") if n]
        return [n for n in names if Path(n).suffix.lower() in TEXT and not SKIP.search(n)][:MAX_FILES]

    def refresh(self) -> None:
        if self.checked and time.monotonic() - self.checked < RECHECK_SECONDS:
            return
        now: dict[str, tuple[int, int]] = {}
        for name in self.files():
            try:
                s = (self.root / name).stat()
            except OSError:
                continue
            if s.st_size <= MAX_FILE_BYTES:
                now[name] = (s.st_mtime_ns, s.st_size)
        gone = [n for n, v in self.seen.items() if now.get(n) != v]
        new = [n for n, v in now.items() if self.seen.get(n) != v]
        with self.conn:
            self.conn.executemany("DELETE FROM spots WHERE path=?", [(n,) for n in gone])
            for name in new:
                self._add(name)
        self.seen = now
        self.checked = time.monotonic()

    def _add(self, name: str) -> None:
        try:
            data = (self.root / name).read_bytes()
        except OSError:
            return
        if b"\0" in data[:4096]:
            return
        lines = data.decode("utf-8", "replace").splitlines()
        title = split_words(re.sub(r"[/.\-]", " ", name))
        markdown = name.lower().endswith(".md")
        heads, head = [], ""
        for line in lines if markdown else ():
            if line.startswith("#"):
                head = line.lstrip("# ")
            heads.append(head)
        rows = []
        for i in range(0, max(len(lines), 1), STEP):
            part = lines[i:i + WINDOW]
            if any(x.strip() for x in part):
                rows.append((name, i + 1, f"{title} {heads[i]}" if markdown else title,
                             split_words("\n".join(x[:2000] for x in part))))
            if i + WINDOW >= len(lines):
                break
        self.conn.executemany("INSERT INTO spots VALUES (?,?,?,?)", rows)

    def search(self, query: str) -> list[tuple[str, int, list[tuple[int, str]]]]:
        """[(path, line, [(line number, text)])], best first."""
        from .store import coverage, fold, fts_term, query_prefixes
        self.refresh()
        terms = query_prefixes(query)
        total = self.conn.execute("SELECT COUNT(*) FROM spots").fetchone()[0]
        if not terms or not total:
            return []

        def idf(prefix: str) -> float:
            n = self.conn.execute("SELECT COUNT(*) FROM spots WHERE spots MATCH ?", (fts_term(prefix),)).fetchone()[0]
            return math.log(1 + total / (n + 0.5)) if n else 0.0

        # A word found nowhere in the files says nothing about which file is best, so it weighs 0.
        weights = [(idf(c), idf(l)) for c, l in terms]
        full = sum(max(w) for w in weights)
        if not full:
            return []

        def words(text: str) -> set[str]:
            return set(re.findall(r"[^\W_]+", fold(text)))

        match = " OR ".join(fts_term(l) for _, l in terms)
        rows = self.conn.execute("SELECT path, first, name, body FROM spots WHERE spots MATCH ?"
                                 " ORDER BY bm25(spots, 0, 0, 2.0, 1.0) LIMIT 300", (match,)).fetchall()
        scored = []
        for rank, (path, first, name, body) in enumerate(rows):
            inside, about = words(body), words(name)
            score = coverage(terms, inside | about, weights) + 0.3 * coverage(terms, about, weights)
            if coverage(terms, inside | about, weights) / full < MIN_SHARE:
                continue
            scored.append((score * (0.7 if MINOR.search(path) else 1.0) - rank * 0.002, path, first))
        scored.sort(key=lambda x: (-x[0], x[1], x[2]))

        out: list[tuple[str, int, list[tuple[int, str]]]] = []
        used: dict[str, list[int]] = {}
        for score, path, first in scored:
            if len(out) == MAX_SPOTS or score < TOP_SHARE * scored[0][0]:
                break
            near = used.setdefault(path, [])
            if len(near) == PER_FILE or any(abs(first - n) < WINDOW for n in near):
                continue
            lines = self._best_lines(path, first, terms, weights, words)
            if lines:
                near.append(first)
                out.append((path, lines[0][0], lines))
        return out

    def _best_lines(self, path, first, terms, weights, words) -> list[tuple[int, str]]:
        from .store import coverage
        try:
            text = (self.root / path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        part = [(first + i, x.strip()) for i, x in enumerate(text[first - 1:first - 1 + WINDOW]) if x.strip()]
        value = {n: coverage(terms, words(split_words(x)), weights) + (0.2 if re.search(r"\d", x) else 0)
                 for n, x in part}
        best = sorted((n for n in value if value[n] >= 1), key=lambda n: (-value[n], n))[:LINES_PER_SPOT]
        return [(n, x) for n, x in part if n in best]


def section(index: FileIndex, topic: str, max_chars: int = MAX_CHARS) -> str:
    """The text get_context adds, or '' when nothing in the files matches well enough."""
    out = ("## In the project's files (text search, best first). If the bricks above lack the answer, "
           "open these lines instead of searching again:")
    start = len(out)
    for path, _, lines in index.search(topic):
        entry = "".join(f"\n- {path}:{n}  {x[:MAX_LINE]}" if i == 0 else f"\n  :{n}  {x[:MAX_LINE]}"
                        for i, (n, x) in enumerate(lines))
        if len(out) + len(entry) > max_chars:
            break
        out += entry
    return out if len(out) > start else ""
