from pathlib import Path

import pytest

from cimcime.roadmap import CATEGORY_SLUGS, PARKABLE_AGENTS, parked_agents, unpark_agents

REPO = Path(__file__).parent.parent


def test_parkable_set_is_the_category_slugs_plus_topic_agent():
    assert PARKABLE_AGENTS == set(CATEGORY_SLUGS.values()) | {"topic-agent"}
    assert len(PARKABLE_AGENTS) == 13


def test_all_thirteen_are_parked_and_none_left_in_agents():
    assert set(parked_agents()) == PARKABLE_AGENTS
    for name in PARKABLE_AGENTS:
        assert not (REPO / ".claude" / "agents" / f"{name}.md").exists()
    assert (REPO / ".claude" / "agents-parked" / "README.md").is_file()


def test_the_kept_agents_are_still_listed():
    for name in ("cimcime", "worker", "board", "turkish-translator"):
        assert (REPO / ".claude" / "agents" / f"{name}.md").is_file()


def _fake_root(tmp_path: Path, names: list[str]) -> Path:
    parked = tmp_path / ".claude" / "agents-parked"
    parked.mkdir(parents=True)
    (parked / "README.md").write_text("readme")
    for n in names:
        (parked / f"{n}.md").write_text(n)
    return tmp_path


def test_unpark_round_trip(tmp_path: Path):
    root = _fake_root(tmp_path, ["topic-agent", "data-engineering"])

    assert parked_agents(root) == ["data-engineering", "topic-agent"]
    assert unpark_agents(root) == ["data-engineering", "topic-agent"]

    assert parked_agents(root) == []
    assert (root / ".claude" / "agents" / "topic-agent.md").read_text() == "topic-agent"
    assert (root / ".claude" / "agents-parked" / "README.md").exists()


def test_unpark_refuses_to_overwrite(tmp_path: Path):
    root = _fake_root(tmp_path, ["topic-agent"])
    (root / ".claude" / "agents").mkdir()
    (root / ".claude" / "agents" / "topic-agent.md").write_text("live")

    with pytest.raises(FileExistsError):
        unpark_agents(root)
    assert (root / ".claude" / "agents" / "topic-agent.md").read_text() == "live"
    assert parked_agents(root) == ["topic-agent"]


def test_nothing_parked_when_dir_is_missing(tmp_path: Path):
    assert parked_agents(tmp_path) == []
    assert unpark_agents(tmp_path) == []
