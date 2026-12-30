import json

import pytest

from graphbrick import server


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHBRICK_DB", str(tmp_path / "s.db"))
    monkeypatch.delenv("GRAPHBRICK_LOG", raising=False)
    monkeypatch.setattr(server, "_recent", {})
    server._store = None
    yield server
    server._store.close()
    server._store = None


def test_tools_are_logged_with_their_arguments(srv):
    srv.add_brick(title="TCP", body="byte stream", id="tcp")
    srv.add_brick(title="HTTP", body="requests", id="http", builds_on=["tcp"])
    srv.get_context("http", max_chars=800)
    srv.get_brick("nope")  # an error is logged as an empty answer
    stats = json.loads(srv.usage_stats())
    assert stats["by_tool"]["add_brick"]["calls"] == 2
    assert stats["by_tool"]["get_context"]["calls"] == 1
    assert stats["by_tool"]["get_brick"]["empty"] == 1
    row = srv.store().conn.execute(
        "SELECT args, brick_ids FROM usage_log WHERE tool='get_context'").fetchone()
    assert json.loads(row["args"])["max_chars"] == 800
    assert set(row["brick_ids"].split(",")) == {"tcp", "http"}


def test_logging_can_be_turned_off(srv, monkeypatch):
    monkeypatch.setenv("GRAPHBRICK_LOG", "0")
    srv.overview()
    assert json.loads(srv.usage_stats())["calls"] == 0


def test_none_arguments_return_error_messages(srv):
    """When MCP passes None instead of a string, tools should return a clean error
    message instead of crashing with AttributeError."""
    r1 = srv.get_context(None)
    assert r1.startswith("Error:")
    assert "topic is required" in r1

    r2 = srv.search(None)
    assert r2.startswith("Error:")
    assert "query is required" in r2

    r3 = srv.get_brick(None)
    assert r3.startswith("Error:")
    assert "brick_id is required" in r3


@pytest.fixture
def fresh(monkeypatch):
    """No store open yet, and main() does not start the real server."""
    monkeypatch.setenv("GRAPHBRICK_DB", "")  # so that monkeypatch restores what main() sets
    monkeypatch.setenv("GRAPHBRICK_ROOT", "")
    monkeypatch.setattr(server.mcp, "run", lambda: None)
    monkeypatch.setattr(server, "_store", None)
    yield server
    if server._store is not None:
        server._store.close()


def test_db_and_root_options_override_the_environment(fresh, tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHBRICK_DB", str(tmp_path / "env.db"))
    db = tmp_path / "wall" / "opt.db"
    monkeypatch.setattr("sys.argv", ["graphbrick", "--db", str(db), "--root", str(tmp_path)])
    fresh.main()
    assert json.loads(fresh.overview())["bricks"] == 0
    assert db.exists() and not (tmp_path / "env.db").exists()
    assert fresh.store().root == tmp_path


@pytest.mark.parametrize("arg", ["--database=x.db", "serve"])
def test_unknown_arguments_stop_the_start(fresh, monkeypatch, capsys, arg):
    monkeypatch.setattr("sys.argv", ["graphbrick", arg])
    with pytest.raises(SystemExit) as e:
        fresh.main()
    assert e.value.code == 2
    assert arg in capsys.readouterr().err


def test_unopenable_database_is_explained_by_every_kind_of_tool(fresh, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("not a folder")
    db = tmp_path / "file" / "x.db"
    monkeypatch.setenv("GRAPHBRICK_DB", str(db))
    for answer in (fresh.overview(), fresh.search("tcp"), fresh.check_stale(), fresh.usage_stats()):
        assert answer.startswith("Error: Cannot open the database")
        assert str(db) in answer


def test_missing_configuration_is_named(fresh, tmp_path, monkeypatch):
    monkeypatch.delenv("GRAPHBRICK_DB")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "graphbrick.db").mkdir()  # cannot be opened as a file
    assert "--db <file> --root <project folder>" in fresh.overview()


def test_a_repeated_call_is_marked_and_still_answered(srv):
    srv.add_brick(title="TCP", body="byte stream", id="tcp")
    first = srv.get_brick("tcp")
    second = srv.get_brick("tcp")
    assert "REPEATED" not in first
    assert second.startswith("REPEATED CALL") and "2 times" in second and second.endswith(first)
    assert "3 times" in srv.get_brick("tcp")
    assert "REPEATED" not in srv.search("stream")  # another call


def test_a_changed_answer_or_an_old_call_is_no_repeat(srv, monkeypatch):
    srv.add_brick(title="TCP", body="byte stream", id="tcp")
    srv.get_brick("tcp")
    srv.add_brick(id="tcp", body="ordered byte stream")
    assert "REPEATED" not in srv.get_brick("tcp")
    now = server.time.monotonic()
    monkeypatch.setattr(server.time, "monotonic", lambda: now + server.REPEAT_WINDOW + 60)
    assert "REPEATED" not in srv.get_brick("tcp")


def test_writing_the_same_twice_is_no_repeat(srv):
    srv.add_brick(title="TCP", body="byte stream", id="tcp")
    assert "REPEATED" not in srv.add_brick(title="TCP", body="byte stream", id="tcp")


def test_repeated_calls_without_text_arguments(srv):
    assert "REPEATED" not in srv.list_bricks()
    assert srv.list_bricks().startswith("REPEATED CALL")  # the inner function is not part of the call


@pytest.mark.parametrize("tool", ["search", "get_context"])
def test_nothing_found_says_what_to_do_next(srv, tool):
    srv.add_brick(title="TCP basics", body="byte stream", id="tcp")
    srv.add_brick(title="Later: quic", body="datagram", id="quic", status="planned")
    out = getattr(srv, tool)("ismeretlen")
    assert out.startswith("Nothing found") and "ENGLISH" in out
    assert "- tcp: TCP basics" in out and "- quic: Later: quic [planned]" in out
    assert "do match" not in out
    assert "do match: quic" in getattr(srv, tool)("datagram")
    row = srv.store().conn.execute("SELECT empty, brick_ids FROM usage_log WHERE tool=?", (tool,)).fetchone()
    assert (row["empty"], row["brick_ids"]) == (1, "")


def test_nothing_found_in_an_empty_or_a_big_graph(srv):
    assert "graph is empty" in srv.search("tcp")
    for i in range(80):
        srv.add_brick(title=f"Brick number {i} " + "x" * 40, body="b", id=f"b{i:02}")
    out = srv.search("ismeretlen")
    assert "more (list_bricks shows them)" in out and len(out) < server.MAX_TITLES_CHARS + 800
