from cimcime import config, service


def test_memory_settings_loads_config_once(monkeypatch) -> None:
    calls = []

    def fake():
        calls.append(1)
        return {"memory": {"mode": "compact", "hard_tokens": 200000}}

    monkeypatch.delenv(config.MEMORY_MODE_ENV_VAR, raising=False)
    monkeypatch.setattr(config, "load_config", fake)
    assert service.memory_settings() == ("compact", 200000)
    assert len(calls) == 1
