"""Board council helper (ADR-0024, `cimcime council`). No network, no model call."""
import io
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cimcime import cli, council, worker_meter
from cimcime.cli import _local_command

REPO = Path(__file__).resolve().parents[1]
FORBIDDEN_IN_PACKET = (*council.PERSONAS, "opus", "sonnet", "haiku", "CEO", "CTO", "CFO", "CPO")


# --- fixtures ------------------------------------------------------------------------------------------

def _rec(mid, ts, model="claude-sonnet", usage=(1, 10, 100, 5)):
    u = dict(zip(worker_meter.TOKEN_FIELDS, usage))
    return json.dumps({"type": "assistant", "timestamp": ts, "uuid": mid + ts,
                       "message": {"id": mid, "model": model, "content": [], "usage": u}})


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _project(root, agents):
    """agents: {name: (agentType, [records])}, written as subagent transcripts."""
    sub = root / "s" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    for name, (atype, recs) in agents.items():
        (sub / f"{name}.jsonl").write_text("\n".join(recs) + "\n")
        (sub / f"{name}.meta.json").write_text(json.dumps({"agentType": atype}))
    return root


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    tx = tmp_path / "transcripts"
    tx.mkdir()
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tx))
    repo = tmp_path / "repo"
    repo.mkdir()
    return tmp_path


def _decision(tmp_path, body="We will build the thing.\n", name="decision.md", roots=None):
    roots = roots or [tmp_path / "repo"]
    path = tmp_path / name
    path.write_text(f"# A decision\nRepo roots: {', '.join(str(r) for r in roots)}\n\n{body}", encoding="utf-8")
    return path


def _cmd(capsys, monkeypatch, *args, stdin=None):
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = _local_command(["council", *map(str, args)])
    cap = capsys.readouterr()
    try:
        out = json.loads(cap.out)
    except ValueError:
        out = cap.out
    return code, out, cap.err


def _start(capsys, monkeypatch, decision, *extra, verdict="normal"):
    return _cmd(capsys, monkeypatch, "start", "--decision-file", decision, "--title", "T", "--verdict", verdict,
                *extra)


def _state(env, run):
    return json.loads((env / "state" / "council" / run / "state.json").read_text())


def _edit_state(env, run, **changes):
    st = _state(env, run)
    st.update(changes)
    (env / "state" / "council" / run / "state.json").write_text(json.dumps(st))
    return st


def _finding(n, claim="the rollout has no owner", evidence="UNVERIFIED: ask who runs it", words=0):
    pad = " ".join(["word"] * words)
    return (f"{n}. Claim: {claim} {pad}\n   Evidence: {evidence}\n   Requested change: name an owner.\n")


def _answers(agents=council.PERSONAS, overrides=None):
    overrides = overrides or {}
    return "".join(f"=== {a} ===\n{overrides.get(a, _finding(1))}\n" for a in agents)


def _briefed(capsys, monkeypatch, env, *extra, verdict="normal", decision=None):
    code, out, _ = _start(capsys, monkeypatch, decision or _decision(env), *extra, verdict=verdict)
    assert code == 0, out
    assert _cmd(capsys, monkeypatch, "brief", out["run"])[0] == 0
    return out["run"]


# --- budget and agent files ----------------------------------------------------------------------------

def test_budget_totals():
    council_plan, _ = council.build_plan("council", "normal", False)
    single_plan, _ = council.build_plan("single", "normal", False)
    assert sum(p["budget"] for p in council_plan) == 124_000
    assert sum(p["budget"] for p in single_plan) == 91_000
    assert 124_000 < council.HARD_STOP and 91_000 < council.HARD_STOP
    assert council.STAGE2_GATE + 3 * council.BUDGET["ranker"] + council.BUDGET["board:council"] < council.HARD_STOP


def _frontmatter(name):
    text = (REPO / ".claude" / "agents" / f"{name}.md").read_text(encoding="utf-8")
    head = text.split("---", 2)[1]
    return dict(line.split(":", 1) for line in head.strip().splitlines() if ":" in line)


def test_agent_files_match_pins():
    for agent, model in council.PINS.items():
        fm = _frontmatter(agent)
        assert fm["model"].strip() == model, agent
    assert "Bash" in [t.strip() for t in _frontmatter("board")["tools"].split(",")]
    for agent in council.PERSONAS:
        assert [t.strip() for t in _frontmatter(agent)["tools"].split(",")] == ["Read"], agent


def test_council_is_a_local_command():
    assert "council" in cli._LOCAL_COMMANDS


# --- start ---------------------------------------------------------------------------------------------

def test_start_council_at_normal(env, capsys, monkeypatch):
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 0
    assert out["mode"] == "council" and out["board_model"] == "opus" and out["planned_tokens"] == 124_000
    assert "labels" not in out and "rankers" not in out
    plan = _state(env, out["run"])["plan"]
    assert len(plan) == 9
    models = {p["agent"]: p["model"] for p in plan if p["stage"] == 1}
    assert models == {"board-cto": "opus", "board-investor": "opus", "board-ceo": "sonnet",
                      "board-cfo": "sonnet", "board-cpo": "sonnet"}
    assert [p["model"] for p in plan if p["stage"] == 2] == ["sonnet"] * 3
    assert all(p["reason"].startswith("pinned") for p in plan)


