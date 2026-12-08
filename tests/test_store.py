import pytest

from graphbrick.store import BrickError, BrickStore, slugify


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
    ctx = s.get_context("auth-flow", max_chars=120)
    assert "Login issues a JWT" in ctx
    assert "body omitted" in ctx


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
