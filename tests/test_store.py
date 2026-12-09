import pytest

from graphbrick.store import BrickError, BrickStore, prefixes, query_prefixes, slugify


@pytest.fixture
def s(tmp_path):
    store = BrickStore(tmp_path / "t.db", root=tmp_path)
    yield store
    store.close()


def wall(s):
    """http -> tcp; jwt -> http; auth-flow -> jwt, sessions; sessions -> http"""
    s.upsert_brick("TCP", "Reliable byte stream.", id="tcp")
    s.upsert_brick("HTTP", "Request/response over TCP.", id="http", builds_on=["tcp"])
    s.upsert_brick("JWT", "Signed tokens in the Authorization header.", id="jwt", builds_on=["http"])
    s.upsert_brick("Sessions", "Server-side session cookies.", id="sessions", builds_on=["http"])
    s.upsert_brick("Auth flow", "Login issues a JWT, refresh uses a session.", id="auth-flow",
                   kind="decision", tags=["auth", "security"], builds_on=["jwt", "sessions"])


def test_slugify_handles_accents():
    assert slugify("Árvíztűrő tükörfúrógép!") == "arvizturo-tukorfurogep"


def test_create_and_update_bumps_version(s):
    r = s.upsert_brick("Cache policy", "LRU, 5 min TTL")
    assert r == {"id": "cache-policy", "version": 1, "created": True}
    r = s.upsert_brick(id="cache-policy", body="LRU, 10 min TTL")
    assert r["version"] == 2 and not r["created"]
    b = s.get_brick("cache-policy")
    assert b["body"] == "LRU, 10 min TTL" and b["title"] == "Cache policy"


def test_unknown_id_suggests_matches(s):
    wall(s)
    with pytest.raises(BrickError, match="Did you mean: jwt"):
        s.get_brick("jwt-token")


def test_cycles_are_rejected(s):
    wall(s)
    with pytest.raises(BrickError, match="cycle"):
        s.link("tcp", "auth-flow", "builds_on")
    s.link("tcp", "auth-flow", "related")  # non-structural edges may loop


def test_context_is_foundations_first(s):
    wall(s)
    ctx = s.get_context("auth-flow")
    pos = {k: ctx.index(f"({k},") for k in ["tcp", "http", "jwt", "sessions", "auth-flow"]}
    assert pos["tcp"] < pos["http"] < pos["jwt"] < pos["auth-flow"]
    assert pos["http"] < pos["sessions"] < pos["auth-flow"]
    assert "TARGET" in ctx


def test_context_depth_limit(s):
    wall(s)
    ctx = s.get_context("auth-flow", depth=1)
    assert "(jwt," in ctx and "(tcp," not in ctx


def test_context_budget_keeps_target_full(s):
    wall(s)
    ctx = s.get_context("auth-flow", max_chars=400)
    assert "Login issues a JWT" in ctx
    assert "Not shown" in ctx or ctx.count("## ") == 5
    assert len(ctx) <= 400


def test_context_never_exceeds_budget(s):
    wall(s)
    for i in range(12):  # a wider wall with longer bodies
        s.upsert_brick(f"Layer {i}", "word " * 60, id=f"layer-{i}", builds_on=["auth-flow"])
    s.upsert_brick("Top", "the top brick", id="top", builds_on=[f"layer-{i}" for i in range(12)])
    for budget in range(400, 4000, 137):
        ctx = s.get_context("top", max_chars=budget)
        assert len(ctx) <= budget, budget
        assert "(top," in ctx


def test_context_truncates_an_oversized_target(s):
    s.upsert_brick("Huge", "x" * 5000, id="huge")
    ctx = s.get_context("huge", max_chars=500)
    assert len(ctx) <= 500 and "truncated" in ctx


def test_hubs_give_way_to_relevant_bricks(s):
    s.upsert_brick("Project overview", "What the project is. " * 10, id="overview")
    for i in range(5):  # five bricks build on the overview: it is a hub
        s.upsert_brick(f"Area {i}", "some area", id=f"area-{i}", builds_on=["overview"])
    s.upsert_brick("Cookie format", "Session cookies are signed and expire after 30 minutes. " * 3,
                   id="cookie-format")
    s.upsert_brick("Session login", "How a login creates the session.", id="session-login",
                   builds_on=["overview", "cookie-format"])
    ctx = s.get_context("session-login", max_chars=600)
    assert "Session cookies are signed" in ctx          # relevant prerequisite: full text
    assert "What the project is" not in ctx             # the hub: listed by id only
    assert "overview" in ctx.split("Not shown")[1]