def test_every_dispatch_goes_through_picker(env, capsys, monkeypatch):
    calls = []
    real = council.select_model

    def recording(kind, complexity, risk, verdict, **kw):
        sel = real(kind, complexity, risk, verdict, **kw)
        calls.append((kind, complexity, sel.model, sel.reason))
        return sel

    monkeypatch.setattr(council, "select_model", recording)
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 0
    assert [c[0] for c in calls].count("review") == 1
    assert all(c[0].startswith("pinned:") for c in calls if c[0] != "review")
    picked = {(c[0], c[1], c[2], c[3]) for c in calls}
    for p in _state(env, out["run"])["plan"]:
        if p["agent"] == "board":
            kind, cx = "pinned:opus", "high"
        elif p["agent"] == "ranker":
            kind, cx = "pinned:sonnet", "med"
        else:
            kind, cx = f"pinned:{council.PINS[p['agent']]}", "med"
        assert (kind, cx, p["model"], p["reason"]) in picked, p


def test_start_watch_is_single_one_tier_down(env, capsys, monkeypatch):
    code, out, _ = _start(capsys, monkeypatch, _decision(env), verdict="watch")
    assert code == 0
    assert (out["mode"], out["mode_reason"], out["board_model"], out["planned_tokens"]) == \
        ("single", "usage-watch", "sonnet", 91_000)
    plan = _state(env, out["run"])["plan"]
    models = {p["agent"]: p["model"] for p in plan}
    assert models["board-cto"] == "sonnet" and models["board-ceo"] == "haiku"
    assert not [p for p in plan if p["stage"] == 2]


@pytest.mark.parametrize("verdict", ["defer", "stop_dev", "unknown"])
def test_start_refused_by_usage(env, capsys, monkeypatch, verdict):
    code, out, _ = _start(capsys, monkeypatch, _decision(env), verdict=verdict)
    assert code == 1 and out["refused"] is True and out["single_allowed"] is False
    assert not (env / "state" / "council").exists() or not any((env / "state" / "council").iterdir())


def test_start_refused_by_daily_cap(env, capsys, monkeypatch):
    monkeypatch.setenv("CIMCIME_WORKER_DAILY_CAP", "1")
    _project(env / "transcripts", {"agent-x": ("general-purpose", [_rec("m1", _iso(time.time()))])})
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 1 and out["reason"].startswith("worker-daily-cap")
    assert out["resets_at"] and out["single_allowed"] is True
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--mode", "single")
    assert code == 0 and out["mode"] == "single"


def test_cap_failure_never_blocks(env, capsys, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("meter down")

    monkeypatch.setattr(worker_meter, "cap_status", boom)
    code, out, err = _start(capsys, monkeypatch, _decision(env))
    assert code == 0 and out["mode"] == "council"
    assert "warning:" in err


def test_decision_file_limits(env, capsys, monkeypatch):
    header = f"# A decision\nRepo roots: {env / 'repo'}\n"
    ok = env / "ok.md"
    ok.write_bytes((header + "x" * (10_000 - len(header))).encode())
    code, out, _ = _start(capsys, monkeypatch, ok)
    assert code == 0
    _cmd(capsys, monkeypatch, "abandon", out["run"])
    long = env / "long.md"
    long.write_bytes((header + "x" * (10_001 - len(header))).encode())
    code, out, _ = _start(capsys, monkeypatch, long)
    assert code == 2 and out["error"].startswith("decision-file-too-long: 10001 chars")
    code, out, _ = _start(capsys, monkeypatch, env / "missing.md")
    assert code == 2
    code, out, _ = _start(capsys, monkeypatch, _decision(env, roots=[env / "no-such-dir"]))
    assert code == 2


def test_daily_count_and_owner_asked(env, capsys, monkeypatch):
    for _ in range(3):
        run = _briefed(capsys, monkeypatch, env)
        code, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin="")
        assert out["next"] == "fail" and _state(env, run)["status"] == "finished"
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert (out["mode"], out["mode_reason"]) == ("single", "council-daily-count")
    _cmd(capsys, monkeypatch, "abandon", out["run"])
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--owner-asked")
    assert code == 0 and out["mode"] == "council"


def test_busy_and_abandoned(env, capsys, monkeypatch):
    code, first, _ = _start(capsys, monkeypatch, _decision(env))
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 1 and out["reason"] == f"council-busy: run {first['run']} is open"
    _edit_state(env, first["run"], started_at=time.time() - 46 * 60)
    code, second, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 0 and _state(env, first["run"])["status"] == "abandoned"
    assert _cmd(capsys, monkeypatch, "abandon", second["run"])[1]["status"] == "abandoned"
    run = _briefed(capsys, monkeypatch, env)
    _cmd(capsys, monkeypatch, "ingest", run, stdin="")
    assert _cmd(capsys, monkeypatch, "abandon", run)[1]["status"] == "finished"
    assert _cmd(capsys, monkeypatch, "abandon", "20990101-000000-abcd")[0] == 2


