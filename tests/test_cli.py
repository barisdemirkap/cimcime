import json

import pytest

from cimcime.cli import run
from cimcime.state_store import InMemoryStore, Phase, TopicStatus


@pytest.fixture
def store() -> InMemoryStore:
    store = InMemoryStore()
    store.create_topic(
        topic_id="rag",
        category="ai-llm-engineering",
        title="RAG",
        resources=["https://example.com/rag-article"],
    )
    return store


def test_get_topic_prints_the_current_record_as_json(store: InMemoryStore):
    output = run(["get-topic", "rag"], store)

    record = json.loads(output)
    assert record["topic_id"] == "rag"
    assert record["category"] == "ai-llm-engineering"
    assert record["status"] == "needs_research"
    assert record["resources"] == ["https://example.com/rag-article"]
    assert record["findings"] == []


def test_get_topic_on_an_unknown_topic_raises(store: InMemoryStore):
    with pytest.raises(ValueError):
        run(["get-topic", "does-not-exist"], store)


def test_get_topic_reports_needs_better_sources(store: InMemoryStore):
    assert json.loads(run(["get-topic", "rag"], store))["needs_better_sources"] is False


def test_flag_needs_better_sources_sets_the_flag(store: InMemoryStore):
    output = run(["flag-needs-better-sources", "rag"], store)

    assert json.loads(output)["needs_better_sources"] is True


def test_update_status_changes_the_topic_status(store: InMemoryStore):
    output = run(["update-status", "rag", "researched"], store)

    assert json.loads(output)["status"] == "researched"


def test_add_finding_appends_to_the_topic_findings(store: InMemoryStore):
    output = run(["add-finding", "rag", "a real finding"], store)

    assert json.loads(output)["findings"] == ["a real finding"]


def test_category_status_tallies_without_posting_anything(store: InMemoryStore):
    store.create_topic(topic_id="mcp", category="ai-llm-engineering", title="MCP", resources=[])
    run(["update-status", "rag", "researched"], store)

    output = run(["category-status", "ai-llm-engineering"], store)

    result = json.loads(output)
    assert result["category"] == "ai-llm-engineering"
    assert result["total"] == 2
    assert result["researched"] == 1
    assert "ai-llm-engineering" not in store.posted_rollups


def test_category_status_on_a_category_with_no_topics_yet(store: InMemoryStore):
    output = run(["category-status", "platform-infra-devops"], store)

    result = json.loads(output)
    assert result["total"] == 0
    assert result["researched"] == 0


def test_category_rollup_posts_the_same_summary_category_status_would_report(
    store: InMemoryStore,
):
    store.create_topic(topic_id="mcp", category="ai-llm-engineering", title="MCP", resources=[])
    run(["update-status", "rag", "researched"], store)

    status_result = json.loads(run(["category-status", "ai-llm-engineering"], store))
    rollup_result = json.loads(run(["category-rollup", "ai-llm-engineering"], store))

    assert rollup_result == status_result
    assert store.posted_rollups["ai-llm-engineering"] == [status_result["summary"]]


def test_phase_check_reports_per_category_breakdown_against_a_fake_roster(
    store: InMemoryStore, monkeypatch
):
    store.update_status("rag", TopicStatus.RESEARCHED)
    monkeypatch.setattr(
        "cimcime.cli.expected_topics", lambda path: {"ai-llm-engineering": {"rag"}}
    )

    output = run(["phase-check"], store)

    result = json.loads(output)
    assert result["complete"] is True
    assert result["breakdown"]["ai-llm-engineering"] == {
        "expected": 1,
        "settled": 1,
        "unsettled_topic_ids": [],
    }


def test_phase_check_reports_parked_agents_with_a_hint(store: InMemoryStore, monkeypatch):
    monkeypatch.setattr("cimcime.cli.expected_topics", lambda path: {"ai-llm-engineering": {"rag"}})

    result = json.loads(run(["phase-check"], store))

    assert "ai-llm-engineering" in result["parked_agents"]
    assert "topic-agent" in result["parked_agents"]
    assert "unpark-agents" in result["hint"]


def test_phase_check_has_no_hint_when_nothing_is_parked(store: InMemoryStore, monkeypatch):
    monkeypatch.setattr("cimcime.cli.expected_topics", lambda path: {"ai-llm-engineering": {"rag"}})
    monkeypatch.setattr("cimcime.cli.parked_agents", lambda: [])

    result = json.loads(run(["phase-check"], store))

    assert result["parked_agents"] == []
    assert "hint" not in result


def test_unpark_agents_is_a_local_command():
    from cimcime.cli import _LOCAL_COMMANDS

    assert "unpark-agents" in _LOCAL_COMMANDS


def test_phase_check_is_incomplete_when_a_category_is_short(store: InMemoryStore, monkeypatch):
    monkeypatch.setattr(
        "cimcime.cli.expected_topics",
        lambda path: {"ai-llm-engineering": {"rag", "mcp", "multi-agents", "x", "y"}},
    )

    result = json.loads(run(["phase-check"], store))

    assert result["complete"] is False
    assert result["breakdown"]["ai-llm-engineering"]["expected"] == 5
    assert result["breakdown"]["ai-llm-engineering"]["settled"] == 0


def test_get_phase_defaults_to_learning(store: InMemoryStore):
    assert json.loads(run(["get-phase"], store))["phase"] == "learning"


def test_set_phase_changes_it(store: InMemoryStore):
    output = run(["set-phase", "runtime"], store)

    assert json.loads(output)["phase"] == "runtime"
    assert json.loads(run(["get-phase"], store))["phase"] == "runtime"


def test_seed_creates_topics_from_a_fake_roster(store: InMemoryStore, monkeypatch):
    from cimcime.roadmap import RoadmapTopic

    monkeypatch.setattr(
        "cimcime.cli.topic_entries",
        lambda path: [
            RoadmapTopic(
                topic_id="docker",
                category="platform-infra-devops",
                title="Docker",
                resources=("https://example.com/docker",),
            )
        ],
    )

    result = json.loads(run(["seed"], store))

    assert result == {"created": 1, "skipped": 0}
    created = store.get_topic("docker")
    assert created.category == "platform-infra-devops"
    assert created.title == "Docker"
    assert created.resources == ("https://example.com/docker",)


def test_seed_is_safe_to_rerun_and_skips_existing_topics(store: InMemoryStore, monkeypatch):
    from cimcime.roadmap import RoadmapTopic

    monkeypatch.setattr(
        "cimcime.cli.topic_entries",
        lambda path: [
            RoadmapTopic(
                topic_id="rag",  # already created by the `store` fixture
                category="ai-llm-engineering",
                title="RAG",
                resources=(),
            ),
            RoadmapTopic(
                topic_id="docker",
                category="platform-infra-devops",
                title="Docker",
                resources=(),
            ),
        ],
    )

    first = json.loads(run(["seed"], store))
    second = json.loads(run(["seed"], store))

    assert first == {"created": 1, "skipped": 1}
    assert second == {"created": 0, "skipped": 2}
