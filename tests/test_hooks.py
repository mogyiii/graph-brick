import json

from graphbrick.hooks import session_start
from graphbrick.store import BrickStore


def test_session_start_lists_stale_bricks(tmp_path, capsys):
    db = tmp_path / "g.db"
    src = tmp_path / "rules.md"
    src.write_text("v1", encoding="utf-8")
    s = BrickStore(db, root=tmp_path)
    s.upsert_brick("Rules", "Tick 100 ms.", id="rules", source="rules.md")
    s.close()

    assert session_start(["--db", str(db), "--root", str(tmp_path), "--no-catalog"]) == 0
    assert capsys.readouterr().out == ""  # nothing stale, no catalog: no output at all

    src.write_text("v2", encoding="utf-8")
    session_start(["--db", str(db), "--root", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart"
    assert "- rules (rules.md: source file changed)" in out["additionalContext"]


def test_session_start_never_fails(tmp_path, capsys):
    assert session_start(["--db", str(tmp_path / "missing.db")]) == 0
    bad = tmp_path / "bad.db"
    bad.write_text("not a database", encoding="utf-8")
    assert session_start(["--db", str(bad)]) == 0
    assert capsys.readouterr().out == ""


def test_session_start_reports_broken_brick_files_in_a_fresh_clone(tmp_path, capsys):
    bricks = tmp_path / ".graphbrick" / "bricks"
    bricks.mkdir(parents=True)
    (bricks / "ip.md").write_text("---\ntitle: IP\nkind: concept\nstatus: built\nbuilds_on:\n- ghost\n---\nP.\n")
    db = tmp_path / ".graphbrick" / "graphbrick.db"  # not there yet: git does not carry it
    assert session_start(["--db", str(db), "--root", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "ip.md: builds_on -> 'ghost', no such brick" in out
    assert db.is_file()


def _context(capsys) -> str:
    return json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]


def test_session_start_shows_the_catalog_with_the_global_wall(tmp_path, capsys, monkeypatch):
    from graphbrick import globalwall
    db = tmp_path / "g.db"
    s = BrickStore(db, root=tmp_path)
    s.upsert_brick("Walls and gates", "Stone and wood.", id="walls")
    s.upsert_brick("Wall repair", "Later.", id="repair", status="planned")
    s.close()
    g = globalwall.open_store(globalwall.create())
    g.upsert_brick("Negative coordinates", "Use floor, not a cast.", id="neg-floor")
    g.upsert_brick("Someday", "Idea.", id="someday", status="planned")
    g.close()

    session_start(["--db", str(db), "--root", str(tmp_path)])
    out = _context(capsys)
    assert "holds 2 brick(s)" in out and "match them by meaning" in out
    assert "- repair: Wall repair [planned]\n- walls: Walls and gates" in out
    assert "- global:neg-floor: Negative coordinates" in out and "someday" not in out

    monkeypatch.setenv("GRAPHBRICK_CATALOG", "0")
    session_start(["--db", str(db), "--root", str(tmp_path)])
    assert capsys.readouterr().out == ""


def test_catalog_stays_within_its_budget():
    from graphbrick.hooks import MAX_CATALOG_CHARS, catalog_message
    bricks = [{"id": f"brick-{i:03}", "title": "A fairly long title for a brick " * 2, "status": "built"}
              for i in range(300)]
    out = catalog_message(bricks)
    assert len(out) <= MAX_CATALOG_CHARS + 80
    assert "- brick-000:" in out and out.rstrip().endswith("more (list_bricks or search shows them)")
