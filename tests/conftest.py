import pytest


@pytest.fixture(autouse=True)
def private_global_wall(tmp_path_factory, monkeypatch):
    """Tests never touch the real ~/.graphbrick/global."""
    monkeypatch.setenv("GRAPHBRICK_GLOBAL", str(tmp_path_factory.mktemp("global")))