def _failed_review(capsys, monkeypatch, run):
    """Brief and ingest nothing: the run ends `finished` with REVIEW FAILED, a review that ran."""
    assert _cmd(capsys, monkeypatch, "brief", run)[0] == 0
    assert _cmd(capsys, monkeypatch, "ingest", run, stdin="")[1]["next"] == "fail"


def test_rerun_limit(env, capsys, monkeypatch):
    _, x, _ = _start(capsys, monkeypatch, _decision(env))
    _cmd(capsys, monkeypatch, "abandon", x["run"])
    code, r1, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", x["run"])
    assert code == 0
    _failed_review(capsys, monkeypatch, r1["run"])
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", x["run"])
    assert code == 1 and out["reason"] == "rerun-limit: one re-run per decision"
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", r1["run"])
    assert code == 1  # a re-run of a re-run is a second re-run of the same decision
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", x["run"], "--owner-asked")
    assert code == 0
    _cmd(capsys, monkeypatch, "abandon", out["run"])
    assert _start(capsys, monkeypatch, _decision(env), "--rerun-of", "20990101-000000-abcd")[0] == 2


def test_abandoned_rerun_does_not_use_up_the_rerun(env, capsys, monkeypatch):
    _, x, _ = _start(capsys, monkeypatch, _decision(env))
    _failed_review(capsys, monkeypatch, x["run"])
    _, y, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", x["run"])
    _edit_state(env, y["run"], started_at=time.time() - 16 * 60)
    assert _cmd(capsys, monkeypatch, "brief", y["run"])[1]["reason"] == "plan-stale"
    code, z, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", x["run"])
    assert code == 0, z
    _cmd(capsys, monkeypatch, "abandon", z["run"])
    # a re-run of the abandoned re-run is still the one re-run of x
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", y["run"])
    assert code == 0, out
    _failed_review(capsys, monkeypatch, out["run"])
    code, out, _ = _start(capsys, monkeypatch, _decision(env), "--rerun-of", x["run"])
    assert code == 1 and out["reason"].startswith("rerun-limit")


def test_abandoned_runs_do_not_count_toward_daily_councils(env, capsys, monkeypatch):
    for _ in range(3):
        _, out, _ = _start(capsys, monkeypatch, _decision(env))
        assert out["mode"] == "council"
        _cmd(capsys, monkeypatch, "abandon", out["run"])
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 0 and (out["mode"], out["mode_reason"]) == ("council", "normal")


def test_busy_lock_holds_for_45_minutes(env, capsys, monkeypatch):
    _, first, _ = _start(capsys, monkeypatch, _decision(env))
    _edit_state(env, first["run"], started_at=time.time() - 44 * 60)
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 1 and out["reason"].startswith("council-busy")
    assert _state(env, first["run"])["status"] == "started"


def test_helper_error_path_releases_lock_on_abandon(env, capsys, monkeypatch):
    """board.md: ingest exit 2 means continue as synthesize; the run stays open until Cimcime abandons it."""
    run = _briefed(capsys, monkeypatch, env)
    assert _cmd(capsys, monkeypatch, "ingest", run, stdin="=== board-coo ===\nx\n")[0] == 2
    assert _cmd(capsys, monkeypatch, "finish", run)[0] == 2
    _, st, _ = _cmd(capsys, monkeypatch, "status", run)
    assert st["status"] == "briefed"
    assert _start(capsys, monkeypatch, _decision(env))[1]["reason"].startswith("council-busy")
    assert _cmd(capsys, monkeypatch, "abandon", run)[1]["status"] == "abandoned"
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 0 and out["refused"] is False


def test_foreign_state_files_are_skipped(env, capsys, monkeypatch):
    root = env / "state" / "council"
    for name, content in (("20260101-000000-aaaa", "[1, 2]"), ("20260101-000000-bbbb", '{"status": "started"}')):
        (root / name).mkdir(parents=True)
        (root / name / "state.json").write_text(content)
    code, out, _ = _start(capsys, monkeypatch, _decision(env))
    assert code == 0, out


def test_unexpected_exception_exits_2(env, capsys, monkeypatch):
    def boom(run_id):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(council, "load_state", boom)
    code, out, err = _cmd(capsys, monkeypatch, "status", "20260101-000000-aaaa")
    assert code == 2 and out["error"] == "unexpected RuntimeError in council status: disk on fire"
    assert "council: error: unexpected RuntimeError" in err


def test_labels_and_rankers_are_drawn_per_run(env, capsys, monkeypatch):
    labels, rankers = set(), set()
    for _ in range(8):
        _, out, _ = _start(capsys, monkeypatch, _decision(env))
        st = _state(env, out["run"])
        assert sorted(st["labels"]) == sorted(council.PERSONAS) and sorted(st["labels"].values()) == list("ABCDE")
        labels.add(tuple(st["labels"][p] for p in council.PERSONAS))
        rankers.add(tuple(st["rankers"]))
        _cmd(capsys, monkeypatch, "abandon", out["run"])
    # eight identical draws out of 120 orders: probability 120**-7
    assert len(labels) > 1 and len(rankers) > 1


