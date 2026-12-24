"""What a new user's machine and new GitHub repository look like (no owner data, no labels)."""
import json
import subprocess
from pathlib import Path

from cimcime.state_store import GitHubIssuesStore, Phase


class EmptyRepo(GitHubIssuesStore):
    """A repository with no issues and no labels, refusing unknown labels as `gh` does."""

    def __init__(self) -> None:
        super().__init__("someone/their-repo")
        self.labels: set[str] = set()
        self.issues: list[dict] = []

    def _run(self, args: list[str]) -> str:
        def need(flag: str) -> list[str]:
            names = [args[i + 1] for i, a in enumerate(args) if a == flag]
            for name in names:
                if name not in self.labels and flag != "--remove-label":
                    raise subprocess.CalledProcessError(1, args, stderr=f"could not add label: '{name}' not found")
            return names

        verb = args[:2]
        if verb == ["label", "create"]:
            if args[2] in self.labels:
                raise subprocess.CalledProcessError(1, args, stderr="already exists")
            self.labels.add(args[2])
            return ""
        if verb == ["issue", "list"]:
            return json.dumps(self.issues)
        if verb == ["issue", "create"]:
            number = len(self.issues) + 1
            self.issues.append({
                "number": number,
                "title": args[args.index("--title") + 1],
                "body": args[args.index("--body") + 1],
                "labels": [{"name": n} for n in need("--label")],
                "comments": [],
            })
            return f"https://github.com/someone/their-repo/issues/{number}\n"
        issue = self.issues[int(args[2]) - 1]
        if verb == ["issue", "view"]:
            return json.dumps(issue)
        added, removed = need("--add-label"), need("--remove-label")
        issue["labels"] = [l for l in issue["labels"] if l["name"] not in removed] + [{"name": n} for n in added]
        return ""


def test_phase_works_in_a_new_repository():
    store = EmptyRepo()
    assert store.get_phase() == Phase.LEARNING
    store.set_phase(Phase.RUNTIME)
    assert store.get_phase() == Phase.RUNTIME


def test_topics_can_be_created_in_a_new_repository():
    store = EmptyRepo()
    record = store.create_topic("t-one", "data-engineering", "T one", ["https://example.org"])
    assert record.topic_id == "t-one"
    assert store.flag_needs_better_sources("t-one").needs_better_sources


def test_alert_texts_do_not_assume_the_owners_computer():
    src = Path(__file__).resolve().parents[1] / "src" / "cimcime"
    for name in ("watchdog.py", "startcheck.py"):
        assert "Mac mini" not in (src / name).read_text(encoding="utf-8")
