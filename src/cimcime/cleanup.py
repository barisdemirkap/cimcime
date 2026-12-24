"""Which project copies are finished and could be deleted without losing anything (`cimcime cleanup`)?

A report only: this module has no delete option and no code that removes a file. A copy is a direct child folder of
the projects root (default ~/Projects) that is a git clone or a linked worktree. It is `deletable` only when every
check below passes, each made live; an error or an answer nobody could give keeps the copy, with the reason. A
wrong "deletable" is far worse than a missed one.

The copies are only read: `GIT_OPTIONAL_LOCKS=0`, no fetch inside them. The branches and tags that exist on GitHub
now are fetched (commits only) into a new directory under the system's temporary directory. That directory is not
removed either; the report names it and the system clears it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from cimcime import background, inflight
from cimcime.job_log import RUNNING_S

HOUR = 3600
QUIET_S = 24 * HOUR           # a copy with a younger change is still in use
IDLE_S = 7 * 24 * HOUR        # dependency folders of a kept copy are listed after this
WORKERS = 4
MERGED_LIMIT = 1000           # merged pull requests read per repository; an older one is not found = keep

# --- the protect list: matched before everything else -------------------------------------------------------
# Also protected, by `protected()`: a copy without a GitHub remote (Medici: it may be the only one) and the main copy
# of each project (folder named as its repository; without such a folder every copy, since any may be the main one).
PROTECTED_WORDS = frozenset(
    "state learner learners learning study studies lesson lessons log logs exam exams practice evidence backup "
    "backups preserved quarantine".split())

# --- ignored content that a tool makes again -----------------------------------------------------------------
# Dependency folder -> lock files that rebuild it.
DEPENDENCY_DIRS = {
    ".venv": ("uv.lock", "poetry.lock", "pdm.lock", "Pipfile.lock"),
    "node_modules": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb"),
}
CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".nox", ".turbo",
                        ".parcel-cache", ".vite", ".dart_tool", ".gradle", ".pio"})
BUILD_DIRS = frozenset({"build", "dist", "target", "htmlcov", ".next", ".nuxt", ".svelte-kit", ".astro"})
# In build output these are not output: somebody may have put them there by hand.
_NOT_OUTPUT = re.compile(r"(^\.env)|\.(db|sqlite3?|key|pem|p12|jks|keystore|mobileprovision|dump|bak|log)$", re.I)

_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply")
_GITHUB = re.compile(r"^(?:https?://(?:[^/@]*@)?github\.com/|(?:ssh://)?git@github\.com[:/])"
                     r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.I)

NOTES = (
    "Nothing was deleted: this command only reports.",
    "Sizes are allocated blocks with hard links counted once. APFS clones share blocks that no tool shows per file "
    "(uv and cp -c make them), so the space really freed can be much smaller.",
    "Commits that only the reflog knows (amended or abandoned ones) are not looked at.",
)

Reason = tuple[str, str]  # (code, detail)
NO_REMOTE = "no GitHub remote"
PROTECT_CODES = {"protected", NO_REMOTE}


class Unknown(Exception):
    """A question that got no answer: the copy is kept."""


def is_protected_name(name: str) -> bool:
    return any(w in PROTECTED_WORDS for w in re.split(r"[^a-z]+", name.lower()))


def protected(name: str, repos: list[str], names: set[str]) -> Reason | None:
    """Why the protect list keeps a folder of this name, or None. `repos`: owner/name of its GitHub remotes;
    `names`: the folder names of all copies, in lower case."""
    projects = {r.split("/")[1].lower() for r in repos}
    if name.lower() in projects:
        return "protected", "main copy of the project"
    if projects - names:
        return "protected", "no folder is named as its repository, so this may be the main copy"
    if is_protected_name(name):
        return "protected", "the name marks study, log, exam, evidence or backup data"
    return None if repos else (NO_REMOTE, "it may be the only copy")


# --- git ----------------------------------------------------------------------------------------------------

def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
                        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")}
    return env | {"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
                  "LC_ALL": "en_US.UTF-8"}


def command(argv: list[str], timeout: float = 300, ok: tuple[int, ...] = (0,), **env: str) -> str:
    """Its output; Unknown when it fails, does not end or is not there."""
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           env=_env() | env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unknown(f"{argv[0]}: {type(exc).__name__}") from exc
    if p.returncode not in ok:
        raise Unknown(f"{argv[0]}: " + (os.fsdecode(p.stderr).strip().splitlines() or [f"exit {p.returncode}"])[-1][:160])
    return os.fsdecode(p.stdout)


def git(where: Path, *args: str, ok: tuple[int, ...] = (0,)) -> str:
    # No fsmonitor (it would start a daemon) and no untracked cache (it could be out of date).
    # The ceiling: a copy with a broken .git must fail, not answer for a repository above it.
    return command(["git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-C", str(where), *args],
                   ok=ok, GIT_CEILING_DIRECTORIES=str(where.parent))


def github_repos(copy: Path) -> list[str]:
    """owner/name of every GitHub remote. The configured address, which may hold a token, is never reported."""
    git(copy, "rev-parse", "--git-dir")  # `git config` also answers, without remotes, where the repository is broken
    out = git(copy, "config", "--null", "--get-regexp", r"^remote\..*\.url$", ok=(0, 1))
    urls = [entry.partition("\n")[2] for entry in out.split("\0") if entry]
    return sorted({f"{m[1]}/{m[2]}" for m in map(_GITHUB.match, urls) if m})


def git_dirs(copy: Path) -> tuple[Path, Path]:
    """(its own git directory, the one shared with its main clone); the same for a clone."""
    dot = copy / ".git"
    if dot.is_dir():
        return dot, dot
    try:
        text = dot.read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir:"):
            raise Unknown(".git is not readable as a worktree")
        own = (copy / text.removeprefix("gitdir:").strip()).resolve(strict=True)
        common = own / "commondir"
        return own, (own / common.read_text(encoding="utf-8").strip()).resolve(strict=True) if common.exists() else own
    except (OSError, ValueError) as exc:
        raise Unknown(f"worktree link: {type(exc).__name__}") from exc


class Remotes:
    """What exists on GitHub now, read once per repository."""

    def __init__(self, url: Callable[[str], str] = "https://github.com/{}.git".format):
        self.url = url
        self.directory: Path | None = None
        self._lock = threading.Lock()
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._seen: dict[tuple[str, str], object] = {}

    def _once(self, kind: str, repo: str, read: Callable[[str], object]):
        key = (kind, repo.lower())
        with self._lock:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self._seen:
                try:
                    self._seen[key] = read(repo)
                except Unknown as exc:
                    self._seen[key] = exc
        found = self._seen[key]
        if isinstance(found, Unknown):
            raise Unknown(str(found))
        return found

    def _fetch(self, repo: str) -> tuple[set[str], set[tuple[str, str]]]:
        with self._lock:
            if self.directory is None:
                self.directory = Path(tempfile.mkdtemp(prefix="cimcime-cleanup-"))
        bare = self.directory / (repo.lower().replace("/", "__") + ".git")
        command(["git", "init", "-q", "--bare", str(bare)])
        git(bare, "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "-q", "--no-tags",
            "--no-write-fetch-head", "--filter=tree:0", self.url(repo), "+refs/heads/*:refs/heads/*",
            "+refs/tags/*:refs/tags/*")
        commits = set(git(bare, "rev-list", "--branches").split())
        tags = git(bare, "for-each-ref", "--format=%(refname) %(objectname)", "refs/tags").splitlines()
        return commits, {tuple(t.rsplit(" ", 1)) for t in tags}  # type: ignore[misc]

    def _merged(self, repo: str) -> set[str]:
        out = command(["gh", "pr", "list", "-R", repo, "--state", "merged", "--limit", str(MERGED_LIMIT),
                       "--json", "headRefOid"])
        try:
            return {str(p["headRefOid"]) for p in json.loads(out)}
        except (ValueError, TypeError, KeyError) as exc:
            raise Unknown("gh: unexpected answer") from exc

    def commits(self, repo: str) -> set[str]:
        """Every commit contained in a branch that exists on GitHub now."""
        return self._once("refs", repo, self._fetch)[0]

    def tags(self, repo: str) -> set[tuple[str, str]]:
        return self._once("refs", repo, self._fetch)[1]

    def merged_heads(self, repo: str) -> set[str]:
        """The head commit of every merged pull request: the only proof of a squash merge that counts."""
        return self._once("merged", repo, self._merged)


# --- the files of a copy ------------------------------------------------------------------------------------

@dataclass
class Size:
    """Allocated bytes. A file with hard links counts once, and in a sum only when all its links are in it."""
    single: int = 0
    linked: dict[tuple[int, int], tuple[int, int, int]] = field(default_factory=dict)  # (bytes, links, seen)

    def add(self, st: os.stat_result, is_dir: bool) -> None:
        if is_dir or st.st_nlink < 2:
            self.single += _blocks(st)
        else:
            seen = self.linked.get((st.st_dev, st.st_ino), (0, 0, 0))[2]
            self.linked[st.st_dev, st.st_ino] = (_blocks(st), st.st_nlink, seen + 1)

    @property
    def once(self) -> int:
        return self.single + sum(b for b, _, _ in self.linked.values())


def _blocks(st: os.stat_result) -> int:
    return getattr(st, "st_blocks", (st.st_size + 511) // 512) * 512


def freed(sizes: Iterable[Size]) -> int:
    total, links = 0, {}
    for s in sizes:
        total += s.single
        for key, (size, nlink, seen) in s.linked.items():
            links[key] = (size, nlink, seen + links.get(key, (0, 0, 0))[2])
    return total + sum(b for b, nlink, seen in links.values() if seen >= nlink)


@dataclass
class Tree:
    size: Size = field(default_factory=Size)
    newest: float = 0.0
    dependencies: dict[Path, Size] = field(default_factory=dict)
    nested_git: list[Path] = field(default_factory=list)
    links: list[Path] = field(default_factory=list)      # where its symbolic links lead, outside the copy
    odd_output: list[Path] = field(default_factory=list)  # things in build output that do not look like output
    error: str | None = None


def read_tree(copy: Path) -> Tree:
    """Everything one walk can tell. Symbolic links are not followed."""
    tree = Tree()
    stack: list[tuple[Path, Path | None, bool]] = [(copy, None, False)]  # directory, its dependency folder, in output
    try:
        tree.newest = _changed(copy.lstat())
        while stack:
            directory, dependency, output = stack.pop()
            with os.scandir(directory) as entries:
                for e in entries:
                    st = e.stat(follow_symlinks=False)
                    is_dir, path = e.is_dir(follow_symlinks=False), Path(e.path)
                    # Inside a dependency folder only the modification time counts: the other time also moves without
                    # any work in the copy (seen on 2026-12-25 for the RECORD files of 100 idle copies at once).
                    tree.newest = max(tree.newest, st.st_mtime if dependency else _changed(st))
                    tree.size.add(st, is_dir)
                    if dependency:
                        tree.dependencies[dependency].add(st, is_dir)
                    if e.name == ".git" and directory != copy:
                        tree.nested_git.append(path)
                    if e.is_symlink():
                        target = Path(os.path.realpath(path))
                        if not target.is_relative_to(copy):
                            tree.links.append(target)
                    if output and (_NOT_OUTPUT.search(e.name) or is_protected_name(e.name)):
                        tree.odd_output.append(path)
                    if is_dir:
                        in_git = directory == copy and e.name == ".git"
                        found = path if e.name in DEPENDENCY_DIRS and dependency is None and not in_git else None
                        if found:
                            tree.dependencies[found] = Size()
                        inside = dependency or found
                        stack.append((path, inside, not inside and (output or e.name in BUILD_DIRS)))
    except OSError as exc:
        tree.error = f"files not readable: {type(exc).__name__} {exc.filename or ''}".strip()
    # A folder named node_modules inside .git (a branch of that name) is no dependency folder.
    tree.dependencies = {p: s for p, s in tree.dependencies.items() if ".git" not in p.relative_to(copy).parts}
    return tree


def _changed(st: os.stat_result) -> float:
    """The later of the two times: a copy made with `cp -p` keeps old modification times."""
    return max(st.st_mtime, st.st_ctime)


# --- work that may still need a copy ------------------------------------------------------------------------

def open_paths() -> list[Path]:
    """Working directory and open files of every process this user can see, and the code running now."""
    out = command(["lsof", "-nP", "-w", "-F", "pn"], timeout=120, ok=(0, 1))
    if f"p{os.getpid()}" not in out.splitlines():
        raise Unknown("lsof does not show this process")
    return [Path(ln[1:]) for ln in out.splitlines() if ln.startswith("n/")] + [Path(__file__).resolve()]


def command_lines() -> list[str]:
    out = command(["ps", "-axww", "-o", "args="])
    if not out.strip():
        raise Unknown("ps shows nothing")
    return out.splitlines()


def queue_texts() -> list[str]:
    """Every queue item that is not done (pending, active, awaiting the owner)."""
    from cimcime.workqueue import QueueCorrupt, WorkQueue

    queue = WorkQueue()
    if not queue.path.exists():
        raise Unknown(f"no work queue at {queue.path}")
    try:
        return [json.dumps(i, ensure_ascii=False) for i in queue.list()]
    except (QueueCorrupt, KeyError, TypeError, AttributeError) as exc:
        raise Unknown(f"work queue: {type(exc).__name__}") from exc


def _strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for v in value.values() if isinstance(value, dict) else value:
            yield from _strings(v)


def _told_and_done(transcript: Path) -> str:
    """What a job was told and the tool calls it made. Results of its calls are left out: one `ls` names every copy."""
    parts: list[str] = []
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
                if rec.get("type") not in ("user", "assistant"):
                    continue
                parts += _strings(rec.get("cwd"))
                content = rec["message"]["content"]
                if isinstance(content, str):
                    parts.append(content)
                else:
                    parts += _strings([b for b in content if b.get("type") != "tool_result"])
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                parts.append(line)
    return "\n".join(parts)


def job_texts(now: float | None = None, projects: Path | None = None) -> list[str]:
    """What the running jobs of every Claude Code session were told and did. A job is running when it wrote in the
    last 30 minutes, or in the last 24 hours without having ended its turn (a long silent command)."""
    from cimcime import worker_meter

    now = time.time() if now is None else now
    projects = projects or worker_meter.transcript_root().parent
    if not projects.is_dir():
        raise Unknown(f"no transcripts at {projects}")
    texts = []
    try:
        for path in projects.glob("*/*/subagents/**/*.jsonl"):
            age = now - path.stat().st_mtime
            if age < RUNNING_S or (age < QUIET_S and not background._finished(path)):
                texts.append(_told_and_done(path))
    except OSError as exc:
        raise Unknown(f"transcripts: {type(exc).__name__}") from exc
    return texts


def service_texts(directory: Path | None = None) -> list[str]:
    """The background services of this user (macOS): one may start a program from a copy."""
    import html
    import plistlib

    directory = directory or Path.home() / "Library" / "LaunchAgents"
    texts = []
    for path in directory.glob("*.plist"):
        raw = path.read_bytes()
        try:
            texts.append("\n".join(_strings(plistlib.loads(raw))))
        except Exception:  # noqa: BLE001 - a damaged file still names its paths
            texts.append(html.unescape(raw.decode("utf-8", "replace")))
    return texts


def borrowed_paths(root: Path) -> list[Path]:
    """Object stores that a clone under `root` borrows from (`alternates`)."""
    found = []
    for repo in inflight.find_repos(root):
        try:
            objects = git_dirs(repo)[1] / "objects"
            lines = (objects / "info" / "alternates").read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            raise Unknown(f"alternates of {repo.name}: {type(exc).__name__}") from exc
        except Unknown:
            continue  # a worktree whose clone is gone borrows nothing; it is kept for that reason
        found += [Path(os.path.realpath(objects / ln.strip().strip('"'))) for ln in lines if ln.strip() and ln[0] != "#"]
    return found


SOURCES: dict[str, Callable[[], list]] = {
    "open files": open_paths, "command lines": command_lines, "work queue": queue_texts, "running jobs": job_texts,
    "background services": service_texts,
}


def _plain(text: str) -> str:
    return unicodedata.normalize("NFC", text.replace("\\ ", " "))


def mentions(text: str, name: str) -> bool:
    """Does `text` hold `name` as a whole folder name? `ritz` is not in `ritz-wp4`."""
    name = _plain(name)
    return name in text and re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


@dataclass
class Work:
    """Everything outside a copy that can hold it. A source that could not be read is in `unknown`."""
    paths: list[Path] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    texts: list[tuple[str, str]] = field(default_factory=list)  # (source, text)
    borrowed: list[Path] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, root: Path, sources: dict[str, Callable[[], list]] | None = None) -> Work:
        work = cls()
        for name, source in {**(sources or SOURCES), "alternates": lambda: borrowed_paths(root)}.items():
            try:
                found = source()
            except Exception as exc:  # noqa: BLE001 - no answer, whatever the cause, keeps every copy
                work.unknown.append(f"{name}: {exc if isinstance(exc, Unknown) else type(exc).__name__}")
                continue
            if name == "open files":
                work.paths = found
            elif name == "command lines":
                work.commands = [_plain(c) for c in found]
            elif name == "alternates":
                work.borrowed = found
            else:
                work.texts += [(name, _plain(t)) for t in found]
        return work

    def reasons(self, copy: Path) -> list[Reason]:
        found: list[Reason] = [("unknown", u) for u in self.unknown]
        used = next((p for p in self.paths if p.is_relative_to(copy)), None)
        if used or any(mentions(c, str(copy)) for c in self.commands):
            found.append(("in use", "a running process has it open" if used else "a running command names it"))
        named = sorted({source for source, text in self.texts if mentions(text, copy.name)})
        if named:
            found.append(("in use", "named by: " + ", ".join(named)))
        if any(p.is_relative_to(copy) for p in self.borrowed):
            found.append(("needed by another copy", "another clone borrows its objects (alternates)"))
        return found


# --- one copy -----------------------------------------------------------------------------------------------

def _status(copy: Path) -> tuple[int, list[str]]:
    """(changed and untracked files, ignored entries; a folder ends with a slash)."""
    out = git(copy, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching",
              "--ignore-submodules=none")
    changed, ignored, entries = 0, [], iter(out.split("\0"))
    for e in entries:
        if e.startswith("!! "):
            ignored.append(e[3:])
        elif e:
            changed += 1
            if "R" in e[:2] or "C" in e[:2]:
                next(entries, None)  # the old name
    return changed, ignored


def _rebuildable(copy: Path, entry: str) -> bool:
    parts = entry.rstrip("/").split("/")
    folders = parts if entry.endswith("/") or (copy / entry).is_symlink() else parts[:-1]
    return any(p in DEPENDENCY_DIRS or p in CACHE_DIRS or p in BUILD_DIRS or p.endswith(".egg-info") for p in folders)


def file_reasons(copy: Path, tree: Tree) -> list[Reason]:
    found: list[Reason] = []
    changed, ignored = _status(copy)
    if changed:
        found.append(("uncommitted", f"{changed} changed or untracked file(s)"))
    hidden = [ln for ln in git(copy, "ls-files", "-v", "-z").split("\0") if ln and (ln[0].islower() or ln[0] == "S")]
    if hidden:
        found.append(("uncommitted", f"git is told to ignore changes in {len(hidden)} file(s)"))
    other = [e for e in ignored if not _rebuildable(copy, e)]
    if other:
        marked = any(is_protected_name(part) for e in other for part in e.split("/"))
        found.append(("protected" if marked else "ignored files", ", ".join(other[:3])
                      + (f" and {len(other) - 3} more" if len(other) > 3 else "")))
    if ignored and tree.odd_output:
        odd = {str(p.relative_to(copy)) for p in tree.odd_output}
        tracked = set(git(copy, "ls-files", "-z").split("\0"))
        inside = sorted(o for o in odd if o not in tracked and not any(t.startswith(o + "/") for t in tracked))
        if inside:
            found.append(("ignored files", f"in build output: {inside[0]}" + (f" and {len(inside) - 1} more"
                                                                             if len(inside) > 1 else "")))
    if tree.nested_git:
        found.append(("holds another repository", str(tree.nested_git[0].parent.relative_to(copy))))
    return found


def ref_reasons(copy: Path, repos: list[str], remotes: Remotes) -> list[Reason]:
    """Is every commit of its refs on GitHub now? A linked worktree has only its HEAD: branches, tags and stashes
    live in its clone and stay when the worktree goes."""
    own, common = git_dirs(copy)
    found: list[Reason] = []
    doing = [n for n in _IN_PROGRESS if (own / n).exists()]
    if doing:
        found.append(("uncommitted", f"unfinished git operation ({doing[0]})"))
    tips = {"HEAD": git(copy, "rev-parse", "--verify", "HEAD^{commit}").strip()}
    tags: list[tuple[str, str]] = []
    if own != common:
        if (own / "locked").exists():
            found.append(("in use", "worktree is locked"))
    else:
        if (common / "worktrees").is_dir() and any((common / "worktrees").iterdir()):
            found.append(("needed by another copy", "it owns linked worktrees"))
        if (common / "modules").is_dir() and any((common / "modules").iterdir()):
            found.append(("holds another repository", "submodule data"))
        for line in git(copy, "for-each-ref", "--format=%(objectname) %(objecttype) %(*objecttype) %(*objectname) "
                                              "%(refname)").splitlines():
            sha, kind, *peeled, ref = line.split()
            if ref == "refs/stash":
                found.append(("stash", "it has a stash"))
                continue
            if ref.startswith("refs/tags/"):
                tags.append((ref, sha))
            if kind != "commit" and peeled[:1] != ["commit"]:
                raise Unknown(f"{ref} is no commit")
            tips[ref] = sha if kind == "commit" else peeled[1]
    if found:
        return found  # kept already: no need to ask GitHub
    left = dict(tips)
    for repo in repos:
        on_remote = remotes.commits(repo)
        left = {ref: sha for ref, sha in left.items() if sha not in on_remote}
    if left:
        for repo in repos:
            merged = remotes.merged_heads(repo)
            left = {ref: sha for ref, sha in left.items() if sha not in merged}
    if left:
        first = next(iter(left))
        more = f" and {len(left) - 1} more" if len(left) > 1 else ""
        found.append(("commits not on GitHub", f"{first} {left[first][:9]}{more}"))
    known = set().union(*(remotes.tags(r) for r in repos)) if tags else set()
    lost = [ref for ref, sha in tags if (ref, sha) not in known]
    if lost:
        found.append(("commits not on GitHub", f"{len(lost)} local-only tag(s): {lost[0]}"))
    return found


def judge(copy: Path, tree: Tree, work: Work, remotes: Remotes, linked: Iterable[Path], names: set[str],
          now: float) -> dict:
    """One row of the report; `reasons` is empty for a deletable copy. `linked`: where other copies' symlinks lead;
    `names`: see `protected`."""
    row = {"name": copy.name, "path": str(copy), "kind": "clone" if (copy / ".git").is_dir() else "worktree",
           "repo": None, "size_bytes": tree.size.once,
           "last_change": datetime.fromtimestamp(tree.newest).astimezone().isoformat(timespec="seconds")}
    reasons: list[Reason] = []
    try:
        repos = github_repos(copy)
        row["repo"] = repos[0] if repos else None
        why = protected(copy.name, repos, names)
        if why:
            return {**row, "reasons": [why]}
        reasons += work.reasons(copy)
        if tree.error:
            reasons.append(("unknown", tree.error))
        if now - tree.newest < QUIET_S:
            reasons.append(("changed in the last 24 hours", row["last_change"]))
        if any(p.is_relative_to(copy) for p in linked):
            reasons.append(("needed by another copy", "a symbolic link in another copy leads into it"))
        for check in (lambda: file_reasons(copy, tree), lambda: ref_reasons(copy, repos, remotes)):
            try:
                reasons += check()
            except Unknown as exc:
                reasons.append(("unknown", str(exc)))
    except Exception as exc:  # noqa: BLE001 - whatever goes wrong, the copy is kept and the others are judged
        reasons.append(("unknown", str(exc) if isinstance(exc, Unknown) else f"{type(exc).__name__}: {exc}"[:160]))
    return {**row, "reasons": reasons}


def dependency_folders(copy: Path, row: dict, tree: Tree, linked: Iterable[Path], now: float) -> list[Path]:
    """The folders of a kept copy that its committed lock file rebuilds."""
    codes = {code for code, _ in row["reasons"]}
    if not codes or codes & {*PROTECT_CODES, "in use", "unknown"} or now - tree.newest < IDLE_S:
        return []
    found = []
    for folder in tree.dependencies:
        if any(p.is_relative_to(folder) for p in [*tree.nested_git, *linked]):
            continue
        base = folder.parent.relative_to(copy)
        locks = [str(base / lock) for lock in DEPENDENCY_DIRS[folder.name]]
        try:
            committed = git(copy, "ls-tree", "--name-only", "HEAD", "--", *locks).split("\n")
            lock = next(filter(None, committed), None)
            if (lock and not git(copy, "status", "--porcelain", "--", lock)
                    and not git(copy, "ls-files", "--", str(folder.relative_to(copy)))):
                found.append(folder)
        except Unknown:
            continue
    return found


# --- the report ---------------------------------------------------------------------------------------------

def report(root: Path, remotes: Remotes | None = None, sources: dict[str, Callable[[], list]] | None = None,
           now: float | None = None) -> dict:
    now = time.time() if now is None else now
    remotes = remotes or Remotes()
    root = Path(os.path.realpath(root))
    children = [c for c in sorted(root.iterdir()) if c.is_dir() and not c.is_symlink()]
    copies = [c for c in children if os.path.lexists(c / ".git")]
    names = {c.name.lower() for c in copies}
    with ThreadPoolExecutor(WORKERS) as pool:
        trees = dict(zip(copies, pool.map(read_tree, copies)))
        work = Work.read(root, sources)
        links = {c: [p for o, t in trees.items() if o != c for p in t.links if p.is_relative_to(c)] for c in copies}
        rows = list(pool.map(lambda c: judge(c, trees[c], work, remotes, links[c], names, now), copies))
    deletable = [r for r in rows if not r["reasons"]]
    folders, sizes = [], []
    held: list[Size] = []
    for c, row in zip(copies, rows):
        if row["reasons"] and row["reasons"][0][0] in PROTECT_CODES:
            held += trees[c].dependencies.values()
        for f in dependency_folders(c, row, trees[c], links[c], now):
            size = trees[c].dependencies[f]
            sizes.append(size)
            folders.append({"path": str(f), "copy": c.name, "size_bytes": size.once, "last_change": row["last_change"]})
    kept = [{**r, "reasons": [{"code": code, "detail": d} for code, d in r["reasons"]]} for r in rows if r["reasons"]]
    for r in deletable:
        del r["reasons"]
    by_size = lambda r: -r["size_bytes"]  # noqa: E731
    return {
        "root": str(root), "generated_at": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
        "deletable": sorted(deletable, key=by_size), "dependency_folders": sorted(folders, key=by_size),
        "kept": sorted(kept, key=lambda r: r["name"]),
        "kept_by_first_reason": dict(Counter(r["reasons"][0]["code"] for r in kept).most_common()),
        "totals": {
            "copies": len(copies), "not_git_folders": len(children) - len(copies), "deletable": len(deletable),
            "deletable_bytes": freed(trees[Path(r["path"])].size for r in deletable),
            "dependency_folders": len(folders), "dependency_bytes": freed(sizes),
            "protected_dependency_folders": len(held), "protected_dependency_bytes": freed(held),
        },
        "remote_data": str(remotes.directory) if remotes.directory else None, "notes": list(NOTES),
    }


def _gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render(r: dict, limit: int = 20) -> str:
    """Markdown that also reads well in a terminal. `limit` 0 shows every row."""
    t = r["totals"]
    out = [f"# Finished project copies in {r['root']}", "", f"{r['generated_at']}. {NOTES[0]}", "",
           "| | Count | Size |", "| --- | ---: | ---: |",
           f"| Deletable copies | {t['deletable']} | {_gb(t['deletable_bytes'])} |",
           f"| Dependency folders in kept copies, idle over 7 days | {t['dependency_folders']} | {_gb(t['dependency_bytes'])} |",
           f"| **Total that could go** | | **{_gb(t['deletable_bytes'] + t['dependency_bytes'])}** |",
           f"| Kept copies | {t['copies'] - t['deletable']} | |",
           f"| Folders that are no git copy (never proposed) | {t['not_git_folders']} | |", ""]

    def table(title: str, head: str, rows: list[str]) -> None:
        shown = rows[:limit] if limit else rows
        out.extend([f"## {title}", "", head, re.sub(r"[^|]+", " --- ", head), *shown])
        if len(shown) < len(rows):
            out.append(f"\n... and {len(rows) - len(shown)} more (`--limit 0` or `--json` shows all)")
        out.append("")

    table("Deletable", "| Copy | Repository | Size | Last change |",
          [f"| {_cell(d['name'])} | {d['repo']} | {_gb(d['size_bytes'])} | {d['last_change'][:10]} |" for d in r["deletable"]])
    table("Dependency folders", "| Folder | Size | Last change in the copy |",
          [f"| {_cell(os.path.relpath(d['path'], r['root']))} | {_gb(d['size_bytes'])} | {d['last_change'][:10]} |"
           for d in r["dependency_folders"]])
    out += [f"Not proposed: {t['protected_dependency_folders']} dependency folders in protected copies (also those without a GitHub remote), "
            f"{_gb(t['protected_dependency_bytes'])}.", ""]
    out += ["## Kept", "", "| First reason | Copies |", "| --- | ---: |",
            *(f"| {code} | {n} |" for code, n in r["kept_by_first_reason"].items()), "", *(f"- {n}" for n in r["notes"][1:])]
    if r["remote_data"]:
        out.append(f"- Commit data read from GitHub is in {r['remote_data']}; the system clears it.")
    return "\n".join(out)


def run(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime cleanup", allow_abbrev=False,
                                description="report project copies that could be deleted without loss; deletes nothing")
    p.add_argument("--path", type=Path, help="folder that holds the copies (default: the projects root, ~/Projects)")
    p.add_argument("--json", action="store_true", help="the full list, with every reason, as JSON")
    p.add_argument("--limit", type=int, default=20, help="rows per table, 0 for all (default 20)")
    a = p.parse_args(argv)
    root = (a.path or inflight.configured_root()).expanduser()
    if not root.is_dir():
        print(json.dumps({"ok": False, "error": f"no such folder: {root}"}))
        return 2
    print(f"reading the copies in {root}, this can take minutes ...", file=sys.stderr)
    result = report(root)
    print(json.dumps(result, ensure_ascii=False, indent=1) if a.json else render(result, max(0, a.limit)))
    return 0
