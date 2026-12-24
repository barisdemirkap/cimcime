"""`cimcime cleanup`: one test per rule, on temporary repositories. GitHub is a bare repository on disk, reached
through `insteadOf`, so the copies carry a real GitHub address and nothing touches the network."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from cimcime import cleanup
from cimcime.cleanup import Remotes, Unknown, Work

DAY = 86400
SOURCES = {name: (lambda: []) for name in cleanup.SOURCES}


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name="file.txt", text="x"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", "-f", name)
    git(repo, "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


class Hub:
    """The projects root and the fake GitHub."""

    def __init__(self, tmp):
        self.root = (tmp / "Projects").resolve()
        self.root.mkdir()
        self.server = tmp / "server" / "acme" / "shop.git"
        self.merged: set[str] | None = set()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.server)], check=True)
        seed = tmp / "seed"
        subprocess.run(["git", "clone", "-q", "https://github.com/acme/shop.git", str(seed)], check=True, capture_output=True)
        git(seed, "checkout", "-q", "-B", "main")
        commit(seed, ".gitignore", ".venv/\nnode_modules/\n.env\nbuild/\ndata/\n__pycache__/\n")
        commit(seed, "uv.lock", "lock")
        git(seed, "push", "-q", "origin", "main")
        self.seed = seed
        self.clone("shop")  # the main copy

    def clone(self, name="shop-fix"):
        path = self.root / name
        if path.exists():
            return path
        subprocess.run(["git", "clone", "-q", "https://github.com/acme/shop.git", str(path)], check=True)
        return path

    def report(self, now=None, **sources):
        remotes = Remotes()

        def merged(repo):
            if self.merged is None:
                raise Unknown("gh: no network")
            return self.merged

        remotes._merged = merged
        named = {k.replace("_", " "): v for k, v in sources.items()}
        return cleanup.report(self.root, remotes, {**SOURCES, **named}, now or time.time() + 2 * DAY)

    def codes(self, copy, **kw):
        """The reasons that keep the copy, or [] when it is deletable."""
        r = self.report(**kw)
        if copy.name in {d["name"] for d in r["deletable"]}:
            return []
        return [x["code"] for k in r["kept"] if k["name"] == copy.name for x in k["reasons"]]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    config = tmp_path / "gitconfig"
    config.write_text(f'[user]\nname=t\nemail=t@example.com\n[url "{tmp_path}/server/"]\ninsteadOf=https://github.com/\n'
                      "[protocol \"file\"]\nallow=always\n[init]\ndefaultBranch=main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(cleanup.tempfile, "tempdir", str(tmp_path))
    return Hub(tmp_path)


# --- deletable ---

def test_a_clean_pushed_copy_is_deletable(hub):
    assert hub.codes(hub.clone()) == []


def test_rebuildable_ignored_folders_do_not_keep_it(hub):
    c = hub.clone()
    for f in (".venv/bin/python", "node_modules/a/i.js", "__pycache__/a.pyc", "build/app.js"):
        (c / f).parent.mkdir(parents=True)
        (c / f).write_text("x")
    assert hub.codes(c) == []


def test_a_path_with_spaces(hub):
    c = hub.clone("shop fix two")
    assert hub.codes(c) == []
    assert hub.codes(c, work_queue=lambda: ["look at ~/Projects/shop\\ fix\\ two first"]) == ["in use"]


def test_a_branch_behind_the_remote_is_contained(hub):
    c = hub.clone()
    commit(hub.seed, "later.txt")
    git(hub.seed, "push", "-q", "origin", "main")
    assert hub.codes(c) == []


# --- commits ---

def test_unpushed_commit(hub):
    c = hub.clone()
    commit(c)
    assert hub.codes(c) == ["commits not on GitHub"]


def test_unpushed_commit_on_another_branch(hub):
    c = hub.clone()
    git(c, "checkout", "-q", "-b", "side")
    commit(c)
    git(c, "checkout", "-q", "main")
    assert hub.codes(c) == ["commits not on GitHub"]


def test_detached_head(hub):
    c = hub.clone()
    git(c, "checkout", "-q", "--detach")
    assert hub.codes(c) == []
    commit(c)
    assert hub.codes(c) == ["commits not on GitHub"]


def pushed_then_deleted(hub):
    c = hub.clone()
    git(c, "checkout", "-q", "-b", "feat")
    sha = commit(c)
    git(c, "push", "-q", "-u", "origin", "feat")
    assert hub.codes(c) == []
    git(hub.server, "branch", "-D", "feat")  # the copy's origin/feat still says it is there
    assert git(c, "rev-parse", "origin/feat") == sha
    return c, sha


def test_pushed_branch_deleted_on_the_remote(hub):
    c, _ = pushed_then_deleted(hub)
    assert hub.codes(c) == ["commits not on GitHub"]


def test_squash_merge_counts_only_for_the_same_head(hub):
    c, sha = pushed_then_deleted(hub)
    hub.merged = {sha}
    assert hub.codes(c) == []
    commit(c, "after-merge.txt")
    assert hub.codes(c) == ["commits not on GitHub"]


def test_merged_pull_requests_unreadable(hub):
    c, _ = pushed_then_deleted(hub)
    hub.merged = None
    assert hub.codes(c) == ["unknown"]


def test_commit_known_only_to_a_stale_remote_branch(hub):
    c, _ = pushed_then_deleted(hub)
    git(c, "checkout", "-q", "main")
    git(c, "branch", "-D", "feat")
    assert hub.codes(c) == ["commits not on GitHub"]


@pytest.mark.parametrize("args", [["v1"], ["-a", "v1", "-m", "words"]])
def test_local_only_tag(hub, args):
    c = hub.clone()
    git(c, "tag", *args)
    assert hub.codes(c) == ["commits not on GitHub"]
    git(c, "push", "-q", "origin", "v1")
    assert hub.codes(c) == []


def test_tag_on_an_unpushed_commit(hub):
    c = hub.clone()
    git(c, "checkout", "-q", "--detach")
    commit(c)
    git(c, "tag", "v2")
    git(c, "push", "-q", "origin", "v2")  # on the remote, but in no branch
    git(c, "checkout", "-q", "main")
    assert hub.codes(c) == ["commits not on GitHub"]


def test_stash(hub):
    c = hub.clone()
    (c / "uv.lock").write_text("changed")
    git(c, "stash")
    assert hub.codes(c) == ["stash"]


def test_empty_clone(hub):
    c = hub.root / "shop-empty"
    subprocess.run(["git", "init", "-q", str(c)], check=True)
    git(c, "remote", "add", "origin", "https://github.com/acme/shop.git")
    assert hub.codes(c) == ["unknown"]


# --- files ---

def test_changed_and_untracked_files(hub):
    a, b = hub.clone("shop-a"), hub.clone("shop-b")
    (a / "uv.lock").write_text("changed")
    (b / "new.txt").write_text("x")
    git(b, "config", "status.showUntrackedFiles", "no")  # a setting must not hide it
    assert hub.codes(a) == hub.codes(b) == ["uncommitted"]


def test_change_that_git_was_told_to_ignore(hub):
    c = hub.clone()
    git(c, "update-index", "--assume-unchanged", "uv.lock")
    (c / "uv.lock").write_text("changed")
    assert hub.codes(c) == ["uncommitted"]


def test_unfinished_rebase(hub):
    c = hub.clone()
    (c / ".git" / "rebase-merge").mkdir()
    assert hub.codes(c) == ["uncommitted"]


@pytest.mark.parametrize("name", [".env", "data/rows.csv", "build/.env", "build/users.sqlite"])
def test_ignored_file_that_no_tool_makes_again(hub, name):
    c = hub.clone()
    (c / name).parent.mkdir(exist_ok=True)
    (c / name).write_text("SECRET=1")
    assert hub.codes(c) == ["ignored files"]


def test_ignored_file_named_like_a_build_folder(hub):
    c = hub.clone()
    (c / ".git" / "info" / "exclude").write_text("dist\n")
    (c / "dist").write_text("notes")
    assert hub.codes(c) == ["ignored files"]


def test_ignored_learner_state_is_protected(hub):
    c = hub.clone()
    (c / "data" / "learner").mkdir(parents=True)
    (c / ".git" / "info" / "exclude").write_text("learner-state/\n")
    (c / "learner-state").mkdir()
    (c / "learner-state" / "a.json").write_text("{}")
    assert hub.codes(c) == ["protected"]


def test_repository_inside_a_rebuildable_folder(hub):
    c = hub.clone()
    subprocess.run(["git", "init", "-q", str(c / "node_modules" / "mine")], check=True)
    assert hub.codes(c) == ["holds another repository"]


def test_changed_in_the_last_24_hours(hub):
    c = hub.clone()
    old = time.time() - 9 * DAY
    for p in [*c.rglob("*"), c]:
        os.utime(p, (old, old))  # as after `cp -p`: old times on a new copy
    assert hub.codes(c, now=time.time()) == ["changed in the last 24 hours"]


def test_only_the_modification_time_counts_in_a_dependency_folder(hub, monkeypatch):
    c = hub.clone()
    (c / ".venv").mkdir()
    lib = c / ".venv" / "lib.py"
    lib.write_text("x")
    old = time.time() - 9 * DAY
    os.utime(lib, (old, old))
    tree = cleanup.read_tree(c)
    monkeypatch.setattr(cleanup, "_changed", lambda st: 0.0)  # leave only what the dependency folder says
    assert cleanup.read_tree(c).newest == old < tree.newest
    os.utime(lib)
    assert cleanup.read_tree(c).newest > old + DAY


# --- other copies ---

def test_linked_worktree_is_judged_by_itself(hub):
    owner = hub.clone("shop-owner")
    tree = hub.root / "shop-tree"
    git(owner, "worktree", "add", "-q", "--detach", str(tree))
    (owner / "uv.lock").write_text("changed")
    git(owner, "stash")
    assert hub.codes(owner) == ["needed by another copy", "stash"]
    assert hub.codes(tree) == []
    commit(tree)
    assert hub.codes(tree) == ["commits not on GitHub"]


def test_locked_and_broken_worktrees(hub):
    owner = hub.clone("shop-owner")
    for name in ("shop-locked", "shop-broken"):
        git(owner, "worktree", "add", "-q", "--detach", str(hub.root / name))
    git(owner, "worktree", "lock", str(hub.root / "shop-locked"))
    (hub.root / "shop-broken" / ".git").write_text("gitdir: /nowhere")
    assert hub.codes(hub.root / "shop-locked") == ["in use"]
    assert "unknown" in hub.codes(hub.root / "shop-broken")


def test_source_of_alternates(hub):
    c = hub.clone()
    subprocess.run(["git", "clone", "-q", "--shared", str(c), str(hub.root / "shop-borrower")], check=True)
    assert hub.codes(c) == ["needed by another copy"]


def test_symbolic_link_from_another_copy(hub):
    c, other = hub.clone(), hub.clone("shop-other")
    (c / "node_modules").mkdir()
    (other / "node_modules").symlink_to(c / "node_modules")
    assert hub.codes(c) == ["needed by another copy"]


# --- running work ---

def test_open_file_or_working_directory(hub):
    c, near = hub.clone(), hub.clone("shop-fix-2")
    used = {"open_files": lambda: [c / "src"]}
    assert hub.codes(c, **used) == ["in use"]
    assert hub.codes(near, **used) == []


def test_real_process_in_the_copy(hub):
    c = hub.clone()
    with subprocess.Popen(["sleep", "60"], cwd=c) as p:
        try:
            assert any(x == c for x in cleanup.open_paths())
        finally:
            p.kill()


def test_named_by_a_command_a_queue_item_a_job_or_a_service(hub):
    c, near = hub.clone(), hub.clone("shop-fix-2")
    for source, text in (("command_lines", f"python {c}/run.py"), ("work_queue", "finish shop-fix."),
                         ("running_jobs", "cd ~/Projects/shop-fix && ls"), ("background_services", f"{c}/bot.sh")):
        assert hub.codes(c, **{source: lambda: [text]}) == ["in use"], source
        assert hub.codes(near, **{source: lambda: [text]}) == [], source


def test_queue_items_that_are_not_done_count(monkeypatch, tmp_path):
    from cimcime.workqueue import WorkQueue

    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    with pytest.raises(Unknown):
        cleanup.queue_texts()
    q = WorkQueue()
    items = [{"id": i, "task": f"copy-{s}", "status": s} for i, s in enumerate(["pending", "active", "awaiting_owner", "done"])]
    q.path.write_text(json.dumps({"items": items}))
    found = " ".join(cleanup.queue_texts())
    assert all(f"copy-{s}" in found for s in ("pending", "active", "awaiting_owner")) and "copy-done" not in found
    q.path.write_text("{broken")
    with pytest.raises(Unknown):
        cleanup.queue_texts()


def test_running_jobs_give_what_they_were_told_and_did(tmp_path):
    d = tmp_path / "project" / "session" / "subagents"
    d.mkdir(parents=True)
    told = {"type": "user", "message": {"content": "work in copy-a"}}
    did = {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"command": "cd copy-b"}}]}}
    saw = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "copy-c"}]}}
    end = {"type": "assistant", "message": {"stop_reason": "end_turn", "content": []}}
    now = time.time()
    for name, records, age in (("run", [told, did, saw], 5 * 3600), ("ended", [told, end], 5 * 3600), ("old", [told], 2 * DAY)):
        f = d / f"agent-{name}.jsonl"
        f.write_text("\n".join(map(json.dumps, records)))
        os.utime(f, (now - age, now - age))
    [text] = cleanup.job_texts(now, tmp_path)
    assert "copy-a" in text and "copy-b" in text and "copy-c" not in text
    with pytest.raises(Unknown):
        cleanup.job_texts(now, tmp_path / "none")


def test_services_name_their_paths_even_in_a_damaged_file(tmp_path):
    head = '<?xml version="1.0"?><plist version="1.0"><dict><key>Program</key>'
    (tmp_path / "a.plist").write_text(head + "<string>/p/copy-a/bot.sh</string></dict></plist>")
    (tmp_path / "b.plist").write_text(head + "<string>/p/copy-b && x</string></dict>")
    assert all(any(n in t for t in cleanup.service_texts(tmp_path)) for n in ("copy-a", "copy-b"))


@pytest.mark.parametrize("error", [Unknown("no answer"), RuntimeError("bug")])
@pytest.mark.parametrize("source", sorted(cleanup.SOURCES))
def test_an_unreadable_source_keeps_every_copy(hub, source, error):
    def fail():
        raise error

    assert hub.codes(hub.clone(), **{source.replace(" ", "_"): fail}) == ["unknown"]


# --- failures ---

def test_git_failing(hub, monkeypatch):
    c = hub.clone()
    (c / ".git" / "HEAD").write_text("garbage")
    assert "unknown" in hub.codes(c)
    monkeypatch.setenv("PATH", "/nowhere")
    assert hub.codes(c) == ["unknown"]


def test_a_broken_copy_does_not_answer_for_a_repository_above_it(hub):
    subprocess.run(["git", "init", "-q", str(hub.root)], check=True)
    (hub.root / "shop-hollow" / ".git").mkdir(parents=True)
    assert "unknown" in hub.codes(hub.root / "shop-hollow")


def test_no_network(hub):
    c = hub.clone()
    hub.server.rename(hub.server.with_name("gone.git"))
    assert hub.codes(c) == ["unknown"]


def test_no_github_remote(hub):
    c = hub.clone()
    git(c, "remote", "set-url", "origin", str(hub.server))
    assert hub.codes(c) == ["no GitHub remote"]
    git(c, "remote", "remove", "origin")
    assert hub.codes(c) == ["no GitHub remote"]
    (c / ".venv").mkdir()  # protected: its dependency folder is not proposed either
    r = hub.report(now=time.time() + 8 * DAY)
    assert r["dependency_folders"] == [] and r["totals"]["protected_dependency_folders"] == 1


def test_unreadable_folder(hub):
    c = hub.clone()
    (c / "node_modules").mkdir()
    (c / "node_modules").chmod(0)
    try:
        assert "unknown" in hub.codes(c)
    finally:
        (c / "node_modules").chmod(0o755)


# --- the protect list and the output ---

@pytest.mark.parametrize("name", ["shop", "shop-exam", "shop-studies-1223", "shop-pilot-state", "shop-gate-evidence"])
def test_protected_names(hub, name):
    assert hub.codes(hub.clone(name)) == ["protected"]


def test_the_only_copies_of_a_project_are_protected_under_any_name(hub):
    c = hub.clone("assistant")
    assert hub.codes(c) == []
    (hub.root / "shop").rename(hub.root.parent / "moved")
    assert hub.codes(c) == ["protected"]


def test_a_token_in_the_address_is_not_reported(hub):
    c = hub.clone()
    git(c, "remote", "set-url", "origin", "https://me:hunter2@github.com/acme/shop.git")
    r = hub.report()
    assert "hunter2" not in json.dumps(r) and r["deletable"][0]["repo"] == "acme/shop"


def test_dependency_folders_of_idle_kept_copies(hub):
    a, b, main = hub.clone("shop-a"), hub.clone("shop-b"), hub.clone("shop")
    for c in (a, b, main):
        (c / ".venv").mkdir()
        (c / ".venv" / "lib.py").write_text("x" * 9000)
        (c / "node_modules").mkdir()  # no lock file for it
        (c / "note.txt").write_text("x")  # keeps the copy
    git(b, "rm", "-q", "--cached", "uv.lock")
    git(b, "commit", "-q", "-m", "no lock")
    assert hub.report()["dependency_folders"] == []  # not idle for 7 days
    r = hub.report(now=time.time() + 8 * DAY)
    assert [f["path"] for f in r["dependency_folders"]] == [str(a / ".venv")]
    assert r["totals"]["dependency_bytes"] >= 9000 and r["totals"]["protected_dependency_folders"] == 2
    assert hub.report(now=time.time() + 8 * DAY, open_files=lambda: [a / "x"])["dependency_folders"] == []


def test_hard_links_count_once(hub):
    c = hub.clone()
    (c / "build").mkdir()
    (c / "build" / "a").write_bytes(os.urandom(500_000))
    before = hub.report()["totals"]["deletable_bytes"]
    os.link(c / "build" / "a", c / "build" / "b")
    r = hub.report()
    assert abs(r["totals"]["deletable_bytes"] - before) < 20_000
    os.link(c / "build" / "a", hub.root.parent / "outside")  # deleting the copy would not free it
    r = hub.report()
    assert r["totals"]["deletable_bytes"] < before - 400_000 < r["deletable"][0]["size_bytes"]


def test_folders_without_git_are_only_counted(hub):
    (hub.root / "notes").mkdir()
    r = hub.report()
    assert r["totals"]["not_git_folders"] == 1 and not r["deletable"] and [k["name"] for k in r["kept"]] == ["shop"]


def test_the_report_changes_nothing_in_a_copy(hub):
    c = hub.clone()
    git(c, "checkout", "-q", "-b", "feat")
    os.utime(c / "uv.lock")  # `git status` would like to refresh the index
    state = lambda: {str(p): (p.lstat().st_mtime_ns, p.lstat().st_ctime_ns) for p in [c, *c.rglob("*")]}  # noqa: E731
    before = state()
    hub.report()
    assert state() == before


def test_command_output(hub, monkeypatch, capsys):
    hub.clone("shop-a"), hub.clone("shop-b")
    r = hub.report()
    monkeypatch.setattr(cleanup, "report", lambda root: r)
    assert cleanup.run(["--path", str(hub.root), "--limit", "1"]) == 0
    text = capsys.readouterr().out
    assert "Nothing was deleted" in text and "APFS" in text and "... and 1 more" in text
    assert cleanup.run(["--path", str(hub.root), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["deletable"]) == 2
    assert cleanup.run(["--path", str(hub.root / "none")]) == 2


def test_there_is_no_way_to_delete():
    source = Path(cleanup.__file__).read_text()
    assert not re.search(r"rmtree|unlink|\.remove\(|rmdir|os\.replace|\.rename\(|\"rm\"|TemporaryDirectory", source)
    with pytest.raises(SystemExit):
        cleanup.run(["--delete"])
