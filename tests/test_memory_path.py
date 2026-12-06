from pathlib import Path

from cimcime import memory


def test_explicit_memory_db_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("CIMCIME_MEMORY_DB", str(tmp_path / "m.db"))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    assert memory.default_path() == tmp_path / "m.db"


def test_scratch_state_dir_keeps_memory_inside_it(monkeypatch, tmp_path):
    monkeypatch.delenv("CIMCIME_MEMORY_DB", raising=False)
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    assert memory.default_path() == tmp_path / "memory.db"


def test_production_default_unchanged(monkeypatch):
    monkeypatch.delenv("CIMCIME_MEMORY_DB", raising=False)
    monkeypatch.delenv("CIMCIME_STATE_DIR", raising=False)
    assert memory.default_path() == memory.DEFAULT_MEMORY_PATH
    assert isinstance(memory.DEFAULT_MEMORY_PATH, Path)
