import json
from datetime import datetime, timezone

import pytest

from cimcime import worker_meter as wm
from cimcime.cli import _local_command
from cimcime.model_selector import WORKER_CAP_REASON, select_model

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc).timestamp()


def _rec(mid, ts, model="claude-sonnet", usage=(1, 10, 100, 5)):
    u = dict(zip(wm.TOKEN_FIELDS, usage))
    return json.dumps({"type": "assistant", "timestamp": ts, "uuid": mid + ts,
                       "message": {"id": mid, "model": model, "content": [], "usage": u}})


def _project(root, agents):
    """agents: {name: (agentType or None, [records])}; plus one main transcript."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "s.jsonl").write_text(_rec("main1", "2026-12-05T01:00:00Z", usage=(5, 5, 5, 5)))
    sub = root / "s" / "subagents"
    sub.mkdir(parents=True)
    for name, (atype, recs) in agents.items():
        (sub / f"{name}.jsonl").write_text("\n".join(recs) + "\n")
        if atype:
            (sub / f"{name}.meta.json").write_text(json.dumps({"agentType": atype}))
    return root


def test_daily_by_agent_and_model_counts_only_subagents(tmp_path):
    _project(tmp_path, {
        "agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z"),
                                        _rec("x", "2026-12-05T02:00:01Z"),  # same call, 2nd block: once
                                        _rec("y", "2026-12-04T23:00:00Z", "claude-opus")]),
        "agent-b": (None, [_rec("z", "2026-12-05T03:00:00Z", usage=(0, 0, 0, 4)), "not json"]),
    })
    rep = wm.daily(wm.load_calls(wm.project_files(tmp_path)))
    assert rep["2026-12-05"] == {"tokens": 120, "calls": 2,
                                 "by": {"general-purpose/claude-sonnet": 116, "unknown/claude-sonnet": 4}}
    assert rep["2026-12-04"]["by"] == {"general-purpose/claude-opus": 116}
    assert "2026-12-04" not in wm.daily(wm.load_calls(wm.project_files(tmp_path)), since="2026-12-05")


def test_tokens_today_uses_utc_day(tmp_path):
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z"),
                                                        _rec("y", "2026-12-04T23:59:59Z")])})
    assert wm.tokens_today(tmp_path, NOW) == 116


@pytest.mark.parametrize("raw,expected", [("0", (None, None)), ("", (None, None)), ("5000", (5000, None))])
def test_cap_setting_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv(wm.CAP_ENV, raw)
    assert wm.cap_setting() == expected


def test_invalid_cap_is_off_and_reported(monkeypatch):
    monkeypatch.setenv(wm.CAP_ENV, "lots")
    cap, err = wm.cap_setting()
    assert cap is None and "invalid" in err


def test_cap_from_toml(monkeypatch, tmp_path):
    monkeypatch.delenv(wm.CAP_ENV)
    cfg = tmp_path / "cimcime.toml"
    cfg.write_text("[workers]\ndaily_token_cap = 1000\n")
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    assert wm.cap_setting() == (1000, None)


def _no_config(monkeypatch, tmp_path):
    """The real default: no env var, no cimcime.toml anywhere the loader looks (cwd, $CIMCIME_CONFIG, user dir)."""
    monkeypatch.delenv(wm.CAP_ENV, raising=False)
    monkeypatch.delenv("CIMCIME_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    monkeypatch.chdir(tmp_path)
    from cimcime.config import config_paths

    assert not any(p.is_file() for p in config_paths())


def test_cap_off_by_default_means_no_status(monkeypatch, tmp_path):
    """F10: the default really is read from (absent) config, not short-circuited by the env override."""
    _no_config(monkeypatch, tmp_path)
    assert wm.cap_setting() == (None, None) and wm.cap_status() is None


def test_cap_off_when_toml_has_no_workers_section(monkeypatch, tmp_path):
    _no_config(monkeypatch, tmp_path)
    (tmp_path / "cimcime.toml").write_text('[other]\nx = 1\n')
    assert wm.cap_status() is None


@pytest.mark.parametrize("value", ["true", "false", "1.5", "1000.0", "-3", '"5M"', '"abc"', "[1]"])
def test_toml_cap_must_be_a_positive_integer(monkeypatch, tmp_path, value):
    """F6: true/false/float/negative/garbage are off with a warning, never a cap of 1."""
    _no_config(monkeypatch, tmp_path)
    (tmp_path / "cimcime.toml").write_text(f"[workers]\ndaily_token_cap = {value}\n")
    cap, err = wm.cap_setting()
    assert cap is None and "invalid worker daily cap" in err


@pytest.mark.parametrize("raw", ["1.5", "-3", "true", "1e6", " 12x"])
def test_env_cap_must_be_a_positive_integer(monkeypatch, raw):
    monkeypatch.setenv(wm.CAP_ENV, raw)
    cap, err = wm.cap_setting()
    assert cap is None and "invalid" in err


def test_cli_invalid_cap_warns_on_stderr_and_blocks_nothing(monkeypatch, tmp_path, capsys):
    _no_config(monkeypatch, tmp_path)
    (tmp_path / "cimcime.toml").write_text("[workers]\ndaily_token_cap = true\n")
    assert _local_command(["model-select", "edit", "--complexity", "high", "--verdict", "normal"]) == 0
    captured = capsys.readouterr()
    assert "warning: invalid worker daily cap True" in captured.err
    assert not json.loads(captured.out)["refused"]


def test_cap_status_reached(monkeypatch, tmp_path):
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z")])})
    monkeypatch.setenv(wm.CAP_ENV, "116")
    assert wm.cap_status(NOW, tmp_path) == {"cap": 116, "used": 116, "reached": True,
                                            "resets_at": "2026-12-06T00:00:00Z", "resets_at_epoch": int(NOW) + 12 * 3600}
    monkeypatch.setenv(wm.CAP_ENV, "117")
    assert wm.cap_status(NOW, tmp_path)["reached"] is False


# -- selector ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["edit", "tests", "planning", "review", "security", "decision", "architecture"])
@pytest.mark.parametrize("complexity", ["low", "high"])
def test_cap_refuses_dev_kinds(kind, complexity):
    s = select_model(kind, complexity, "low", "normal", worker_cap_reached=True)
    assert s.refused and s.model is None and s.reason.startswith(WORKER_CAP_REASON) and "queue it" in s.reason


@pytest.mark.parametrize("kind", ["translation", "lookup", "formatting", "pinned:opus", "pinned:haiku"])
def test_cap_keeps_small_and_pinned_kinds(kind):
    assert select_model(kind, "low", "low", "normal", worker_cap_reached=True) == select_model(kind, "low", "low", "normal")


def test_cap_off_changes_nothing():
    assert select_model("edit", "high", "low", "normal", worker_cap_reached=False) == select_model("edit", "high", "low", "normal")


def test_cap_does_not_mask_usage_refusal():
    s = select_model("edit", "high", "low", "stop_dev", worker_cap_reached=True)
    assert s.refused and "stop_dev" in s.reason


def test_unknown_kind_still_raises_with_cap():
    with pytest.raises(ValueError):
        select_model("nope", "low", "low", "normal", worker_cap_reached=True)


# -- CLI -----------------------------------------------------------------------------------------------

def test_cli_model_select_capped_worker_is_refused_then_queued(monkeypatch, tmp_path, capsys):
    """WP4 acceptance: a capped worker is refused, and the refusal is what the 'refused -> queue it' rule acts on."""
    root = _project(tmp_path / "t", {"agent-a": ("general-purpose", [_rec("x", datetime.now(timezone.utc).isoformat())])})
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(root))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv(wm.CAP_ENV, "100")
    assert _local_command(["model-select", "edit", "--complexity", "high", "--verdict", "normal"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["refused"] and out["reason"].startswith("worker-daily-cap")
    cap = out["worker_cap"]
    assert {k: cap[k] for k in ("cap", "used", "reached")} == {"cap": 100, "used": 116, "reached": True}
    midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() + 86400
    assert out["resets_at_epoch"] == cap["resets_at_epoch"] == int(midnight)
    assert out["resets_at"] == cap["resets_at"] == datetime.fromtimestamp(midnight, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert _local_command(["queue", "add", "edit job", "--source", "cimcime", "--not-before", out["resets_at"]]) == 0
    assert json.loads(capsys.readouterr().out)["not_before"] == out["resets_at_epoch"]
    assert _local_command(["model-select", "translation", "--verdict", "normal"]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "haiku"


def test_cli_model_select_cap_off_has_no_cap_field(monkeypatch, tmp_path, capsys):
    _no_config(monkeypatch, tmp_path)
    assert _local_command(["model-select", "edit", "--verdict", "normal"]) == 0
    assert "worker_cap" not in json.loads(capsys.readouterr().out)


def test_cli_worker_meter(tmp_path, capsys):
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z")])})
    assert _local_command(["worker-meter", "--dir", str(tmp_path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["days"]["2026-12-05"]["tokens"] == 116 and out["cap"] is None
    assert _local_command(["worker-meter", "--dir", str(tmp_path)]) == 0
    assert "general-purpose/claude-sonnet=116" in capsys.readouterr().out


# -- malformed transcripts (F4) ------------------------------------------------------------------------

def _bad_project(root):
    _project(root, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z")]),
                    "agent-b": ("general-purpose", [_rec("y", "2026-12-05T02:00:00Z"),
                                                    json.dumps({"type": "assistant", "timestamp": "2026-12-05T02:00:00Z",
                                                                "message": {"id": "z", "usage": {"input_tokens": "abc"}}})])})
    sub = root / "s" / "subagents"
    (sub / "agent-c.jsonl").write_bytes(_rec("w", "2026-12-05T02:00:00Z").encode() + b"\n" + b'{"type": "assistant", "x": "\xe2\x82')
    return root


def test_load_calls_skips_and_counts_malformed_input(tmp_path):
    root = _bad_project(tmp_path)
    skipped = {}
    calls = wm.load_calls(wm.project_files(root, subagents_only=True), skipped)
    assert sorted(c["tokens"]["input_tokens"] for c in calls) == [1, 1, 1]  # x, y, w; z skipped
    assert skipped["records"] >= 2  # the non-numeric usage record and the truncated line


def test_cap_status_reports_skipped_lines(tmp_path, monkeypatch):
    root = _bad_project(tmp_path)
    monkeypatch.setenv(wm.CAP_ENV, "1000")
    st = wm.cap_status(NOW, root)
    assert st["used"] == 348 and st["reached"] is False and st["skipped"]["records"] >= 2


@pytest.mark.parametrize("kind", ["translation", "pinned:opus", "edit"])
def test_cli_model_select_survives_malformed_transcripts(monkeypatch, tmp_path, capsys, kind):
    """F4: a truncated UTF-8 file and a non-numeric usage field never crash model-select."""
    _bad_project(tmp_path / "t")
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path / "t"))
    monkeypatch.setenv(wm.CAP_ENV, "1000000")
    assert _local_command(["model-select", kind, "--verdict", "normal"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model"] and not out["refused"]


def test_meter_failure_means_cap_unknown_not_refused(monkeypatch, tmp_path, capsys):
    """F4: if metering fails entirely while the cap is on, nothing is refused and there is no traceback."""
    def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(wm, "tokens_today", boom)
    monkeypatch.setenv(wm.CAP_ENV, "1")
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path))
    st = wm.cap_status(NOW, tmp_path)
    assert st["reached"] is None and st["used"] is None and "cap unknown" in st["error"]
    for kind in ("translation", "pinned:haiku", "edit"):
        assert _local_command(["model-select", kind, "--verdict", "normal"]) == 0
        captured = capsys.readouterr()
        assert not json.loads(captured.out)["refused"] and "cap unknown" in captured.err


# -- WP4 review round 2: N1 (deep nesting), N2 (unenforced cap leaves a trace) -------------------------

def test_deeply_nested_line_is_skipped_not_meter_off(monkeypatch, tmp_path, capsys):
    """N1: one deeply nested line never turns the meter off; the cap still refuses. Whether json gives up on it
    is the interpreter's business: 100,000 levels raise RecursionError up to 3.14 and parse on 3.15, where the
    record simply has no usage to count."""
    deep = '{"type":"assistant","x":' + "[" * 100_000 + "]" * 100_000 + "}"
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z"), deep])})
    monkeypatch.setenv(wm.CAP_ENV, "116")
    st = wm.cap_status(NOW, tmp_path)
    assert st["used"] == 116 and st["reached"] is True
    assert "error" not in st


def test_line_past_the_parser_limit_is_counted_as_skipped(monkeypatch, tmp_path):
    """N1: the RecursionError itself, on every Python."""
    real = json.loads

    def loads(text, *a, **k):
        if "too-deep" in text:
            raise RecursionError("maximum recursion depth exceeded")
        return real(text, *a, **k)

    deep = '{"type":"assistant","x":"too-deep"}'
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z"), deep])})
    monkeypatch.setenv(wm.CAP_ENV, "116")
    monkeypatch.setattr(wm.json, "loads", loads)
    st = wm.cap_status(NOW, tmp_path)
    assert st["used"] == 116 and st["reached"] is True and st["skipped"]["records"] == 1
    assert "error" not in st


def test_unreadable_transcript_file_warns(monkeypatch, tmp_path, capsys):
    """N2: a transcript file the meter cannot open is counted and surfaced as a warning."""
    root = _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z")]),
                               "agent-b": ("general-purpose", [_rec("y", "2026-12-05T02:00:00Z")])})
    real_open = type(root).open

    def flaky_open(self, *a, **k):
        if self.name == "agent-b.jsonl":
            raise PermissionError("denied")
        return real_open(self, *a, **k)

    monkeypatch.setattr(type(root), "open", flaky_open)
    monkeypatch.setenv(wm.CAP_ENV, "1000")
    st = wm.cap_status(NOW, root)
    assert st["skipped"]["files"] == 1 and "1 transcript file(s)" in st["warning"]
    assert wm.cap_warnings(st) == [f"warning: {st['warning']}"]
    assert "undercounted" in wm.cap_line(st)


def test_cap_line_states():
    assert wm.cap_line(None) == "worker daily cap: off"
    assert wm.cap_line({"cap": None, "error": "invalid worker daily cap True"}).startswith(
        "worker daily cap: off (invalid worker daily cap True")
    unknown = {"cap": 1000, "used": None, "reached": None, "error": "worker meter failed (X): cap unknown"}
    assert "used unknown (worker meter failed" in wm.cap_line(unknown)
    ok = {"cap": 1000, "used": 116, "reached": False, "resets_at": "2026-12-06T00:00:00Z", "resets_at_epoch": 0}
    assert wm.cap_line(ok) == "worker daily cap: 116 / 1,000 tokens today (ok, resets 2026-12-06T00:00:00Z)"
    assert "(REACHED" in wm.cap_line({**ok, "used": 1000, "reached": True})
    assert wm.cap_warnings(None) == [] and wm.cap_warnings(ok) == []


def test_status_snapshot_shows_cap_line(monkeypatch, tmp_path):
    _no_config(monkeypatch, tmp_path)
    from cimcime import monitor

    assert "worker daily cap: off" in monitor.snapshot(workdir=tmp_path).splitlines()
    monkeypatch.setattr(wm, "cap_status", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert "worker daily cap: unknown (RuntimeError)" in monitor.snapshot(workdir=tmp_path)
