import json
import subprocess
from pathlib import Path

from graphbrick import init as gi
from graphbrick.store import BrickStore


def test_init_sets_up_everything_once(tmp_path):
    (tmp_path / "CLAUDE.md").write_bytes(b"# Proj\r\n\r\nSome rules.\r\n")
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"permissions": {"allow": ["Read"]},
                                    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}))

    out = gi.init_project(tmp_path, mcp="project")
    assert out[0].startswith("graph: ")
    assert (tmp_path / ".graphbrick" / "bricks").is_dir()
    assert "*.db" in (tmp_path / ".graphbrick" / ".gitignore").read_text()

    db = tmp_path / ".graphbrick" / "graphbrick.db"
    store = BrickStore(db)
    assert store.list_bricks() == []
    store.close()

    mcp = json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["graphbrick"]
    assert mcp["env"]["GRAPHBRICK_DB"] == db.resolve().as_posix()
    assert mcp["env"]["GRAPHBRICK_ROOT"] == tmp_path.resolve().as_posix()
    assert mcp["args"][-1] == "graphbrick.server"

    md = (tmp_path / "CLAUDE.md").read_bytes().decode()
    assert md.startswith("# Proj\r\n\r\nSome rules.\r\n\r\n## Project knowledge: graphbrick first\r\n")
    assert "\n" not in md.replace("\r\n", "")

    data = json.loads(settings.read_text())
    assert data["permissions"] == {"allow": ["Read"]}
    cmds = [h["command"] for g in data["hooks"]["SessionStart"] for h in g["hooks"]]
    assert cmds[0] == "echo hi"
    assert " run --no-sync python -m graphbrick.hooks --db " in cmds[1] and db.resolve().as_posix() in cmds[1]

    before = {p: p.read_bytes() for p in [tmp_path / "CLAUDE.md", settings, tmp_path / ".mcp.json"]}
    again = gi.init_project(tmp_path, mcp="project")
    assert all("already" in line for line in again[:4])
    assert {p: p.read_bytes() for p in before} == before


def test_init_new_project_creates_claude_md(tmp_path):
    gi.init_project(tmp_path, mcp="none")
    assert "graphbrick first" in (tmp_path / "CLAUDE.md").read_text()
    assert not (tmp_path / ".mcp.json").exists()


def test_init_keeps_broken_settings(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text("{ not json")
    out = gi.init_project(tmp_path, mcp="none")
    assert any("NOT set" in line for line in out)
    assert settings.read_text() == "{ not json"


def test_init_local_uses_claude_cli(tmp_path, monkeypatch):
    monkeypatch.setattr(gi.shutil, "which", lambda name: "/bin/claude" if name == "claude" else None)
    calls = []

    def fake(cmd, cwd):
        calls.append(cmd)
        code = 1 if cmd[1:3] == ["mcp", "get"] else 0
        return subprocess.CompletedProcess(cmd, code, "", "")

    line = gi.init_mcp(tmp_path, tmp_path / "g.db", "local", run=fake)
    assert "registered" in line
    add = calls[1]
    assert add[:6] == ["/bin/claude", "mcp", "add", "-s", "local", "graphbrick"]
    assert f"GRAPHBRICK_ROOT={tmp_path.resolve().as_posix()}" in add
    assert add[add.index("--") + 1:][-1] == "graphbrick.server"

    def registered(cmd, cwd):
        return subprocess.CompletedProcess(cmd, 0, "", "")
    assert "already" in gi.init_mcp(tmp_path, tmp_path / "g.db", "local", run=registered)


def test_init_local_without_cli_prints_command(tmp_path, monkeypatch):
    monkeypatch.setattr(gi.shutil, "which", lambda name: None)
    line = gi.init_mcp(tmp_path, tmp_path / "g.db", "local")
    assert "NOT set" in line and "claude mcp add -s local graphbrick" in line


def test_init_updates_a_hook_that_reinstalls_on_every_start(tmp_path):
    from graphbrick.init import init_hook
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    old = "uv --directory D:/g run graphbrick-stale --db D:/x/g.db --root D:/x --no-catalog"
    path.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": old}]}]}}))
    assert "updated" in init_hook(tmp_path, tmp_path / "g.db")
    hooks = json.loads(path.read_text())["hooks"]["SessionStart"]
    assert [h["command"] for g in hooks for h in g["hooks"]] == [
        "uv --directory D:/g run --no-sync python -m graphbrick.hooks --db D:/x/g.db --root D:/x --no-catalog"]
    assert "already" in init_hook(tmp_path, tmp_path / "g.db")


def test_the_launched_modules_can_run():
    import importlib
    from graphbrick.init import MODULES
    for module in MODULES.values():
        assert callable(importlib.import_module(module).main)
