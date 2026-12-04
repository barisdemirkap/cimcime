import json

import pytest

from cimcime import remote
from cimcime.cli import _local_command
from cimcime.config import ConfigError

CONFIG = {
    "remote": {
        "farm-pi": {
            "description": "site gateway",
            "routes": ["pi-lan", "pi-vpn"],
            "services": ["local-server"],
            "actions": {"restart-server": "sudo -n systemctl restart local-server"},
        }
    }
}

HEALTHY = """@@now
1000000
@@boots
[{"index":0,"first_entry":999000000000,"last_entry":1000000000000}]
@@unclean
0
@@default_route
default via 192.168.1.1 dev eth0
@@internet
ok
@@dns
ok
@@time_synced
yes
@@wireless_ifaces
1
@@wifi_profiles
1
@@root_mount
rw,noatime
@@disk_used_pct
41%
@@failed_units
@@services
local-server=active
"""


class FakeSSH:
    """Stands in for the ssh runner: routes listed in `down` time out, everything else answers."""

    def __init__(self, down=(), probe=HEALTHY, rc=0, out="done\n"):
        self.down, self.probe, self.rc, self.out, self.calls = set(down), probe, rc, out, []

    def __call__(self, route, command, stdin=None):
        self.calls.append((route, command, stdin))
        if route in self.down:
            return 255, "ssh: connect to host timed out"
        if command == "true":
            return 0, ""
        if "@@boots" in command:
            return 0, self.probe
        return self.rc, self.out


def _device():
    return remote.load_devices(CONFIG)["farm-pi"]


def _levels(findings):
    return {f.check: f.level for f in findings}


def test_load_devices_reads_routes_services_and_actions():
    d = _device()
    assert d.routes == ("pi-lan", "pi-vpn") and d.services == ("local-server",)
    assert d.actions == {"restart-server": "sudo -n systemctl restart local-server"}
    assert remote.load_devices({}) == {}


@pytest.mark.parametrize("bad", [
    {"routes": []},  # nothing to connect to
    {"routes": ["-oProxyCommand=evil"]},  # would be read by ssh as an option
    {"routes": ["pi"], "services": ["a; rm -rf /"]},
    {"routes": ["pi"], "actions": {"-x": "true"}},
    {"routes": "pi"},
])
def test_load_devices_rejects_unsafe_or_empty_config(bad):
    with pytest.raises(ConfigError):
        remote.load_devices({"remote": {"x": bad}})


def test_pick_route_uses_the_first_route_that_answers():
    ssh = FakeSSH()
    assert remote.pick_route(_device(), ssh) == ("pi-lan", [])
    ssh = FakeSSH(down={"pi-lan"})
    route, failed = remote.pick_route(_device(), ssh)
    assert route == "pi-vpn" and failed[0][0] == "pi-lan"
    route, failed = remote.pick_route(_device(), FakeSSH(down={"pi-lan", "pi-vpn"}))
    assert route is None and len(failed) == 2


def test_doctor_healthy_device_has_no_warnings():
    route, findings = remote.doctor(_device(), FakeSSH())
    assert route == "pi-lan"
    assert set(_levels(findings).values()) == {"ok"}


def test_doctor_unreachable_device_is_one_failure_naming_every_route():
    route, findings = remote.doctor(_device(), FakeSSH(down={"pi-lan", "pi-vpn"}))
    assert route is None and [f.level for f in findings] == ["fail"]
    assert "pi-lan" in findings[0].detail and "pi-vpn" in findings[0].detail


def test_doctor_flags_fallback_route():
    _, findings = remote.doctor(_device(), FakeSSH(down={"pi-lan"}))
    assert _levels(findings)["route"] == "warn"


def test_doctor_flags_the_2026_12_04_power_cut_signature():
    # Unclean shutdown, a boot loop, a wireless interface with no saved Wi-Fi profile, no uplink,
    # clock not synced: what the gateway looked like after the farm power cut.
    boots = [{"index": -i, "first_entry": (1000000 - 600 * i) * 1000000, "last_entry": 0} for i in range(8)]
    probe = (HEALTHY.replace('[{"index":0,"first_entry":999000000000,"last_entry":1000000000000}]', json.dumps(boots))
             .replace("@@unclean\n0", "@@unclean\n2").replace("@@wifi_profiles\n1", "@@wifi_profiles\n0")
             .replace("default via 192.168.1.1 dev eth0\n", "").replace("@@internet\nok", "@@internet\nfail")
             .replace("@@dns\nok", "@@dns\nfail").replace("@@time_synced\nyes", "@@time_synced\nno"))
    lv = _levels(remote.doctor(_device(), FakeSSH(probe=probe))[1])
    assert lv["boots"] == "warn" and lv["shutdown"] == "warn" and lv["wifi-profile"] == "warn"
    assert lv["default-route"] == "fail" and lv["internet"] == "fail" and lv["dns"] == "fail"
    assert lv["clock"] == "warn"