def test_full_document_line(env, capsys, monkeypatch):
    for bad in ("Full document: /no/such/file.md", "Full document: relative/doc.md", "Full document:"):
        code, out, _ = _start(capsys, monkeypatch, _decision(env, body=f"{bad}\n"))
        assert code == 2 and out["error"].startswith("full document is not"), bad
    full = env / "full.md"
    full.write_text("everything\n")
    code, out, _ = _start(capsys, monkeypatch, _decision(env, body=f"Full document: {full}\n"))
    assert code == 0 and _state(env, out["run"])["full_document"] == str(full.resolve())


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_state_files_are_private(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    d = env / "state" / "council" / run
    assert d.stat().st_mode & 0o777 == 0o700
    files = [d / "state.json", d / "packet.md", *(d / "answers").iterdir()]
    assert len(files) == 7
    for f in files:
        assert f.stat().st_mode & 0o777 == 0o600, f


def test_status_checks(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    assert _cmd(capsys, monkeypatch, "brief", run)[0] == 2  # a second brief cannot re-open the run
    assert _cmd(capsys, monkeypatch, "rank", run, stdin="")[0] == 2
    assert _cmd(capsys, monkeypatch, "finish", run)[0] == 2
    assert _state(env, run)["status"] == "briefed"
    _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert _cmd(capsys, monkeypatch, "brief", run)[0] == 2
    _cmd(capsys, monkeypatch, "rank", run, stdin="")
    assert _state(env, run)["status"] == "ranked"
    assert _cmd(capsys, monkeypatch, "rank", run, stdin="")[0] == 2
    assert _cmd(capsys, monkeypatch, "finish", run, stdin="Verdict: validated\n")[0] == 0
    assert _cmd(capsys, monkeypatch, "finish", run, stdin="Verdict: validated\n")[0] == 2
    assert _cmd(capsys, monkeypatch, "rank", run, stdin="")[0] == 2


# --- brief and ingest ----------------------------------------------------------------------------------

def test_brief_prompts(env, capsys, monkeypatch):
    marker = "MARKER-SENTENCE-THAT-MUST-NOT-LEAK"
    decision = _decision(env, body=f"{marker}\n")
    _, s, _ = _start(capsys, monkeypatch, decision)
    code, out, _ = _cmd(capsys, monkeypatch, "brief", s["run"])
    assert code == 0 and len(out["stage1"]) == 5
    prompts = {e["agent"]: e["prompt"] for e in out["stage1"]}
    assert "3 further Read calls" in prompts["board-cto"]
    assert "2 further Read calls" in prompts["board-investor"]
    assert "no further Read calls" in prompts["board-ceo"]
    for p in prompts.values():
        assert str(decision.resolve()) in p and marker not in p
        assert p.startswith(f"Board review {s['run']}, stage 1. Decision file: ")
    _cmd(capsys, monkeypatch, "abandon", s["run"])
    _, s2, _ = _start(capsys, monkeypatch, decision)
    _edit_state(env, s2["run"], started_at=time.time() - 16 * 60)
    code, out, _ = _cmd(capsys, monkeypatch, "brief", s2["run"])
    assert code == 1 and out == {"refused": True, "reason": "plan-stale"}
    assert _state(env, s2["run"])["status"] == "abandoned"  # releases the busy lock for the new start
    assert _start(capsys, monkeypatch, decision)[0] == 0


def test_ingest_scrub_and_labels(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    cto = (_finding(1, claim="As the CTO, this leaves investors exposed.")
           + "SWEEP:\nS1 checked: nothing live\nS2 1\nS3 1\nS4 1\nS5 checked: no network change\n")
    code, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers(overrides={"board-cto": cto}))
    assert code == 0 and out["scrubbed"] == 2 and out["next"] == "rank" and out["sweep_present"] is True
    st = _state(env, run)
    label = st["labels"]["board-cto"]
    stored = (env / "state" / "council" / run / "answers" / f"{label}.md").read_text()
    assert stored.startswith(f"{label}.1 Claim: As the [role], this leaves [role] exposed.")
    assert f"{label}.1" in st["checks"]
    assert st["sweep"]["board-cto"].startswith("SWEEP:")
    packet = (env / "state" / "council" / run / "packet.md").read_text()
    assert "SWEEP" not in packet and "S5 checked" not in packet


def test_scrub_ignores_case():
    text, n = council.scrub("The Ceo, an INVESTOR and the Chief  Financial\nOfficer; Board-CTO agrees. Ceomatic stays.")
    assert n == 4
    assert text == "The [role], an [role] and the [role]; [role] agrees. Ceomatic stays."


def test_evidence_is_checked_before_the_scrub(env, capsys, monkeypatch):
    cite = env / "repo" / ".claude" / "agents" / "board-cto.md"
    cite.parent.mkdir(parents=True)
    cite.write_text("1\n2\n3\n4\n")
    decision = _decision(env, body="We think the investor sees a cheaper path.\n")
    run = _briefed(capsys, monkeypatch, env, decision=decision)
    ev = 'DOC: "the investor sees a cheaper path" and CITE: .claude/agents/board-cto.md:3'
    _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers(overrides={"board-cfo": _finding(1, evidence=ev)}))
    st = _state(env, run)
    label = st["labels"]["board-cfo"]
    assert st["checks"][f"{label}.1"] == ["ok", "ok"]
    stored = (env / "state" / "council" / run / "answers" / f"{label}.md").read_text()
    assert "the [role] sees a cheaper path" in stored and "agents/[role].md:3" in stored
    assert "[check: ok; ok]" in stored


@pytest.mark.parametrize("head", ["**1. Claim:** the rollout has no owner", "1. **Claim:** the rollout has no owner",
                                  "1. Claim: the rollout has no owner"])
def test_bold_finding_numbering(head):
    raw = f"{head}\n   Evidence: UNVERIFIED: ask\n   Requested change: name one.\n"
    findings = council.parse_findings(raw)
    assert findings is not None and len(findings) == 1
    first = council.format_finding(findings[0], "C.1", ["unverified"]).splitlines()[0]
    assert first == "C.1 Claim: the rollout has no owner"


def test_single_long_finding_is_cut_not_dropped(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run,
                     stdin=_answers(overrides={"board-cpo": _finding(1, words=400)}))
    assert "board-cpo" in out["valid"] and out["truncated"] == ["board-cpo"]
    st = _state(env, run)
    label = st["labels"]["board-cpo"]
    text = (env / "state" / "council" / run / "answers" / f"{label}.md").read_text()
    words = re.sub(r"\[check: [^\]]*\]", "", text).split()
    assert words[:3] == [f"{label}.1", "Claim:", "the"] and len(words) == 300


def test_ingest_caps(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    seven = "".join(_finding(i) for i in range(1, 8))
    long = "".join(_finding(i, words=70) for i in range(1, 6))
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run,
                     stdin=_answers(overrides={"board-ceo": seven, "board-cfo": long}))
    assert set(out["truncated"]) == {"board-ceo", "board-cfo"}
    st = _state(env, run)
    ans = env / "state" / "council" / run / "answers"
    ceo = (ans / f"{st['labels']['board-ceo']}.md").read_text()
    assert len(re.findall(r"^[A-E]\.\d+ Claim:", ceo, re.M)) == 5
    cfo = (ans / f"{st['labels']['board-cfo']}.md").read_text()
    cfo_words = re.sub(r"\[check: [^\]]*\]", "", cfo)
    assert len(cfo_words.split()) <= 300 and len(re.findall(r"Claim:", cfo)) < 5


def test_packet_is_anonymous(env, capsys, monkeypatch):
    marker = "MARKER-SENTENCE-THAT-MUST-NOT-LEAK"
    run = _briefed(capsys, monkeypatch, env, decision=_decision(env, body=f"{marker}\n"))
    named = _finding(1, claim="The CEO and board-cfo views and the chief financial officer disagree.")
    _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers(overrides={"board-ceo": named}))
    packet = (env / "state" / "council" / run / "packet.md").read_text()
    for word in FORBIDDEN_IN_PACKET:
        assert word not in packet, word
    assert marker not in packet
    assert packet.startswith(f"# Board review {run}: stage 2 packet\nAnswers to rank: A, B, C, D, E.\n")
    assert packet.count("ask who runs it [check: unverified]") == 5


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "gitrepo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "exists.py").write_text("a\nb\nc\nd\ne\n")
    git = ["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    return repo, sha


def test_evidence_checks(tmp_path, git_repo):
    repo, sha = git_repo
    outside = tmp_path / "outside.txt"
    outside.write_text("x\n")
    decision = tmp_path / "decision.md"
    decision.write_text("The bench rig  flashes\nthe   NODE over USB.\n")

    def check(evidence):
        return council.check_evidence(evidence, decision.read_text(), [repo], [decision])

    assert check("CITE: src/exists.py:3") == ["ok"]
    assert check("CITE: src/exists.py:2-5") == ["ok"]
    assert check("CITE: src/exists.py:999") == ["cite line out of range"]
    assert check("CITE: src/missing.py:1") == ["cite file missing"]
    assert check(f"CITE: {outside}:1") == ["cite outside roots"]
    assert check("CITE: ../outside.txt:1") == ["cite outside roots"]
    assert check("CITE: src/../../outside.txt:1") == ["cite outside roots"]
    assert check(f"CITE: {decision}:2") == ["ok"]
    assert check(f"CITE: commit {sha[:10]}") == ["ok"]
    assert check("CITE: commit deadbeefdeadbeef") == ["commit missing"]
    res = check("NOT FOUND: exists.py")
    assert len(res) == 1 and res[0].startswith("exists: ") and res[0].endswith("src/exists.py")
    assert check("NOT FOUND: simulate_node.py") == ["ok"]
    assert check('DOC: "the bench RIG flashes the node"') == ["ok"]
    assert check('DOC: "the bench rig erases the node"') == ["quote not in file"]
    assert check("UNVERIFIED: whether the Pi has a backup") == ["unverified"]
    assert check("it just seems risky") == ["untagged"]
    assert check('DOC: "bench rig" and CITE: src/exists.py:999') == ["ok", "cite line out of range"]
    assert council.check_evidence(f"CITE: commit {sha[:10]}", "", [tmp_path / "not-a-repo"], []) == ["not checked"]


def test_ingest_next(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert out["next"] == "rank" and len(out["stage2"]) == 3
    assert len({e["prompt"] for e in out["stage2"]}) == 1
    packet = env / "state" / "council" / run / "packet.md"
    assert packet.is_file()
    assert out["stage2"][0]["prompt"] == (
        f"Board review {run}, stage 2. Packet: {packet}. "
        f"Decision file (do not open): {_state(env, run)['decision_file']}. Answer in your stage 2 format.")
    assert sorted(e["agent"] for e in out["stage2"]) == sorted(_state(env, run)["rankers"])
    _cmd(capsys, monkeypatch, "abandon", run)

    run = _briefed(capsys, monkeypatch, env)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers(council.PERSONAS[:3]))
    assert (out["next"], out["next_reason"]) == ("synthesize", "stage1-incomplete")
    assert out["sweep_present"] is False
    _cmd(capsys, monkeypatch, "abandon", run)

    run = _briefed(capsys, monkeypatch, env)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers(council.PERSONAS[:2]))
    assert out["next"] == "fail" and _state(env, run)["status"] == "finished"

    run = _briefed(capsys, monkeypatch, env, "--mode", "single")
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert (out["next"], out["next_reason"]) == ("synthesize", "requested") and "stage2" not in out


