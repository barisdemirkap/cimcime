from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# Display title (as it appears in the research doc's "## N. Title" headings) -> category slug
# (as used everywhere else: state-store categories, the 9 .claude/agents/*.md files). "Documentation"
# folds into "client-engagement-delivery" - see that agent's framing paragraph for why.
CATEGORY_SLUGS: dict[str, str] = {
    "FDE Role & Career Path": "fde-role-career",
    "Core Software Engineering Foundations": "core-software-engineering",
    "AI & LLM Engineering": "ai-llm-engineering",
    "AI Coding Tools": "ai-coding-tools",
    "Cloud, Infrastructure & DevOps": "platform-infra-devops",
    "Data Engineering": "data-engineering",
    "Integration & Enterprise Systems": "integration-enterprise-systems",
    "Client Engagement & Delivery": "client-engagement-delivery",
    "Business & Strategy": "business-strategy",
    "Documentation": "client-engagement-delivery",
    # User-requested extension (2026-11-11), outside the original 97-topic Learning Phase;
    # lives in its own research doc (EXTENSION_RESEARCH_DOC_PATHS).
    "IoT & Electronics": "iot-electronics",
    "UI & Product Development": "ui-product-development",
    # User-requested extension (2026-12-16): build a business and turn it into revenue (FarmWatch).
    "Venture Building & GTM": "venture-building-gtm",
}

DEFAULT_RESEARCH_DOC_PATH = (
    Path(__file__).parent.parent.parent / "docs" / "research" / "forward-deployed-engineer-roadmap.md"
)

EXTENSION_RESEARCH_DOC_PATHS: tuple[Path, ...] = (
    Path(__file__).parent.parent.parent / "docs" / "research" / "iot-electronics-roadmap.md",
    Path(__file__).parent.parent.parent / "docs" / "research" / "ui-product-roadmap.md",
    Path(__file__).parent.parent.parent / "docs" / "research" / "venture-building-gtm-roadmap.md",
)

# Learning-phase agents parked out of .claude/agents/ (they cost tokens every turn while unused).
# See .claude/agents-parked/README.md. Explicit, owner-initiated unparking only (ADR-0003).
_REPO_ROOT = Path(__file__).parent.parent.parent
PARKABLE_AGENTS: frozenset[str] = frozenset(CATEGORY_SLUGS.values()) | {"topic-agent"}


def parked_agents(root: Path | None = None) -> list[str]:
    """Sorted names of Learning-phase agents currently sitting in `.claude/agents-parked/`."""
    parked_dir = (root or _REPO_ROOT) / ".claude" / "agents-parked"
    if not parked_dir.is_dir():
        return []
    return sorted(p.stem for p in parked_dir.glob("*.md") if p.stem in PARKABLE_AGENTS)


def unpark_agents(root: Path | None = None) -> list[str]:
    """Move every parked agent back into `.claude/agents/`; returns the names moved. Refuses to
    overwrite an existing agent file. Takes effect at the next session start."""
    base = (root or _REPO_ROOT) / ".claude"
    names = parked_agents(root)
    for name in names:
        if (base / "agents" / f"{name}.md").exists():
            raise FileExistsError(f"{name}.md already exists in .claude/agents/")
    (base / "agents").mkdir(parents=True, exist_ok=True)
    for name in names:
        (base / "agents-parked" / f"{name}.md").rename(base / "agents" / f"{name}.md")
    return names


# `##` headings that are deliberately not categories (notes, not topics).
NON_CATEGORY_HEADINGS: frozenset[str] = frozenset({"Gaps / notes"})


def unmapped_category_headings(research_doc_path: Path) -> list[str]:
    """`##` headings that are neither a known category nor an allowed non-category heading -
    `topic_entries` silently drops everything under these, so tests assert this is empty."""
    found = []
    for line in research_doc_path.read_text().splitlines():
        match = _CATEGORY_HEADING_RE.match(line)
        if match and match.group(1) not in CATEGORY_SLUGS and match.group(1) not in NON_CATEGORY_HEADINGS:
            found.append(match.group(1))
    return found


_CATEGORY_HEADING_RE = re.compile(r"^## (?:\d+\.\s*)?(.+?)\s*$")
_TOPIC_HEADING_RE = re.compile(r"^### (.+?)\s*$")
_RESOURCE_URL_RE = re.compile(r"\]\((https?://[^)]+)\)")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(title: str) -> str:
    return _SLUG_RE.sub("-", title.lower()).strip("-")


@dataclass(frozen=True)
class RoadmapTopic:
    topic_id: str
    category: str
    title: str
    resources: tuple[str, ...]


def topic_entries(research_doc_path: Path) -> list[RoadmapTopic]:
    """Every topic in the research doc, with its real title and resource URLs - the single
    parse both the seeding script and `expected_topics`/`expected_topic_counts` build on, so
    there's one parser rather than two drifting copies of the same heading-walking logic.
    Unrecognized `##` sections (e.g. "Gaps / notes") stop collecting until the next recognized
    one."""
    entries: list[RoadmapTopic] = []
    current_slug: str | None = None
    current_title: str | None = None
    current_resources: list[str] = []

    def emit() -> None:
        if current_slug is not None and current_title is not None:
            entries.append(
                RoadmapTopic(
                    topic_id=_slugify(current_title),
                    category=current_slug,
                    title=current_title,
                    resources=tuple(current_resources),
                )
            )

    for line in research_doc_path.read_text().splitlines():
        category_heading = _CATEGORY_HEADING_RE.match(line)
        if category_heading:
            emit()
            current_title, current_resources = None, []
            current_slug = CATEGORY_SLUGS.get(category_heading.group(1))
            continue

        topic_heading = _TOPIC_HEADING_RE.match(line)
        if current_slug is not None and topic_heading:
            emit()
            current_title, current_resources = topic_heading.group(1), []
            continue

        if current_title is not None:
            url_match = _RESOURCE_URL_RE.search(line)
            if url_match:
                current_resources.append(url_match.group(1))

    emit()
    return entries


def expected_topics(research_doc_path: Path) -> dict[str, set[str]]:
    """The true expected topic roster per category slug. Identity, not just a count, so a
    mislabeled or duplicate topic can't make a category look complete when the real expected
    topics are still untouched."""
    topics: dict[str, set[str]] = {}
    for entry in topic_entries(research_doc_path):
        topics.setdefault(entry.category, set()).add(entry.topic_id)
    return topics


def expected_topic_counts(research_doc_path: Path) -> dict[str, int]:
    """Convenience view of `expected_topics` for callers that only need the tally (e.g. display)."""
    return {category: len(ids) for category, ids in expected_topics(research_doc_path).items()}
