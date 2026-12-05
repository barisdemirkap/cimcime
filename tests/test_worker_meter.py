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


def test_cap_off_by_default_means_no_status(monkeypatch):
    assert wm.cap_status() is None


def test_cap_status_reached(monkeypatch, tmp_path):
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z")])})
    monkeypatch.setenv(wm.CAP_ENV, "116")
    assert wm.cap_status(NOW, tmp_path) == {"cap": 116, "used": 116, "reached": True}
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
    assert out["worker_cap"] == {"cap": 100, "used": 116, "reached": True}
    assert _local_command(["queue", "add", "edit job", "--source", "cimcime"]) == 0
    capsys.readouterr()
    assert _local_command(["model-select", "translation", "--verdict", "normal"]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "haiku"


def test_cli_model_select_cap_off_has_no_cap_field(capsys):
    assert _local_command(["model-select", "edit", "--verdict", "normal"]) == 0
    assert "worker_cap" not in json.loads(capsys.readouterr().out)


def test_cli_worker_meter(tmp_path, capsys):
    _project(tmp_path, {"agent-a": ("general-purpose", [_rec("x", "2026-12-05T02:00:00Z")])})
    assert _local_command(["worker-meter", "--dir", str(tmp_path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["days"]["2026-12-05"]["tokens"] == 116 and out["cap"] is None
    assert _local_command(["worker-meter", "--dir", str(tmp_path)]) == 0
    assert "general-purpose/claude-sonnet=116" in capsys.readouterr().out
