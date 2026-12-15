import json
import subprocess

import pytest

from graphbrick.branches import main as shelve_main
from graphbrick.branches import unmerged
from graphbrick.hooks import session_start
from graphbrick.store import BrickStore


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def _commit(root, path, text, message):
    f = root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    _git(root, "add", path)
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    _git(root, "config", "commit.gpgsign", "false")
    (root / ".graphbrick" / "bricks").mkdir(parents=True)
    store =BrickStore(root / ".graphbrick" / "graphbrick.db", root=root,
                       bricks_dir=root / ".graphbrick" / "bricks")
    store.upsert_brick("Walls and gates", "Stone walls block units.", id="walls")
    store.close()
    _commit(root, ".graphbrick/bricks/walls.md",
            (root / ".graphbrick" / "bricks" / "walls.md").read_text(encoding="utf-8"), "walls")
    _git(root, "switch", "-q", "-c", "repair-alt")
    _commit(root, "src/repair.cs", "class Repair {}", "feat: javítás minden épületre\n\nPriority: fewest builders.")
    _commit(root, ".graphbrick/bricks/repair-alt.md",
            "---\ntitle: Repair of any building\nkind: concept\nstatus: built\n---\nAny own building can be repaired.\n",
            "brick")
    _git(root, "switch", "-q", "main")
    _git(root, "switch", "-q", "-c", "done")
    _commit(root, "src/done.cs", "x", "merged work")
    _git(root, "switch", "-q", "main")
    _git(root, "merge", "-q", "done")
    return root


def test_unmerged_lists_only_work_missing_from_main(repo):
    base, found = unmerged(repo)
    assert base == "main"
    assert [b["branch"] for b in found] == ["repair-alt"]  # 'done' is merged
    _git(repo, "switch", "-q", "repair-alt")
    assert unmerged(repo)[1] == []  # the branch checked out is work in progress, not forgotten


def test_session_start_lists_unmerged_branches(repo, capsys):
    db = repo / ".graphbrick" / "graphbrick.db"
    session_start(["--db", str(db), "--root", str(repo)])
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "1 branch(es) hold work that is not in main" in out
    assert "- repair-alt (" in out and "): brick\n" in out  # the newest commit names the branch
    assert "- walls: Walls and gates" in out  # the catalog is still there
    session_start(["--db", str(db), "--root", str(repo), "--no-branches"])
    assert "repair-alt" not in capsys.readouterr().out


def test_shelve_tags_the_branch_and_records_it_as_a_brick(repo, capsys):
    db = repo / ".graphbrick" / "graphbrick.db"
    assert shelve_main(["repair-alt", "--why", "We kept repair to fortifications.", "--delete",
                        "--db", str(db), "--root", str(repo)]) == 0
    printed = capsys.readouterr().out
    assert "tag archive/repair-alt" in printed and "deleted local branch" in printed
    assert _git(repo, "branch", "--list", "repair-alt") == ""
    assert _git(repo, "rev-parse", "archive/repair-alt:src/repair.cs")  # the work is kept

    text = (repo / ".graphbrick" / "bricks" / "shelved-repair-alt.md").read_text(encoding="utf-8")
    assert "status: shelved" in text and "Shelved branch repair-alt: feat: javítás minden épületre" in text
    assert "Why not merged: We kept repair to fortifications." in text
    assert "Priority: fewest builders." in text and "- src/repair.cs" in text
    assert "- repair-alt (new): Repair of any building" in text
    assert "git switch -c repair-alt archive/repair-alt" in text

    st = BrickStore(db, root=repo)
    try:
        assert "SHELVED, on an unmerged branch" in st.get_context("shelved-repair-alt")
        assert any(h["id"] == "shelved-repair-alt" and h["status"] == "shelved"
                   for h in st.search("repair priority builders"))
    finally:
        st.close()


def test_shelve_refuses_a_merged_branch_and_a_missing_one(repo, capsys):
    db = repo / ".graphbrick" / "graphbrick.db"
    assert shelve_main(["done", "--db", str(db), "--root", str(repo)]) == 1
    assert shelve_main(["nope", "--db", str(db), "--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "nothing to shelve" in err and "no branch 'nope'" in err