def test_get_context_returns_last_ids(s):
    wall(s)
    s.get_context("auth-flow")
    assert set(s.last_ids) == {"tcp", "http", "jwt", "sessions", "auth-flow"}


def test_context_by_free_text(s):
    wall(s)
    ctx = s.get_context("session cookies")
    assert "(sessions," in ctx and "TARGET" in ctx


def test_superseded_is_flagged(s):
    wall(s)
    s.upsert_brick("Paseto", "Replaces JWT.", id="paseto")
    s.link("paseto", "jwt", "supersedes")
    assert "OUTDATED, superseded by paseto" in s.get_context("auth-flow")


def test_impact(s):
    wall(s)
    got = [(x["id"], x["distance"]) for x in s.impact("http")]
    assert got == [("jwt", 1), ("sessions", 1), ("auth-flow", 2)]


def test_search_ranks_title_and_ignores_accents(s):
    wall(s)
    s.upsert_brick("Jogosultság kezelés", "Szerepkörök és engedélyek.", id="perm")
    assert s.search("jogosultsag")[0]["id"] == "perm"
    assert s.search("jwt")[0]["id"] == "jwt"


def test_search_prefers_more_covered_terms_without_requiring_all(s):
    s.upsert_brick("Városspawn szabályai", "A városközpont sosem kerül víz mellé.", id="spawn-rules")
    s.upsert_brick("Hibalista", "A városközpont egyszer rossz helyre került.", id="bugs")
    hits = s.search("városközpont spawn víz")
    assert [h["id"] for h in hits] == ["spawn-rules", "bugs"]
    assert hits[0]["matched"] == "3/3 terms" and hits[1]["matched"] == "1/3 terms"


def test_search_matches_inflected_words(s):
    s.upsert_brick("Admin jelszó", "Az admin parancsokhoz jelszó kell.", id="admin-pw")
    assert s.search("jelszót")[0]["id"] == "admin-pw"
    assert s.search("jelszava")[0]["id"] == "admin-pw"


def test_search_ignores_question_words(s):
    s.upsert_brick("Játéknap hossza", "Egy játéknap 120 másodperc.", id="day")
    s.upsert_brick("Egy másik dolog", "Mennyi ideig tart, egy dolog.", id="noise")
    assert s.search("mennyi ideig tart egy játéknap")[0]["id"] == "day"


def test_resolve_keeps_only_best_matches(s):
    s.upsert_brick("Session cookies", "signed session cookies", id="cookies")
    s.upsert_brick("Session store", "where sessions live", id="store")
    assert s.resolve("session cookies") == ["cookies"]


def test_usage_log_and_stats(s):
    wall(s)
    s.get_context("auth-flow")
    s.log_usage("get_context", {"topic": "auth-flow"}, "x" * 100, s.last_ids)
    s.get_context("nothing like this")
    s.log_usage("get_context", {"topic": "nothing like this"}, "Nothing found", s.last_ids)
    s.search("jwt")
    s.log_usage("search", {"query": "jwt"}, "[...]", s.last_ids)
    st = s.usage_stats()
    assert st["calls"] == 3
    assert st["by_tool"]["get_context"] == {"calls": 2, "chars": 113, "empty": 1, "avg_chars": 56}
    assert dict(st["most_served"])["jwt"] == 1
    assert st["never_served"]["count"] == 0
    assert st["empty_queries"] == [{"topic": "nothing like this", "tool": "get_context"}]


def test_stale_source_detection(s, tmp_path):
    f = tmp_path / "auth.py"
    f.write_text("def login(): ...")
    s.upsert_brick("Login", "login() issues tokens", id="login", source="auth.py:1")
    assert s.check_stale() == []
    f.write_text("def login(user): ...")
    assert s.check_stale()[0]["reason"] == "source file changed"
    assert "SOURCE CHANGED" in s.get_context("login")
    s.upsert_brick(id="login", body="login(user) issues tokens")  # re-verified
    assert s.check_stale() == []


def test_delete_reports_dependents(s):
    wall(s)
    r = s.delete_brick("http")
    assert sorted(r["orphaned_dependents"]) == ["jwt", "sessions"]
    assert s.get_brick("jwt")["out_edges"] == []
    assert s.search("request") == []


def test_overview(s):
    wall(s)
    o = s.overview()
    assert o["bricks"] == 5 and o["edges"]["builds_on"] == 5
    assert o["foundations"][0]["id"] == "tcp"
    assert o["top_tags"] == {"auth": 1, "security": 1}


