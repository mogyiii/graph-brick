import os
import shutil
import time

import pytest

from graphbrick.files import BrickFileError, parse, render
from graphbrick.store import EDGE_TYPES, BrickStore


def open_store(root, name="graphbrick.db"):
    """A project checkout: <root>/.graphbrick/<db> with a bricks/ folder."""
    (root / ".graphbrick" / "bricks").mkdir(parents=True, exist_ok=True)
    return BrickStore(root / ".graphbrick" / name, root=root)


def touch_later(path):
    """Make sure a rewritten file gets a new mtime even on coarse clocks."""
    t = time.time() + 2
    os.utime(path, (t, t))


def test_render_parse_round_trip():
    brick = {"id": "jwt", "title": "JWT:  tokens\nand more", "kind": "concept", "status": "planned",
             "tags": "auth,security", "source": "src/a.py; docs/x.md#5. API Endpoints (REST); https://x.org",
             "source_hash": "a1b2c3d4e5f60718;9f8e7d6c5b4a3921;-", "body": "Line one.\n\n---\nstill body\n"}
    edges = [("builds_on", "http", ""), ("related", "oauth", "see refresh | flow"), ("builds_on", "crypto", "")]
    text = render(brick, edges)
    assert text.startswith("---\ntitle: JWT: tokens and more\n")
    assert "- docs/x.md#5. API Endpoints (REST)  [9f8e7d6c5b4a3921]" in text
    assert text.index("- crypto\n") < text.index("- http\n")  # sorted: merges stay small
    b, e = parse(text.replace("\n", "\r\n"), tuple(EDGE_TYPES))
    assert b["title"] == "JWT: tokens and more" and b["status"] == "planned"
    assert b["source"] == "src/a.py; docs/x.md#5. API Endpoints (REST); https://x.org"
    assert b["source_hash"] == "a1b2c3d4e5f60718;9f8e7d6c5b4a3921;-"
    assert b["body"] == "Line one.\n\n---\nstill body"
    assert sorted(e) == sorted(edges[:1] + [("related", "oauth", "see refresh | flow")] + edges[2:])


@pytest.mark.parametrize("text, msg", [
    ("title: x\n", "header"),
    ("---\ntitle: x\nbody", "not closed"),
    ("---\ntitle: x\n<<<<<<< HEAD\nkind: rule\n=======\nkind: fact\n>>>>>>> b\n---\n", "conflict"),
    ("---\nkind: rule\n---\n", "no title"),
    ("---\ntitle: x\nbuilds_ob:\n- y\n---\n", "unknown list"),
])
def test_parse_rejects_broken_files(text, msg):
    with pytest.raises(BrickFileError, match=msg):
        parse(text, tuple(EDGE_TYPES))


def test_writes_go_to_files_and_back(tmp_path):
    s = open_store(tmp_path)
    s.upsert_brick("HTTP", "Request/response.", id="http")
    s.upsert_brick("JWT", "Signed tokens.", id="jwt", builds_on=["http"], tags=["auth"])
    d = tmp_path / ".graphbrick" / "bricks"
    assert sorted(p.name for p in d.iterdir()) == ["http.md", "jwt.md"]
    assert "builds_on:\n- http\n" in (d / "jwt.md").read_text()
    s.link("jwt", "http", "related", "same layer")
    assert "related:\n- http | same layer\n" in (d / "jwt.md").read_text()
    s.unlink("jwt", "http", "related")
    assert "related" not in (d / "jwt.md").read_text()
    s.delete_brick("http")
    assert sorted(p.name for p in d.iterdir()) == ["jwt.md"]
    assert "builds_on" not in (d / "jwt.md").read_text()  # the link went with the brick
    s.close()
    # a fresh checkout has only the files: the index is rebuilt from them
    t = tmp_path / "clone"
    shutil.copytree(d, t / ".graphbrick" / "bricks")
    c = open_store(t)
    assert c.get_brick("jwt")["tags"] == "auth"
    c.close()


