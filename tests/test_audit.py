import os
import random
import subprocess

import pytest

from graphbrick.audit import candidates, main, mark_done
from graphbrick.store import BrickError, BrickStore


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    for name in ("GRAPHBRICK_DB", "GRAPHBRICK_ROOT"):
        monkeypatch.delenv(name, raising=False)


def _git(root, *args, date=None):
    env = dict(os.environ, **({"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date} if date else {}))
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def _commit(root, date):
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "x", date=date)


def _open(root):
    return BrickStore(root / ".graphbrick" / "graphbrick.db", root=root)


def _add(root, id, body="text", **kw):
    st = _open(root)
    st.upsert_brick(id.title(), body, id=id, **kw)
    st.close()


def _ids(root, **kw):
    st = _open(root)
    try:
        return [b["id"] for b in candidates(st, **kw)["bricks"]]
    finally:
        st.close()


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("commit.gpgsign", "false"),
                 ("core.autocrlf", "false")):
        _git(tmp_path, "config", k, v)
    (tmp_path / ".graphbrick" / "bricks").mkdir(parents=True)
    (tmp_path / ".graphbrick" / ".gitignore").write_text("*.db*\n")
    (tmp_path / "a.py").write_text("x = 1\n")
    for day, name in (("03", "old"), ("05", "árvíz"), ("09", "new")):
        _add(tmp_path, name, source="a.py", kind="rule" if name == "new" else "fact", tags=["t-" + name])
        _commit(tmp_path, f"2026-01-{day}T12:00:00+00:00")
    return tmp_path


def test_the_longest_unchecked_comes_first(repo):
    assert _ids(repo) == ["old", "árvíz", "new"]


def test_done_moves_a_brick_to_the_end(repo):
    st = _open(repo)
    mark_done(st, ["old"])
    st.close()
    assert _ids(repo) == ["árvíz", "new", "old"]


def test_a_later_commit_counts_over_an_earlier_check(repo):
    st = _open(repo)
    mark_done(st, ["old"], now="2026-01-04T00:00:00+00:00")
    st.close()
    _add(repo, "old", body="corrected")
    _commit(repo, "2026-01-20T12:00:00+00:00")
    assert _ids(repo) == ["árvíz", "new", "old"]


@pytest.mark.parametrize("stage", [False, True])
def test_an_uncommitted_correction_counts(repo, stage):
    _add(repo, "old", body="corrected")
    if stage:
        _git(repo, "add", "-A")
    assert _ids(repo) == ["árvíz", "new", "old"]


def test_done_with_an_unknown_id_records_nothing(repo):
    st = _open(repo)
    with pytest.raises(BrickError):
        mark_done(st, ["old", "nope"])
    st.close()
    assert _ids(repo)[0] == "old"


def test_outdated_planned_and_shelved_bricks_are_left_out(repo):
    (repo / "b.py").write_text("y = 1\n")
    _add(repo, "outdated", source="b.py")
    (repo / "b.py").write_text("y = 2\n")
    _add(repo, "later", status="planned")
    _add(repo, "dropped", status="shelved")
    st = _open(repo)
    found = candidates(st)
    st.close()
    assert {b["id"] for b in found["bricks"]} == {"old", "árvíz", "new"} and found["outdated"] == 1


def test_filters(repo):
    assert _ids(repo, kind="rule") == ["new"]
    assert _ids(repo, tag="T-old") == ["old"]


def test_bricks_of_one_commit_are_drawn_at_random(repo):
    for i in range(6):
        _add(repo, f"same-{i}")
    _commit(repo, "2026-01-01T12:00:00+00:00")
    orders = {tuple(_ids(repo, rng=random.Random(seed))[:6]) for seed in range(5)}
    assert len(orders) > 1 and all(set(o) == {f"same-{i}" for i in range(6)} for o in orders)


def test_without_git_or_brick_files(tmp_path):
    (tmp_path / ".graphbrick").mkdir()
    _add(tmp_path, "one")
    assert _ids(tmp_path) == ["one"]
    (tmp_path / ".graphbrick" / "bricks").mkdir()
    assert _ids(tmp_path) == ["one"]


def test_command(repo, capsys):
    assert main(["--root", str(repo), "--count", "1"]) == 0
    out = capsys.readouterr().out
    assert "## old (fact, last checked 2026-01-03)" in out and "- a.py" in out and "(1 of 3 bricks)" in out
    assert '"No findings" is a good result' in out and "## new" not in out
    assert main(["--root", str(repo), "--done", "old"]) == 0
    capsys.readouterr()
    assert main(["--root", str(repo), "--list", "--count", "1"]) == 0
    assert "2026-01-05  árvíz" in capsys.readouterr().out
    assert main(["--root", str(repo), "--done", "nope"]) == 2


def test_a_folder_without_a_graph_is_left_alone(tmp_path, capsys):
    assert main(["--root", str(tmp_path)]) == 2
    assert "no graph" in capsys.readouterr().err and not list(tmp_path.iterdir())
