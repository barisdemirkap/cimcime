import subprocess

from cimcime.doctor import runner_checkout_check


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(home, rel):
    repo = home / rel
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
    return repo


def test_no_runner(tmp_path):
    c = runner_checkout_check(tmp_path)
    assert c.ok and not c.required


def test_clean(tmp_path):
    _repo(tmp_path, "actions-runner/actions-runner/_work/p/p")
    assert runner_checkout_check(tmp_path).ok


def test_untracked_warns(tmp_path):
    repo = _repo(tmp_path, "actions-runner/actions-runner/_work/p/p")
    (repo / "designs").mkdir()
    (repo / "designs" / "a.txt").write_text("x")
    c = runner_checkout_check(tmp_path)
    assert not c.ok and not c.required and "untracked" in c.detail


def test_worktree_warns(tmp_path):
    repo = _repo(tmp_path, "actions-runner/r2/_work/p/p")
    _git(repo, "worktree", "add", "-q", str(tmp_path / "wt"))
    c = runner_checkout_check(tmp_path)
    assert not c.ok and not c.required and "worktree" in c.detail


def test_env_root(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_RUNNER_HOME", str(tmp_path))
    assert "no runner checkout" in runner_checkout_check().detail
