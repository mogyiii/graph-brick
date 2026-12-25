import subprocess

import pytest

from graphbrick import server, signpost


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, stdin=subprocess.DEVNULL)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "src" / "Prices.cs").write_text(
        "class Prices\n{\n" + "    // filler\n" * 30 + "    \"LIGHTHOUSE\" => (wood: 60, stone: 120),\n}\n", encoding="utf-8")
    (root / "src" / "Beam.cs").write_text("public const int BeamHalfWidth = 8;\n", encoding="utf-8")
    (root / "docs" / "rules.md").write_text("# Rules\n\n## Harbour\nA harbour gives 4 food per cycle.\n", encoding="utf-8")
    (root / "untracked.md").write_text("The lighthouse secret is not in git.\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "src", "docs")
    return root


@pytest.fixture
def srv(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHBRICK_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("GRAPHBRICK_ROOT", str(repo))
    monkeypatch.delenv("GRAPHBRICK_SIGNPOST", raising=False)
    server._store = server._files = None
    yield server
    server._store.close()
    server._store = server._files = None


def test_points_at_the_line_and_only_at_tracked_files(repo):
    text = signpost.section(signpost.FileIndex(repo), "lighthouse stone cost")
    assert "src/Prices.cs:33" in text and "stone: 120" in text
    assert "untracked" not in text


def test_camel_case_words_match(repo):
    assert "src/Beam.cs:1" in signpost.section(signpost.FileIndex(repo), "beam half width")


def test_nothing_relevant_gives_nothing(repo):
    assert signpost.section(signpost.FileIndex(repo), "password reset") == ""


def test_changed_and_removed_files_are_reread(repo, monkeypatch):
    monkeypatch.setattr(signpost, "RECHECK_SECONDS", 0)
    index = signpost.FileIndex(repo)
    assert "4 food" in signpost.section(index, "harbour food")
    (repo / "docs" / "rules.md").write_text("# Rules\n\n## Harbour\nA harbour gives 25 food per cycle.\n", encoding="utf-8")
    assert "25 food" in signpost.section(index, "harbour food")
    (repo / "docs" / "rules.md").unlink()
    assert signpost.section(index, "harbour food") == ""


def test_the_section_stays_within_its_budget(repo):
    assert len(signpost.section(signpost.FileIndex(repo), "harbour food lighthouse stone beam width", 300)) <= 300


def test_outside_git_there_is_no_section(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a.md").write_text("harbour food\n", encoding="utf-8")
    assert signpost.section(signpost.FileIndex(tmp_path / "x"), "harbour food") == ""


def test_get_context_adds_file_lines_to_topics_not_to_ids(srv, monkeypatch):
    srv.add_brick(title="Lighthouse", body="Shines at night.", id="lighthouse")
    text = srv.get_context("lighthouse stone cost")
    assert "Shines at night" in text and "src/Prices.cs:33" in text
    assert "Prices.cs" not in srv.get_context("lighthouse")  # a brick id: the caller knows what it wants
    assert "4 food per cycle" in srv.get_context("harbour food")  # not in the graph at all
    monkeypatch.setenv("GRAPHBRICK_SIGNPOST", "0")
    assert "Prices.cs" not in srv.get_context("lighthouse stone cost")
