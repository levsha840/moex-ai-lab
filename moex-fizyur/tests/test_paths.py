from pathlib import Path

from app.paths import data_dir, data_file


def test_data_dir_uses_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "hosted"))
    path = data_dir()
    assert path == tmp_path / "hosted"
    assert path.is_dir()
    assert data_file("paper.json") == path / "paper.json"


def test_data_dir_defaults_next_to_app(monkeypatch):
    monkeypatch.delenv("DATA_DIR", raising=False)
    path = data_dir()
    assert path.name == "data"
    assert path.parent == Path(__file__).resolve().parent.parent