def test_ingest_rejects_unknown_agent_and_wrong_status(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    assert _cmd(capsys, monkeypatch, "ingest", run, stdin="=== board-coo ===\nx\n")[0] == 2
    _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())[0] == 2


def _stage1_transcripts(root, start, totals):
    agents = {}
    for i, (agent, n) in enumerate(zip(council.PERSONAS, totals)):
        agents[f"agent-{i}"] = (agent, [_rec(f"a{i}-1", _iso(start + 1), usage=(0, 0, 100, 0)),
                                        _rec(f"a{i}-2", _iso(start + 2), usage=(0, 0, n, 0))])
    _project(root, agents)


@pytest.mark.parametrize("totals,expected", [
    ([14_000, 14_000, 14_000, 14_000, 14_001], ("synthesize", "stage1-over-budget")),
    ([14_000] * 5, ("rank", "normal")),
])
def test_stage2_gate(env, capsys, monkeypatch, totals, expected):
    run = _briefed(capsys, monkeypatch, env)
    st = _state(env, run)
    _edit_state(env, run, started_at=st["started_at"] - 60)
    _stage1_transcripts(env / "transcripts", st["started_at"], totals)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert (out["next"], out["next_reason"]) == expected
    assert out["stage1_dispatch_tokens"] == sum(totals)