def test_close_match_beats_a_shared_short_stem(s):
    s.upsert_brick("Játékos fiók", "A játékos fiókja és városa.", id="player")
    s.upsert_brick("Játéknap", "Egy játéknap 120 s.", id="day")
    assert [h["id"] for h in s.search("játéknap")][:2] == ["day", "player"]
    assert s.resolve("mennyi ideig tart egy játéknap") == ["day"]


def test_hungarian_inflections_give_lemma_prefixes():
    assert prefixes("jelszavat") == ("jelszo", "jelsz")  # jelszó → jelszavát: v-stem
    assert prefixes("jatekosok")[0] == "jatekos"  # plural ending, not jatekoso
    assert prefixes("tarolja")[0] == "tarol"
    assert prefixes("kave")[0] == "kave"  # too short to strip


def test_title_match_outranks_a_passing_mention(s):
    for i in range(10):
        s.upsert_brick(f"Filler {i}", "Unrelated text about maps.", id=f"filler-{i}")
    s.upsert_brick("Goblinok", "A goblinok tárolják a zsákmányt.", id="goblins")
    s.upsert_brick("Jelszó-hash: PBKDF2", "Sózott hash fiókonként.", id="password")
    s.upsert_brick("Napló", "A jelszó nem kerül a naplóba.", id="log")
    hits = [h["id"] for h in s.search("Hogyan tárolja a szerver a játékosok jelszavát?")]
    assert hits[:2] == ["password", "goblins"]  # the passing mention (log) comes last


def test_context_includes_relevant_dependents(s):
    s.upsert_brick("Password hashing", "PBKDF2 with a salt per account.", id="pw-hash")
    for i in range(3):
        s.upsert_brick(f"Filler {i}", "Unrelated text about maps.", id=f"filler-{i}")
    s.upsert_brick("Login flow", "The server checks the password.", id="login",
                   builds_on=["pw-hash"])
    s.upsert_brick("Admin panel", "Lists accounts.", id="admin", builds_on=["pw-hash"])
    ctx = s.get_context("password hashing", max_chars=3000)
    assert "(login, concept) [builds on the target]" in ctx
    assert "Lists accounts" not in ctx
    assert set(s.last_ids) == {"pw-hash", "login"}


def test_hungarian_rules_only_for_accented_words():
    assert query_prefixes("játékosok")[0][0] == "jatekos"
    assert query_prefixes("combat target") == [("comba", "comb"), ("targe", "targ")]


def test_weak_match_warning(s):
    wall(s)
    assert "WEAK MATCH" not in s.get_context("auth flow jwt")
    weak = s.get_context("tcp horse breeding stable saddle")
    assert "WEAK MATCH" in weak and "(tcp," in weak
    assert "WEAK MATCH" not in s.get_context("jwt")  # an id is never weak


def test_planned_bricks_hidden_unless_asked(s):
    wall(s)
    s.upsert_brick("OAuth login", "Planned: Google sign-in on top of the auth flow.", id="oauth",
                   status="planned", builds_on=["auth-flow"])
    assert "oauth" not in [h["id"] for h in s.search("oauth google sign-in")]
    hits = s.search("oauth google sign-in", include_planned=True)
    assert hits[0]["id"] == "oauth" and hits[0]["status"] == "planned"
    # A built target does not pull in the plan that builds on it.
    assert "oauth" not in s.get_context("auth-flow")
    # Asked for: shown and flagged, with its built foundations.
    ctx = s.get_context("oauth google sign-in", include_planned=True)
    assert "PLANNED, not built yet" in ctx and "(jwt, concept)" in ctx
    # Named by id: always shown.
    assert "PLANNED" in s.get_context("oauth")
    assert [b["id"] for b in s.list_bricks(status="planned")] == ["oauth"]
    assert s.overview()["by_status"] == {"built": 5, "planned": 1}


def test_planned_brick_becomes_built(s):
    s.upsert_brick("OAuth login", "Plan.", id="oauth", status="planned")
    s.upsert_brick(id="oauth", body="Built: Google sign-in.", status="built")
    assert s.search("oauth google")[0]["id"] == "oauth"
    with pytest.raises(BrickError):
        s.upsert_brick(id="oauth", status="someday")


