import json
import os
from pathlib import Path

import pytest

from graphbrick import globalwall, server
from graphbrick.init import init_global


@pytest.fixture
def walls(tmp_path, monkeypatch):
    """A project 'Orchard' connected to a global wall; returns the server module."""
    project = tmp_path / "Orchard"
    project.mkdir()
    monkeypatch.setenv("GRAPHBRICK_DB", str(project / ".graphbrick" / "graphbrick.db"))
    monkeypatch.setenv("GRAPHBRICK_ROOT", str(project))
    monkeypatch.delenv("GRAPHBRICK_LOG", raising=False)
    init_global(project, create=True, names=["orchard-sim"])
    server._store = server._global = None
    yield server
    for st in (server._store, server._global):
        if st is not None:
            st.close()
    server._store = server._global = None


def test_init_global_creates_the_wall_and_guards_projects(tmp_path):
    folder = globalwall.global_dir()
    assert not globalwall.is_on(folder)
    a, b = tmp_path / "Alpha", tmp_path / "beta"
    a.mkdir(), b.mkdir()
    assert "none on this machine" in init_global(a, create=False, names=None)
    assert "created" in init_global(a, create=True, names=["alpha-game"])
    assert "Alpha, alpha-game" in init_global(a, create=False, names=None)
    assert "beta" in init_global(b, create=False, names=None)  # later projects are guarded too
    assert "projects.json" in (folder / ".gitignore").read_text()
    names = {Path(p["path"]).name: p["names"] for p in globalwall.projects(folder)}
    assert names == {"Alpha": ["Alpha", "alpha-game"], "beta": ["beta"]}


def test_global_bricks_may_not_name_a_project(walls):
    out = walls.add_brick(title="EF Core migrations", body="In Orchard we run them at start.",
                          scope="global")
    assert out.startswith("Error: Refused") and "'Orchard'" in out
    out = walls.add_brick(title="EF Core migrations", body="x", tags=["orchard-sim"], scope="global")
    assert "'orchard-sim'" in out
    path = os.environ["GRAPHBRICK_ROOT"].replace("\\", "/")
    out = walls.add_brick(title="EF Core migrations", body=f"see {path}/Db", scope="global")
    assert "project path" in out
    out = walls.add_brick(title="EF Core migrations", body="x", source="src/Db.cs", scope="global")
    assert "not a URL" in out
    out = json.loads(walls.add_brick(title="EF Core migrations", id="ef-migrations",
                                     body="Run Migrate() at startup; never EnsureCreated with migrations.",
                                     source="https://learn.microsoft.com/ef/core/managing-schemas/migrations",
                                     scope="global"))
    assert out["id"] == "global:ef-migrations"
    assert (globalwall.global_dir() / "bricks" / "ef-migrations.md").is_file()
    # an update that would add a project name is refused as well
    assert walls.add_brick(id="global:ef-migrations", body="Orchard does this").startswith("Error: Refused")


def test_context_and_search_read_both_walls(walls):
    walls.add_brick(title="Harvest rules", id="harvest", body="Trees yield apples every 600 ticks.")
    walls.add_brick(title="Migrations", id="db-migrations", body="Schema changes go through migrations.")
    walls.add_brick(title="EF Core migrations at startup", id="ef-migrations", scope="global",
                    body="Run Migrate() at startup; never EnsureCreated with migrations.")
    walls.add_brick(title="SQLite WAL mode", id="sqlite-wal", scope="global", builds_on=["ef-migrations"],
                    body="journal_mode=WAL lets readers work during a write.")
    ctx = walls.get_context("EF Core migrations startup")
    assert "## Migrations (db-migrations" in ctx
    assert "# General knowledge (global wall" in ctx and "(global:ef-migrations, concept)" in ctx
    assert ctx.index("db-migrations") < ctx.index("global:ef-migrations")  # project first
    assert "WEAK MATCH" not in ctx
    ctx = walls.get_context("harvest apples ticks")
    assert "global wall" not in ctx  # no good global match: no global section
    assert "global:sqlite-wal" in walls.get_context("global:sqlite-wal")
    hits = json.loads(walls.search("migrations"))
    assert {h["id"]: h["wall"] for h in hits} == {"db-migrations": "project", "global:ef-migrations": "global"}
    brick = json.loads(walls.get_brick("global:sqlite-wal"))
    assert brick["id"] == "global:sqlite-wal" and brick["out_edges"][0]["id"] == "global:ef-migrations"
    assert json.loads(walls.overview())["global_wall"] == 2
    assert [b["id"] for b in json.loads(walls.list_bricks(scope="global"))] == [
        "global:ef-migrations", "global:sqlite-wal"]
    assert "same wall" in walls.link("harvest", "global:ef-migrations")
    assert "later version" in walls.add_brick(id="harvest", builds_on=["global:ef-migrations"])
    assert json.loads(walls.delete_brick("global:sqlite-wal"))["deleted"] == "global:sqlite-wal"


def test_without_a_global_wall_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHBRICK_DB", str(tmp_path / "p.db"))
    server._store = server._global = None
    try:
        server.add_brick(title="Harvest", id="harvest", body="apples")
        assert "global" not in server.get_context("harvest apples")
        assert "no global wall" in server.add_brick(title="X", body="y", scope="global")
        assert "global_wall" not in json.loads(server.overview())
    finally:
        server._store.close()
        server._store = None