def test_two_people_build_in_parallel_and_merge(tmp_path):
    """Two checkouts add and link different bricks; copying both sets of files together
    (what a git merge does with different files) gives one consistent wall."""
    a, b = tmp_path / "a", tmp_path / "b"
    base = open_store(a)
    base.upsert_brick("HTTP", "Request/response.", id="http")
    base.close()
    shutil.copytree(a / ".graphbrick" / "bricks", b / ".graphbrick" / "bricks")
    sa, sb = open_store(a), open_store(b)
    sa.upsert_brick("JWT", "Signed tokens.", id="jwt", builds_on=["http"])
    sb.upsert_brick("Sessions", "Cookies.", id="sessions", builds_on=["http"])
    sb.upsert_brick("Auth flow", "JWT + sessions.", id="auth-flow", builds_on=["sessions"])
    sb.close()
    # "git pull" in a: b's new files arrive; auth-flow also links to jwt, which b never had
    for f in (b / ".graphbrick" / "bricks").iterdir():
        shutil.copy(f, a / ".graphbrick" / "bricks" / f.name)
    flow = a / ".graphbrick" / "bricks" / "auth-flow.md"
    flow.write_text(flow.read_text().replace("- sessions\n", "- jwt\n- sessions\n"))
    touch_later(flow)
    assert sa.sync() is True
    assert {e["id"] for e in sa.get_brick("auth-flow")["out_edges"]} == {"jwt", "sessions"}
    assert sa.check()["errors"] == []
    ids = [x["id"] for x in sa.list_bricks()]
    assert ids == ["auth-flow", "http", "jwt", "sessions"]
    assert "Signed tokens." in sa.get_context("auth flow")
    sa.close()


def test_merge_problems_are_reported_not_fatal(tmp_path):
    s = open_store(tmp_path)
    s.upsert_brick("HTTP", "Request/response.", id="http")
    s.upsert_brick("JWT", "Signed tokens.", id="jwt", builds_on=["http"])
    d = tmp_path / ".graphbrick" / "bricks"
    # a conflicted file keeps its last good version in the index
    (d / "jwt.md").write_text("---\ntitle: JWT\n<<<<<<< HEAD\nkind: rule\n=======\nkind: fact\n>>>>>>> x\n---\n")
    # a link to a brick that was deleted on another branch, and a cycle made by two branches
    (d / "http.md").write_text("---\ntitle: HTTP\nkind: concept\nstatus: built\nbuilds_on:\n- tcp\n---\nR.\n")
    (d / "tcp.md").write_text("---\ntitle: TCP\nkind: concept\nstatus: built\nbuilds_on:\n- http\n---\nS.\n")
    (d / "ip.md").write_text("---\ntitle: IP\nkind: concept\nstatus: built\nbuilds_on:\n- ghost\n---\nP.\n")
    for f in d.iterdir():
        touch_later(f)
    r = s.check()
    text = "\n".join(r["errors"])
    assert "jwt.md: unresolved git merge conflict" in text
    assert "ip.md: builds_on -> 'ghost', no such brick" in text
    assert "cycle" in text and "http" in text and "tcp" in text
    assert s.get_brick("jwt")["body"] == "Signed tokens."  # last good version
    s.close()


def test_file_deleted_by_pull_removes_brick(tmp_path):
    s = open_store(tmp_path)
    s.upsert_brick("HTTP", "x", id="http")
    s.upsert_brick("JWT", "y", id="jwt", builds_on=["http"])
    (tmp_path / ".graphbrick" / "bricks" / "jwt.md").unlink()
    s.sync()
    assert [x["id"] for x in s.list_bricks()] == ["http"]
    s.close()


def test_existing_database_is_exported_when_the_folder_appears(tmp_path):
    db = tmp_path / ".graphbrick" / "graphbrick.db"
    db.parent.mkdir()
    s = BrickStore(db, root=tmp_path)
    (tmp_path / "a.cs").write_text("int MaxDepth = 3;\n")
    s.upsert_brick("HTTP", "x", id="http")
    s.upsert_brick("Depth", "y", id="depth", builds_on=["http"], source="a.cs#MaxDepth")
    s.close()
    assert not (tmp_path / ".graphbrick" / "bricks").exists()
    s = open_store(tmp_path)
    text = (tmp_path / ".graphbrick" / "bricks" / "depth.md").read_text()
    assert "- a.cs#MaxDepth  [" in text and "builds_on:\n- http\n" in text
    assert s.check() == {"errors": [], "possible_duplicates": [], "stale": []}
    s.close()


def test_crlf_checkout_of_brick_files_changes_nothing(tmp_path):
    s = open_store(tmp_path)
    s.upsert_brick("HTTP", "x", id="http")
    f = tmp_path / ".graphbrick" / "bricks" / "http.md"
    v = s.get_brick("http")["version"]
    f.write_bytes(f.read_bytes().replace(b"\n", b"\r\n"))
    touch_later(f)
    assert s.sync() is False
    assert s.get_brick("http")["version"] == v
    s.close()


def test_check_names_parallel_duplicates_only(tmp_path):
    s = open_store(tmp_path)
    s.upsert_brick("Refresh token rotation", "One-time refresh tokens.", id="refresh-rotation")
    s.upsert_brick("Refresh token rotation rules", "Rotate on every use.", id="refresh-token-rotation")
    s.upsert_brick("Old login", "Session cookie login.", id="old-login")
    s.upsert_brick("Login", "JWT login.", id="login")
    s.link("login", "old-login", "supersedes")
    assert s.check()["possible_duplicates"] == ["refresh-rotation ~ refresh-token-rotation"]
    s.close()