def test_old_database_gets_status_column(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE bricks(id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'concept',"
              " body TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '', source TEXT, source_hash TEXT,"
              " version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    c.execute("INSERT INTO bricks(id,title,created_at,updated_at) VALUES ('a','A','t','t')")
    c.commit()
    c.close()
    store = BrickStore(db, root=tmp_path)
    assert store.get_brick("a")["status"] == "built"
    store.close()


def test_new_brick_names_similar_ones_incl_planned(s):
    wall(s)
    s.upsert_brick("OAuth Google login", "Plan: Google sign-in.", id="oauth-plan", status="planned")
    r = s.upsert_brick("Google OAuth login", "Built: Google sign-in.")
    assert r["created"] and [x["id"] for x in r["similar"]] == ["oauth-plan"]
    assert r["similar"][0]["status"] == "planned" and "note" in r
    assert "similar" not in s.upsert_brick("Rate limiting", "Token bucket per player.")
    assert "similar" not in s.upsert_brick(id="oauth-plan", status="built")  # updates are not checked


DOC = """# Rules
intro
## Farming
Farms yield 5.
### Irrigation
Water within 3 tiles.
## Combat
Knockback 6 px.
```
## not a heading
```
"""
CODE = """class Sim {
    const int MaxDepth = 3;
    int Depth(int x) => Math.Min(x, MaxDepth);
    const int MaxDepthOld = 9;
}
"""


def test_markdown_section_and_symbol_lines():
    from graphbrick.store import anchor_slug, md_section, symbol_lines
    assert anchor_slug("E.5: Look and sound") == "e5-look-and-sound"
    assert md_section(DOC, "farming") == "## Farming\nFarms yield 5.\n### Irrigation\nWater within 3 tiles."
    assert md_section(DOC, "combat").endswith("## not a heading\n```")
    assert md_section(DOC, "nope") is None
    assert md_section(DOC, "farm") is None  # a prefix is cut at a word
    two = "## Combat v1.4 (2026) - AI\nx\n## Combat v1.5\ny"
    assert md_section(two, "combat-v14") == "## Combat v1.4 (2026) - AI\nx"
    assert md_section("## Combat\na\n## Combat\nb", "combat") == "## Combat\na"
    assert symbol_lines(CODE, "MaxDepth") == "const int MaxDepth = 3;\nint Depth(int x) => Math.Min(x, MaxDepth);"
    assert symbol_lines(CODE, "Nope") is None


def test_anchored_sources_ignore_unrelated_changes(s, tmp_path):
    (tmp_path / "rules.md").write_text(DOC, encoding="utf-8")
    (tmp_path / "sim.cs").write_text(CODE, encoding="utf-8")
    s.upsert_brick("Farm yield", "5 per farm.", id="farm", source="rules.md#farming")
    s.upsert_brick("Depth", "Max depth 3.", id="depth", source=["sim.cs#MaxDepth", "rules.md#combat"])
    s.upsert_brick("Whole", "x", id="whole", source="rules.md")
    # An unrelated section and an unrelated line change: only the whole-file brick is stale.
    (tmp_path / "rules.md").write_text(DOC + "## Dungeons\nNew.\n", encoding="utf-8")
    (tmp_path / "sim.cs").write_text(CODE.replace("MaxDepthOld = 9", "MaxDepthOld = 8"), encoding="utf-8")
    assert [x["id"] for x in s.check_stale()] == ["whole"]
    # The symbol changes: only that source of the two-source brick is reported.
    (tmp_path / "sim.cs").write_text(CODE.replace("MaxDepth = 3", "MaxDepth = 4"), encoding="utf-8")
    stale = {x["id"]: x for x in s.check_stale()}
    assert stale["depth"] == {"id": "depth", "source": "sim.cs#MaxDepth", "reason": "section changed"}
    # The section heading is renamed: reported as not found.
    (tmp_path / "rules.md").write_text(DOC.replace("## Farming", "## Agriculture"), encoding="utf-8")
    assert {x["id"]: x["reason"] for x in s.check_stale()}["farm"] == "section / symbol not found"
    assert s.get_brick("depth")["source"] == "sim.cs#MaxDepth; rules.md#combat"


def test_whole_file_hashes_of_anchored_sources_are_migrated(tmp_path):
    import hashlib
    import sqlite3
    (tmp_path / "rules.md").write_text(DOC, encoding="utf-8")
    store = BrickStore(tmp_path / "m.db", root=tmp_path)
    store.upsert_brick("Fresh", "x", id="fresh", source="rules.md#farming")
    store.upsert_brick("Old", "x", id="old", source="rules.md#combat")
    store.close()
    whole = hashlib.sha256((tmp_path / "rules.md").read_bytes()).hexdigest()[:16]
    c = sqlite3.connect(tmp_path / "m.db")  # as an older version stored them: whole-file hashes
    c.execute("UPDATE bricks SET source_hash=? WHERE id='fresh'", (whole,))
    c.execute("UPDATE bricks SET source_hash='0000000000000000' WHERE id='old'")  # was stale
    c.execute("PRAGMA user_version = 0")
    c.commit()
    c.close()
    store = BrickStore(tmp_path / "m.db", root=tmp_path)
    assert [x["id"] for x in store.check_stale()] == ["old"]  # fresh migrated, old still stale
    store.close()


def test_line_endings_do_not_make_a_brick_stale(tmp_path, s):
    f = tmp_path / "a.cs"
    f.write_bytes(b"class A {\n  int x = 1;\n}\n")
    s.upsert_brick("A", "x", id="a", source="a.cs")
    s.upsert_brick("X", "x", id="ax", source="a.cs#x")
    f.write_bytes(b"class A {\r\n  int x = 1;\r\n}\r\n")  # git checkout with autocrlf
    assert s.check_stale() == []
    f.write_bytes(b"class A {\r\n  int x = 2;\r\n}\r\n")
    assert [x["id"] for x in s.check_stale()] == ["a", "ax"]


def test_raw_whole_file_hashes_are_migrated_per_source(tmp_path):
    import hashlib
    import sqlite3
    raw = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    (tmp_path / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    (tmp_path / "changed.txt").write_bytes(b"new\r\n")
    (tmp_path / "rules.md").write_text(DOC, encoding="utf-8")
    store = BrickStore(tmp_path / "m.db", root=tmp_path)
    store.upsert_brick("Fresh", "x", id="fresh", source=["crlf.txt", "rules.md#farming"])
    store.upsert_brick("Half", "x", id="half", source=["crlf.txt", "changed.txt"])
    store.close()
    c = sqlite3.connect(tmp_path / "m.db")  # as HASH_FORMAT 1 stored them: raw bytes
    fresh_anchor = c.execute("SELECT source_hash FROM bricks WHERE id='fresh'").fetchone()[0].split(";")[1]
    c.execute("UPDATE bricks SET source_hash=? WHERE id='fresh'",
              (raw(tmp_path / "crlf.txt") + ";" + fresh_anchor,))
    c.execute("UPDATE bricks SET source_hash=? WHERE id='half'",
              (raw(tmp_path / "crlf.txt") + ";0000000000000000",))  # changed.txt changed since
    c.execute("PRAGMA user_version = 1")
    c.commit()
    c.close()
    store = BrickStore(tmp_path / "m.db", root=tmp_path)
    stale = store.check_stale()
    assert [(x["id"], x["source"]) for x in stale] == [("half", "changed.txt")]
    assert store.conn.execute("PRAGMA user_version").fetchone()[0] == 2
    store.close()


def test_add_brick_names_sources_it_cannot_track(tmp_path, s):
    (tmp_path / "ctrl").mkdir()
    (tmp_path / "a.cs").write_text("class A { int MaxDepth = 3; }\n")
    (tmp_path / "r.md").write_text("# Rules\n\ntext\n")
    out = s.upsert_brick("A", "x", id="a", source=["a.cs#MaxDepth", "r.md#rules", "https://x.org", "ctrl"])
    assert [u.split(":")[0] for u in out["untracked_sources"]] == ["ctrl"]
    out = s.upsert_brick(id="a", source=["a.cs#Nope", "r.md#nope", "gone.cs"])
    assert [u.split(":")[0] for u in out["untracked_sources"]] == ["a.cs#Nope", "r.md#nope", "gone.cs"]
    out = s.upsert_brick(id="a", source="a.cs")
    assert "untracked_sources" not in out
    assert "untracked_sources" not in s.upsert_brick(id="a", body="y")  # source not given


def test_blockquote_headings_and_quoted_paths(tmp_path, s):
    from graphbrick.store import md_section
    doc = "# Log\n\n> # 🐛 Sweep found ghosts — 2026-11-09\n> body\n\n> # ✅ Next — 2026-11-10\n> more\n"
    assert md_section(doc, "🐛 Sweep found ghosts — 2026-11-09") == "> # 🐛 Sweep found ghosts — 2026-11-09\n> body\n"
    (tmp_path / "f.md").write_text(doc, encoding="utf-8")
    (tmp_path / "p.yml").write_text("on: push\n")
    out = s.upsert_brick("A", "x", id="a", source=["f.md#sweep-found-ghosts", '"p.yml"'])
    assert "untracked_sources" not in out
    assert "-" not in s.conn.execute("SELECT source_hash FROM bricks WHERE id='a'").fetchone()[0].split(";")
