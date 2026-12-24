import subprocess

import pytest

from graphbrick.review import as_markdown, main, review
from graphbrick.store import BrickStore


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def _write(root, path, text):
    f = root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(text.encode("utf-8"))


def _commit(root, message="change"):
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


def _brick(root, title, id, source):
    st = BrickStore(root / ".graphbrick" / "graphbrick.db", root=root)
    st.upsert_brick(title, "text", id=id, source=source)
    st.close()


DOC = "# Rules\n\n## Combat\nSpears beat riders.\n\n## Trade\nTax is 5%.\n"


@pytest.fixture(autouse=True)
def no_ci(monkeypatch):
    for name in ("CI_MERGE_REQUEST_DIFF_BASE_SHA", "GITHUB_BASE_REF", "GRAPHBRICK_ROOT"):
        monkeypatch.delenv(name, raising=False)


def _project(repo, root):
    _git(repo, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("commit.gpgsign", "false"),
                 ("core.autocrlf", "false")):
        _git(repo, "config", k, v)
    (root / ".graphbrick" / "bricks").mkdir(parents=True)
    _write(root, ".graphbrick/.gitignore", "*.db*\n")
    _write(root, "docs/rules.md", DOC)
    _write(root, "src/wall.py", "MAX_HP = 100\nOTHER = 1\n")
    _write(root, "src/old.py", "x = 1\n")
    _brick(root, "Combat rules", "combat", "docs/rules.md#combat")
    _brick(root, "Trade rules", "trade", "docs/rules.md#trade")
    _brick(root, "Wall strength", "wall", "src/wall.py#MAX_HP")
    _brick(root, "Old outdated thing", "old", ["src/old.py", "https://example.org/x"])
    _commit(repo, "graph")
    _write(root, "src/old.py", "x = 2\n")
    _commit(repo, "makes 'old' outdated on main")
    _git(repo, "switch", "-q", "-c", "feature")
    return root


@pytest.fixture
def repo(tmp_path):
    return _project(tmp_path, tmp_path)


def _ids(r):
    return [b["id"] for b in r["affected"]]


def test_only_the_touched_section_or_symbol_counts(repo):
    _write(repo, "docs/rules.md", DOC.replace("5%", "7%"))
    _write(repo, "src/wall.py", "MAX_HP = 100\nOTHER = 2\n")
    _commit(repo)
    r = review(repo, "main")
    assert _ids(r) == ["trade"]
    assert r["affected"][0]["sources"] == [{"source": "docs/rules.md#trade", "reason": "section / symbol changed"}]


def test_a_brick_updated_in_the_same_change_is_fine(repo):
    _write(repo, "src/wall.py", "MAX_HP = 200\n")
    _brick(repo, "Wall strength", "wall", "src/wall.py#MAX_HP")
    _commit(repo)
    r = review(repo, "main")
    assert _ids(r) == [] and r["updated"] == ["wall"]
    _write(repo, "src/wall.py", "MAX_HP = 300\n")  # changed again after the brick was written
    _commit(repo)
    assert _ids(review(repo, "main")) == ["wall"]


def test_outdated_before_is_counted_not_blamed(repo):
    _write(repo, "src/old.py", "x = 3\n")
    _commit(repo)
    r = review(repo, "main")
    assert _ids(r) == [] and r["already_outdated"] == ["old"]


def test_changes_on_main_after_the_fork_do_not_count(repo):
    _write(repo, "docs/new.md", "new\n")
    _commit(repo)
    _git(repo, "switch", "-q", "main")
    _write(repo, "src/wall.py", "MAX_HP = 1\n")
    _commit(repo)
    assert _ids(review(repo, "main", "feature")) == []


def test_moved_and_deleted_sources(repo):
    _git(repo, "mv", "src/wall.py", "src/fort.py")
    _git(repo, "rm", "-q", "docs/rules.md")
    _commit(repo)
    r = {b["id"]: b["sources"][0]["reason"] for b in review(repo, "main")["affected"]}
    assert r == {"wall": "file moved to src/fort.py", "combat": "file missing", "trade": "file missing"}


def test_line_endings_and_uncommitted_changes_do_not_count(repo):
    _write(repo, "docs/rules.md", DOC.replace("\n", "\r\n"))
    _commit(repo)
    _write(repo, "src/wall.py", "MAX_HP = 5\n")
    assert _ids(review(repo, "main")) == []


def test_project_in_a_subfolder_with_accented_file_names(tmp_path):
    root = _project(tmp_path, tmp_path / "app")
    _write(root, "docs/térkép.md", "a\n")
    _brick(root, "Map", "map", "docs/térkép.md")
    _commit(tmp_path)
    _git(tmp_path, "switch", "-q", "-c", "next")
    _write(root, "docs/térkép.md", "b\n")
    _commit(tmp_path)
    assert _ids(review(root, "feature")) == ["map"]


def test_command_formats_exit_codes_and_ci_defaults(repo, capsys, monkeypatch):
    _brick(repo, "Trade | <b> @someone á", "trade", "docs/rules.md#trade")
    _write(repo, "docs/rules.md", DOC.replace("5%", "7%"))
    _write(repo, ".graphbrick/bricks/bad.md", "<<<<<<< HEAD\n")
    _commit(repo)
    assert main(["--root", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "1 brick(s) may be outdated" in out and "bad: unresolved git merge conflict" in out
    monkeypatch.setenv("CI_MERGE_REQUEST_DIFF_BASE_SHA", _git(repo, "rev-parse", "main").strip())
    assert main(["--root", str(repo), "--strict", "--format", "markdown"]) == 1
    out = capsys.readouterr().out
    assert "| `trade` | Trade \\| &lt;b> @\u200bsomeone á | `docs/rules.md#trade` (section / symbol changed) |" in out
    monkeypatch.delenv("CI_MERGE_REQUEST_DIFF_BASE_SHA")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")  # origin/main is not there
    assert main(["--root", str(repo)]) == 2
    assert "origin/main" in capsys.readouterr().err


def test_nothing_affected(repo, capsys):
    _write(repo, "readme.md", "x")
    _commit(repo)
    assert main(["--root", str(repo), "--strict"]) == 0
    assert "OK: this change leaves no brick outdated." in capsys.readouterr().out
    assert "leaves no brick outdated" in as_markdown(review(repo, "main"))


def test_a_change_inside_a_function_counts(repo):
    _write(repo, "src/body.cs", "int F()\n{\n    return 1;\n}\nint G()\n{\n    return 1;\n}\n")
    _brick(repo, "F", "body-f", "src/body.cs#F")
    _brick(repo, "G", "body-g", "src/body.cs#G")
    _commit(repo)
    base = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo, "src/body.cs", "int F()\n{\n    return 2;\n}\nint G()\n{\n    return 1;\n}\n")
    _commit(repo)
    assert [a["id"] for a in review(repo, base)["affected"]] == ["body-f"]