def test_stage2_gate_without_transcripts(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert out["next"] == "rank" and out["stage1_dispatch_tokens"] is None


# --- rank ----------------------------------------------------------------------------------------------

FIXED_LABELS = {"board-ceo": "A", "board-cto": "B", "board-cfo": "C", "board-cpo": "D", "board-investor": "E"}
FIXED_RANKERS = ["board-ceo", "board-cto", "board-cfo"]


def _ranked_run(capsys, monkeypatch, env):
    _, s, _ = _start(capsys, monkeypatch, _decision(env))
    _edit_state(env, s["run"], labels=FIXED_LABELS, rankers=FIXED_RANKERS)
    _cmd(capsys, monkeypatch, "brief", s["run"])
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", s["run"], stdin=_answers())
    assert out["next"] == "rank"
    return s["run"]


def _ranking(order, strongest="B.1", doubt="none", missed="none"):
    return f"FINAL RANKING: {order}\nSTRONGEST: {strongest}\nDOUBT: {doubt}\nMISSED: {missed}\n"


def test_rank_aggregate_drops_self(env, capsys, monkeypatch):
    run = _ranked_run(capsys, monkeypatch, env)
    stdin = ("=== board-ceo ===\n" + _ranking("A > B > C > D > E", doubt="D.1 - no evidence given")
             + "=== board-cto ===\n" + _ranking("C > B > A > E > D", strongest="C.1", missed="no restore test")
             + "=== board-cfo ===\n" + _ranking("B > A > C > D > E"))
    code, out, _ = _cmd(capsys, monkeypatch, "rank", run, stdin=stdin)
    assert code == 0
    agg = {row["label"]: row for row in _state(env, run)["aggregate"]}
    assert agg["A"]["ranks"] == [2, 2] and agg["A"]["average"] == 2.0
    assert agg["B"]["ranks"] == [1, 1] and agg["B"]["average"] == 1.0
    assert agg["C"]["ranks"] == [2, 1] and agg["C"]["average"] == 1.5
    assert agg["D"]["ranks"] == [3, 4, 3] and agg["D"]["average"] == 3.33
    assert agg["E"]["ranks"] == [4, 3, 4] and agg["E"]["average"] == 3.67
    lines = out.splitlines()
    assert lines[0] == "RANKED: yes (3 rankers)"
    assert lines[3] == "| B | 1, 1 | 1.00 |" and lines[4] == "| C | 2, 1 | 1.50 |"
    assert "STRONGEST: B.1 (2), C.1 (1)" in lines
    assert "DOUBT: D.1 - no evidence given" in lines and "MISSED: no restore test" in lines


def test_rank_bad_input(env, capsys, monkeypatch):
    run = _ranked_run(capsys, monkeypatch, env)
    stdin = ("=== board-ceo ===\n" + _ranking("A > B > C > D > E")
             + "=== board-cto ===\n" + _ranking("A > B > C > D")
             + "=== board-cfo ===\n" + _ranking("A > A > B > C > D"))
    code, out, _ = _cmd(capsys, monkeypatch, "rank", run, stdin=stdin)
    assert code == 0 and out.startswith("RANKED: no (stage2-incomplete)")
    assert _state(env, run)["ranked"] is False
    assert council.parse_ranking("STRONGEST: A.1\n", ["A", "B"]) is None
    assert council.parse_ranking("FINAL RANKING: A, B\n", ["A", "B"]) is None


# --- tokens --------------------------------------------------------------------------------------------

def test_review_tokens_two_measures(env, monkeypatch):
    t0 = time.time() - 1000
    tx = env / "transcripts"
    _project(tx, {
        "agent-1": ("board-ceo", [_rec("c1", _iso(t0 + 1), usage=(0, 0, 5_000, 0)),
                                  _rec("c2", _iso(t0 + 2), usage=(0, 0, 9_000, 0)),
                                  _rec("c3", _iso(t0 + 3), usage=(0, 0, 12_000, 0))]),
        "agent-old": ("board-cfo", [_rec("o1", _iso(t0 - 100), usage=(0, 0, 99_000, 0))]),
    })
    state = {"started_at": t0, "ingested_at": None, "plan": []}
    r = council.review_tokens(state, time.time())
    assert r["stage1"] == {"dispatch": 12_000, "metered": 26_000, "dispatches": 1}
    assert r["dispatch_total"] == 12_000 and r["over_budget"] is False
    _project(tx, {"agent-2": ("board", [_rec("b1", _iso(t0 + 4), usage=(0, 0, 118_000, 0))])})
    r = council.review_tokens(state, time.time())
    assert r["dispatch_total"] == 130_000 and r["over_budget"] is False
    _project(tx, {"agent-3": ("board-cpo", [_rec("p1", _iso(t0 + 5), usage=(0, 0, 1, 0))])})
    assert council.review_tokens(state, time.time())["over_budget"] is True


def test_review_tokens_never_raises(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    st = _edit_state(env, run, started_at=_state(env, run)["started_at"] - 60)
    _stage1_transcripts(env / "transcripts", st["started_at"] + 1, [1] * 5)

    def boom(*a, **k):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(worker_meter, "load_calls", boom)
    r = council.review_tokens(_state(env, run), time.time())
    assert r["dispatch_total"] is None and r["stage1"]["dispatch"] is None
    assert r["error"] == "RuntimeError: unreadable"
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    assert out["next"] == "rank" and out["stage1_dispatch_tokens"] is None


# --- finish and status ---------------------------------------------------------------------------------

def test_finish_and_status_hide_map(env, capsys, monkeypatch):
    run = _ranked_run(capsys, monkeypatch, env)
    _, st, _ = _cmd(capsys, monkeypatch, "status", run)
    assert "labels" not in st and "rankers" not in st and st["tokens"]["hard_stop"] == 130_000
    _cmd(capsys, monkeypatch, "rank", run, stdin="".join(
        f"=== {r} ===\n" + _ranking("A > B > C > D > E") for r in FIXED_RANKERS))
    code, out, _ = _cmd(capsys, monkeypatch, "finish", run, stdin="Verdict: validated\n")
    assert code == 0
    lines = out.splitlines()
    assert lines[:2] == ["| Label | Persona | Model | Stage 2 ranker |", "|---|---|---|---|"]
    assert lines[2:7] == ["| A | CEO | sonnet | yes |", "| B | CTO | opus | yes |", "| C | CFO | sonnet | yes |",
                          "| D | CPO | sonnet | no |", "| E | Investor | opus | no |"]
    assert lines[7] == "Mode: council (normal)"
    assert lines[8] == "Tokens: stage 1 0, stage 2 0, board so far 0; planned 124000; hard stop 130000"
    assert lines[9:] == ["Dropped by the stage-1 cap: none"]
    _, st, _ = _cmd(capsys, monkeypatch, "status")
    assert st["run_id"] == run and st["labels"] == FIXED_LABELS and st["status"] == "finished"
    assert _cmd(capsys, monkeypatch, "status", "20990101-000000-abcd")[0] == 2


def test_finish_single_pass_mode_line(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env, "--mode", "single")
    _cmd(capsys, monkeypatch, "ingest", run, stdin=_answers())
    _, out, _ = _cmd(capsys, monkeypatch, "finish", run, stdin="Verdict: validated\n")
    assert "Mode: single pass (requested)" in out.splitlines()
    assert "| no |" in out and "| yes |" not in out


# --- quote normalisation (A10: backticks made a true quote fail) ----------------------------------------

def _quote(decision_text, quote):
    return council.check_evidence(f'DOC: "{quote}"', decision_text, [], [])


@pytest.mark.parametrize("file_text, quote", [
    ("| `57fcbfb`: OTA rollback race, seen only on the bench. |", "57fcbfb: OTA rollback race, seen only on the bench"),
    ("NVS must never be erased", "`NVS` must **never** be erased"),
    ("the **previous version** noted for _rollback_", "the previous version noted for rollback"),
    ("install N–N-1 and it’s done", "install N-N-1 and it's done"),
    ("the ‘never erase’ rule — always", "the 'never erase' rule - always"),
    ("it`s a quote\n  across   lines", "it`s a quote across lines"),
])
def test_doc_quote_ignores_markdown_markup(file_text, quote):
    assert _quote(file_text, quote) == ["ok"]


@pytest.mark.parametrize("file_text, quote", [
    ("| `57fcbfb`: OTA rollback race, seen only on the bench. |", "57fcbfb: OTA rollback race, fixed on the farm"),
    ("| `57fcbfb`: OTA rollback race |", "57fcbfb OTA rollback race"),
    ("`tools/check_no_erase.py` blocks it", "tools/checknoerase.py blocks it"),
    ("NVS must never be erased", "NVS must not be erased"),
    ("the bench rig", "``"),
])
def test_doc_quote_normalisation_still_rejects_a_fabricated_quote(file_text, quote):
    assert _quote(file_text, quote) == ["quote not in file"]


# --- the stage-1 cap is visible (A10: 12 of 25 findings were dropped silently) --------------------------

def test_ingest_records_dropped_findings(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    seven = "".join(_finding(i) for i in range(1, 8))
    long = "".join(_finding(i, words=70) for i in range(1, 6))
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run,
                     stdin=_answers(overrides={"board-ceo": seven, "board-cfo": long}))
    st = _state(env, run)
    ceo, cfo = st["labels"]["board-ceo"], st["labels"]["board-cfo"]
    kept_cfo = len([f for f in st["checks"] if f.startswith(cfo + ".")])
    assert 0 < kept_cfo < 5
    assert st["dropped"] == {"board-ceo": 2, "board-cfo": 5 - kept_cfo}
    assert out["dropped"] == st["dropped"]
    assert out["ids"] == sorted(st["checks"]) and f"{ceo}.5" in out["ids"] and f"{ceo}.6" not in out["ids"]
    packet = (env / "state" / "council" / run / "packet.md").read_text()
    answer = {m.group(1): m.group(2) for m in re.finditer(r"^## Answer ([A-E])\n(.*?)(?=^## Answer|\Z)", packet,
                                                           re.M | re.S)}
    assert "[2 more findings dropped by the length cap, not shown]" in answer[ceo]
    assert f"[{5 - kept_cfo} more findings dropped by the length cap, not shown]" in answer[cfo]
    assert sum("dropped by the length cap" in a for a in answer.values()) == 2
    assert "Findings dropped" in packet.split("## Answer")[0]


def test_single_long_finding_cut_counts_no_drop(env, capsys, monkeypatch):
    run = _briefed(capsys, monkeypatch, env)
    _, out, _ = _cmd(capsys, monkeypatch, "ingest", run,
                     stdin=_answers(overrides={"board-cpo": _finding(1, words=400)}))
    assert out["dropped"] == {} and _state(env, run)["dropped"] == {}


def _finished_lines(out):
    return [ln for ln in out.splitlines() if ln.startswith("Dropped")]


def test_finish_rejects_a_verdict_citing_a_finding_not_in_the_packet(env, capsys, monkeypatch):
    run = _ranked_run(capsys, monkeypatch, env)  # every answer has one finding: A.1 to E.1
    draft = "Verdict: needs revision\nFindings:\nF1 (C.1, C.4, E.3): x.\nDispositions: A.1 F1; C.1 F1; C.4 F1.\n"
    code, out, _ = _cmd(capsys, monkeypatch, "finish", run, stdin=draft)
    assert code == 1 and out["refused"] is True and out["reason"] == "verdict-cites-unknown-findings"
    assert out["ids"] == ["C.4", "E.3"]
    assert _state(env, run)["status"] == "ingested"  # the run stays open: drop the ids and finish again
    code, out, _ = _cmd(capsys, monkeypatch, "finish", run, stdin="Verdict: validated\nDispositions: A.1 set aside.\n")
    assert code == 0 and _state(env, run)["status"] == "finished"
    assert _finished_lines(out) == ["Dropped by the stage-1 cap: none"]


def test_finish_needs_the_verdict_draft(env, capsys, monkeypatch):
    run = _ranked_run(capsys, monkeypatch, env)
    code, out, _ = _cmd(capsys, monkeypatch, "finish", run, stdin="  \n")
    assert code == 2 and "verdict draft" in out["error"]
    assert _state(env, run)["status"] == "ingested"


def test_finish_states_the_dropped_count(env, capsys, monkeypatch):
    _, s, _ = _start(capsys, monkeypatch, _decision(env))
    _edit_state(env, s["run"], labels=FIXED_LABELS, rankers=FIXED_RANKERS)
    _cmd(capsys, monkeypatch, "brief", s["run"])
    seven = "".join(_finding(i) for i in range(1, 8))
    _cmd(capsys, monkeypatch, "ingest", s["run"], stdin=_answers(overrides={"board-ceo": seven, "board-cpo": seven}))
    code, out, _ = _cmd(capsys, monkeypatch, "finish", s["run"], stdin="Verdict: validated\nDispositions: A.5 F1.\n")
    assert code == 0
    assert _finished_lines(out) == ["Dropped by the stage-1 cap: A 2, D 2 (4 findings, not ranked or checked)"]
