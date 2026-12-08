import json

import pytest

from graphbrick import server


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHBRICK_DB", str(tmp_path / "s.db"))
    monkeypatch.delenv("GRAPHBRICK_LOG", raising=False)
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
