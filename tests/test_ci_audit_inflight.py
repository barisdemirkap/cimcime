"""ci-audit (self-hosted only) and the in-flight work scan (postmortem 2026-12-08)."""
import json
import subprocess

from cimcime import ci_audit, handoff, inflight

OK = "jobs:\n  t:\n    runs-on: self-hosted\n"
BAD = "jobs:\n  t:\n    runs-on: ubuntu-latest\n"
MATRIX = "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n    runs-on: ${{ matrix.os }}\n"
BLOCK = "jobs:\n  t:\n    runs-on:\n      - self-hosted\n      - macOS\n"
LIST = "jobs:\n  t:\n    runs-on: [self-hosted, macOS]  # mac mini\n  u:\n    uses: o/r/.github/workflows/x.yml@v1\n"


def test_runs_on_parsing():
    assert [ci_audit.is_self_hosted(v) for _, v in ci_audit.runs_on_values(OK + BAD)] == [True, False]
    assert not ci_audit.audit_workflow("o/r", "a.yml", OK)
    assert not ci_audit.audit_workflow("o/r", "a.yml", BLOCK)
    assert not ci_audit.audit_workflow("o/r", "a.yml", LIST)
    assert ci_audit.audit_workflow("o/r", "a.yml", MATRIX)[0]["runs_on"] == "${{ matrix.os }}"
    assert ci_audit.audit_workflow("o/r", "a.yml", BAD)[0]["line"] == 3


def fake_gh(files, states=None):
    """files: {repo: {path: text}}; a repo with {} answers 404 for the workflows dir."""
    def runner(argv, cwd=None, timeout=60):
        a = argv[2:]
        if a[0] == "--paginate" and "/actions/workflows" in a[1]:
            repo = "/".join(a[1].split("/")[1:3])
            return 0, "".join(f"{p} {st}\n" for p, st in (states or {}).get(repo, {}).items()), ""
        if a[0] == "--paginate":
            return 0, "\n".join(["me/a", "me/b", "other/c"] + []) + "\n", ""
        ep = a[0]
        repo = "/".join(ep.split("/")[1:3])
        if ep.endswith("/contents/.github/workflows"):
            if not files.get(repo):
                return 1, "", "gh: Not Found (HTTP 404)"
            return 0, "\n".join(files[repo]) + "\n", ""
        return 0, files[repo][ep.split("/contents/")[1]], ""
    return runner


def test_audit_flags_hosted_jobs_and_skips_repos_without_workflows(capsys):
    files = {"me/a": {".github/workflows/t.yml": BAD, ".github/workflows/d.yml": OK}, "me/b": {}}
    run = fake_gh(files)
    assert ci_audit.list_repos("me", run) == ["me/a", "me/b"]
    assert ci_audit.run(["--owner", "me"], run) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["workflows_checked"] == 2 and out["violations"] == [
        {"repo": "me/a", "file": ".github/workflows/t.yml", "line": 3, "runs_on": "ubuntu-latest"}]
    files["me/a"] = {".github/workflows/d.yml": OK}
    assert ci_audit.run(["--owner", "me"], fake_gh(files)) == 0


def test_disabled_workflows_are_skipped_and_listed(capsys):
    files = {"me/a": {".github/workflows/t.yml": BAD, ".github/workflows/d.yml": OK}, "me/b": {}}
    states = {"me/a": {".github/workflows/t.yml": "disabled_manually", ".github/workflows/d.yml": "active"}}
    assert ci_audit.run(["--owner", "me"], fake_gh(files, states)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["violations"] == [] and out["workflows_checked"] == 1
    assert out["skipped_disabled"] == [
        {"repo": "me/a", "file": ".github/workflows/t.yml", "state": "disabled_manually"}]


def test_gh_failure_is_exit_3(capsys):
    assert ci_audit.run(["--repo", "me/a"], lambda *a, **k: (1, "", "boom")) == 3
    assert json.loads(capsys.readouterr().out)["ok"] is False


# --- in-flight scan -----------------------------------------------------------------------------

def git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                   capture_output=True)


def make_repo(path, remote=None):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "f").write_text("1")
    git(path, "add", "f")
    git(path, "commit", "-qm", "c1")
    return path


def test_scan_finds_dirty_and_unpushed_but_not_clean_pushed(tmp_path):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    clean = make_repo(tmp_path / "proj" / "clean")
    git(clean, "remote", "add", "origin", str(bare))
    git(clean, "push", "-q", "origin", "main")
    dirty = tmp_path / "proj" / "nested" / "dirty"
    dirty.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(dirty)], check=True, capture_output=True)
    (dirty / "f").write_text("2")  # uncommitted; its HEAD is already on the remote
    local = make_repo(tmp_path / "proj" / "local-only")  # commits on no remote
    lines = inflight.scan(tmp_path / "proj")
    assert len(lines) == 2
    assert any(str(dirty) in ln and "1 uncommitted" in ln and "0 commit" in ln for ln in lines)
    assert any(str(local) in ln and "no remote" in ln for ln in lines)
    assert not any(str(clean) in ln for ln in lines)


def test_scan_missing_root_is_empty_and_brief_section(tmp_path):
    assert inflight.scan(tmp_path / "nope") == []
    repo = make_repo(tmp_path / "p" / "wt")
    (repo / "g").write_text("x")
    st = handoff.HandoffState(now=0, local_work=inflight.scan(tmp_path / "p"))
    text, _ = handoff.render(st, 3_000)
    assert "Uncommitted or unpushed work" in text and str(repo) in text and "uncommitted file(s)" in text
    assert "Uncommitted or unpushed work" not in handoff.render(handoff.HandoffState(now=0), 3_000)[0]
