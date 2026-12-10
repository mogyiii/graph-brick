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

    assert session_start(["--db", str(db), "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""  # nothing stale: no output at all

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