def test_doctor_flags_disk_readonly_root_failed_units_and_dead_service():
    probe = (HEALTHY.replace("41%", "93%").replace("rw,noatime", "ro,noatime")
             .replace("@@failed_units\n", "@@failed_units\nfoo.service\n")
             .replace("local-server=active", "local-server=failed"))
    lv = _levels(remote.doctor(_device(), FakeSSH(probe=probe))[1])
    assert lv["disk"] == "warn" and lv["root-fs"] == "fail" and lv["failed-units"] == "warn"
    assert lv["service local-server"] == "fail"


def test_doctor_missing_sections_are_unknown_not_ok():
    # A probe that could not run a check (tool missing, no permission) must not read as healthy.
    lv = _levels(remote.doctor(_device(), FakeSSH(probe="@@now\n1000000\n"))[1])
    assert lv["internet"] == "unknown" and lv["boots"] == "unknown" and lv["service local-server"] == "unknown"


def test_probe_passes_services_as_arguments_not_into_the_script():
    ssh = FakeSSH()
    remote.doctor(_device(), ssh)
    command = ssh.calls[-1][1]
    assert command.endswith(" sh local-server")


def test_run_action_runs_the_configured_command_and_writes_the_audit_log(tmp_path):
    ssh, log = FakeSSH(), tmp_path / "audit.jsonl"
    rc, out = remote.run_action(_device(), "restart-server", ssh, log, now=5.0)
    assert (rc, out) == (0, "done\n")
    assert ssh.calls[-1][:2] == ("pi-lan", "sudo -n systemctl restart local-server")
    row = json.loads(log.read_text().strip())
    assert row == {"at": "1970-01-01T00:00:05Z", "device": "farm-pi", "route": "pi-lan", "kind": "action",
                   "what": "restart-server", "rc": 0}


def test_run_action_unknown_name_is_refused_and_lists_what_exists(tmp_path):
    with pytest.raises(remote.RemoteError, match="restart-server"):
        remote.run_action(_device(), "nope", FakeSSH(), tmp_path / "a.jsonl")


def test_unreachable_device_is_audited_as_a_failed_attempt(tmp_path):
    log = tmp_path / "a.jsonl"
    with pytest.raises(remote.RemoteError, match="unreachable"):
        remote.run_action(_device(), "restart-server", FakeSSH(down={"pi-lan", "pi-vpn"}), log)
    assert json.loads(log.read_text().strip())["rc"] is None


def test_exec_is_audited_with_the_command(tmp_path):
    ssh, log = FakeSSH(rc=3, out="boom"), tmp_path / "a.jsonl"
    assert remote.exec_command(_device(), "journalctl -n 5", ssh, log) == (3, "boom")
    row = json.loads(log.read_text().strip())
    assert row["kind"] == "exec" and row["what"] == "journalctl -n 5" and row["rc"] == 3


def test_wifi_add_sends_the_password_on_stdin_only(tmp_path):
    ssh, log = FakeSSH(), tmp_path / "a.jsonl"
    rc, _ = remote.wifi_add(_device(), "Farm WiFi", "s3cret-pass", ssh, log)
    route, command, stdin = ssh.calls[-1]
    assert rc == 0 and stdin == "s3cret-pass\n"
    assert "s3cret-pass" not in command and "'Farm WiFi'" in command
    assert "s3cret-pass" not in log.read_text() and json.loads(log.read_text().strip())["what"] == "Farm WiFi"


@pytest.mark.parametrize("ssid,password", [("", "longenough"), ("x" * 33, "longenough"), ("ok", "short"), ("a\nb", "longenough")])
def test_wifi_add_validates_before_connecting(tmp_path, ssid, password):
    ssh = FakeSSH()
    with pytest.raises(remote.RemoteError):
        remote.wifi_add(_device(), ssid, password, ssh, tmp_path / "a.jsonl")
    assert ssh.calls == []


def test_cli_list_and_doctor(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "cimcime.toml"
    cfg.write_text('[remote.farm-pi]\nroutes = ["pi-lan"]\nservices = ["local-server"]\n', encoding="utf-8")
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(remote, "ssh_run", FakeSSH())
    assert _local_command(["remote", "list"]) == 0
    assert "farm-pi" in capsys.readouterr().out
    assert _local_command(["remote", "doctor", "farm-pi"]) == 0
    out = capsys.readouterr().out
    assert "[ok  ] internet" in out and "via pi-lan" in out
    monkeypatch.setattr(remote, "ssh_run", FakeSSH(down={"pi-lan"}))
    assert _local_command(["remote", "doctor", "farm-pi"]) == 1
    assert _local_command(["remote", "doctor", "nope"]) == 2
