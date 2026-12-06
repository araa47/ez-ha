"""Security unit tests for ez-ha add-on scripts, Ingress proxy, and HA CLI."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INGRESS_PROXY_PATH = (
    REPO_ROOT / "addon" / "rootfs" / "usr" / "local" / "bin" / "ingress-proxy.py"
)
SETUP_SCRIPT_PATH = (
    REPO_ROOT / "addon" / "rootfs" / "etc" / "cont-init.d" / "00-setup.sh"
)
VPN_SETUP_SCRIPT_PATH = (
    REPO_ROOT / "addon" / "rootfs" / "etc" / "cont-init.d" / "01-vpn-setup.sh"
)
HA_CLI_PATH = REPO_ROOT / "skills" / "ez-ha" / "scripts" / "ha.py"


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ingress_proxy: Any = _load_module("ingress_proxy", INGRESS_PROXY_PATH)
ha_cli: Any = _load_module("ha_cli", HA_CLI_PATH)


def test_ingress_proxy_default_allowlist_and_untrusted_bridge_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("INGRESS_ALLOWED_IPS", raising=False)
    allowed = ingress_proxy.get_allowed_ips()

    assert ingress_proxy.is_peer_allowed(("172.30.32.2", 51234), allowed)
    assert ingress_proxy.is_peer_allowed(("::ffff:172.30.32.2", 51234, 0, 0), allowed)
    assert ingress_proxy.is_peer_allowed(("127.0.0.1", 51234), allowed)
    assert ingress_proxy.is_peer_allowed(("::ffff:127.0.0.1", 51234, 0, 0), allowed)
    assert ingress_proxy.is_peer_allowed(("::1", 51234, 0, 0), allowed)

    assert not ingress_proxy.is_peer_allowed(("172.30.33.5", 51234), allowed)
    assert not ingress_proxy.is_peer_allowed(("172.30.32.3", 51234), allowed)
    assert not ingress_proxy.is_peer_allowed(("192.0.2.55", 51234), allowed)
    assert not ingress_proxy.is_peer_allowed(None, allowed)


@pytest.mark.asyncio
async def test_ingress_proxy_forwards_allowed_and_rejects_untrusted_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream_hits = 0

    async def handle_upstream(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        nonlocal upstream_hits
        upstream_hits += 1
        data = await reader.read(1024)
        writer.write(b"UPSTREAM:" + data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream = await asyncio.start_server(handle_upstream, "127.0.0.1", 0)
    upstream_port = upstream.sockets[0].getsockname()[1]

    proxy = await ingress_proxy.start_ingress_proxy(
        listen_host="127.0.0.1",
        listen_port=0,
        upstream_host="127.0.0.1",
        upstream_port=upstream_port,
    )
    proxy_port = proxy.sockets[0].getsockname()[1]

    try:
        # 1. Allowed via INGRESS_ALLOWED_IPS including 127.0.0.1
        monkeypatch.setenv("INGRESS_ALLOWED_IPS", "172.30.32.2,127.0.0.1")
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
        writer.write(b"ping-websocket-frame")
        await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
        resp = await asyncio.wait_for(reader.read(), timeout=5.0)
        writer.close()
        await writer.wait_closed()

        assert resp == b"UPSTREAM:ping-websocket-frame"
        assert upstream_hits == 1

        # 2. Rejected when INGRESS_ALLOWED_IPS only trusts HA Supervisor (172.30.32.2)
        monkeypatch.setenv("INGRESS_ALLOWED_IPS", "172.30.32.2")
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
        writer.write(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        await writer.drain()
        denied = await asyncio.wait_for(reader.read(), timeout=5.0)
        writer.close()
        await writer.wait_closed()

        assert denied.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream_hits == 1
    finally:
        proxy.close()
        await proxy.wait_closed()
        upstream.close()
        await upstream.wait_closed()


def _run_setup_script(
    tmp_path: Path,
    options: dict[str, Any],
    *,
    supervisor_token: str = "sup-default-token",
) -> tuple[subprocess.CompletedProcess[str], Path]:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    root_dir = tmp_path / "root"
    env_file = tmp_path / "etc" / "profile.d" / "ha-env.sh"
    data_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    root_dir.mkdir(parents=True, exist_ok=True)

    options_file = data_dir / "options.json"
    options_file.write_text(json.dumps(options), encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "EZ_HA_DATA_DIR": str(data_dir),
            "EZ_HA_CONFIG_DIR": str(config_dir),
            "EZ_HA_ROOT_DIR": str(root_dir),
            "EZ_HA_ENV_FILE": str(env_file),
            "EZ_HA_OPTIONS_FILE": str(options_file),
            "EZ_HA_PASSWD_FILE": str(tmp_path / "nonexistent-passwd"),
            "SUPERVISOR_TOKEN": supervisor_token,
        }
    )
    proc = subprocess.run(
        ["bash", str(SETUP_SCRIPT_PATH)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc, env_file


def test_setup_script_shell_quotes_tricky_passwords_and_locks_mode(
    tmp_path: Path,
) -> None:
    pwned_marker = tmp_path / "pwned_marker"
    tricky_pass = f"a\"b$c;id`touch {pwned_marker}`#'\\"
    tricky_api_key = 'sk-ant-"$HOME";id`uname`#\'\\'
    tricky_token = "tok\"$(id)`id`#'\\"

    proc, env_file = _run_setup_script(
        tmp_path,
        {
            "anthropic_api_key": tricky_api_key,
            "ha_username": 'ha"user$1',
            "ha_password": tricky_pass,
        },
        supervisor_token=tricky_token,
    )
    assert proc.returncode == 0, proc.stderr
    assert not pwned_marker.exists()

    mode = stat.S_IMODE(env_file.stat().st_mode)
    assert mode == 0o600

    shells = ["bash"]
    if shutil.which("zsh"):
        shells.append("zsh")

    for shell in shells:
        dump = subprocess.check_output(
            [
                shell,
                "-c",
                (
                    'source "$1" && python3 -c '
                    "'import json, os; print(json.dumps({"
                    '"pass": os.environ["HA_BROWSER_PASS"], '
                    '"user": os.environ["HA_BROWSER_USER"], '
                    '"key": os.environ["ANTHROPIC_API_KEY"], '
                    '"tok": os.environ["SUPERVISOR_TOKEN"]'
                    "}))'"
                ),
                "_",
                str(env_file),
            ],
            text=True,
        )
        parsed = json.loads(dump)
        assert parsed["pass"] == tricky_pass
        assert parsed["user"] == 'ha"user$1'
        assert parsed["key"] == tricky_api_key
        assert parsed["tok"] == tricky_token
        assert not pwned_marker.exists()


def test_setup_script_migrates_ssh_key_from_config_to_data_and_validates_port(
    tmp_path: Path,
) -> None:
    legacy_ssh = tmp_path / "config" / ".ssh"
    legacy_ssh.mkdir(parents=True)
    (legacy_ssh / "id_ed25519").write_text("PRIVATE-KEY-DATA\n", encoding="utf-8")
    (legacy_ssh / "id_ed25519.pub").write_text(
        "ssh-ed25519 AAAATEST ez-ha-addon\n",
        encoding="utf-8",
    )

    proc, env_file = _run_setup_script(
        tmp_path,
        {
            "ssh_host": "192.0.2.10",
            "ssh_port": 2222,
            "ssh_username": "root",
        },
    )
    assert proc.returncode == 0, proc.stderr

    data_ssh = tmp_path / "data" / ".ssh"
    assert (data_ssh / "id_ed25519").read_text(encoding="utf-8") == "PRIVATE-KEY-DATA\n"
    assert stat.S_IMODE((data_ssh / "id_ed25519").stat().st_mode) == 0o600
    assert stat.S_IMODE((data_ssh / "id_ed25519.pub").stat().st_mode) == 0o644
    assert stat.S_IMODE(data_ssh.stat().st_mode) == 0o700
    assert not legacy_ssh.exists()

    env_contents = env_file.read_text(encoding="utf-8")
    assert "StrictHostKeyChecking=accept-new" in env_contents
    assert "StrictHostKeyChecking=no" not in env_contents
    assert f"{data_ssh}/id_ed25519" in env_contents
    assert f"{data_ssh}/known_hosts" in env_contents

    # Non-numeric ssh_port must be rejected cleanly
    bad_dir = tmp_path / "bad_port"
    proc_bad, bad_env_file = _run_setup_script(
        bad_dir,
        {
            "ssh_host": "192.0.2.10",
            "ssh_port": "22; id",
            "ssh_username": "root",
        },
    )
    assert proc_bad.returncode == 0
    assert "Invalid ssh_port" in proc_bad.stderr
    assert "alias ssh-ha=" not in bad_env_file.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "malicious_config",
    [
        "../secrets.yaml",
        "../../etc/passwd",
        "subdir/vpn.ovpn",
        "..",
    ],
)
def test_vpn_setup_rejects_path_traversal(
    tmp_path: Path,
    malicious_config: str,
) -> None:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    vpn_dir = config_dir / "expressvpn"
    run_dir = tmp_path / "run" / "openvpn"
    data_dir.mkdir(parents=True)
    vpn_dir.mkdir(parents=True)
    (config_dir / "secrets.yaml").write_text("secret: topsecret\n", encoding="utf-8")
    (vpn_dir / "valid.ovpn").write_text(
        "client\nremote 192.0.2.1 1194\n", encoding="utf-8"
    )

    options_file = data_dir / "options.json"
    options_file.write_text(
        json.dumps(
            {
                "expressvpn_enabled": True,
                "expressvpn_username": "vpnuser",
                "expressvpn_password": "vpnpass",
                "expressvpn_config": malicious_config,
            }
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.update(
        {
            "EZ_HA_DATA_DIR": str(data_dir),
            "EZ_HA_CONFIG_DIR": str(config_dir),
            "EZ_HA_RUN_OPENVPN_DIR": str(run_dir),
            "EZ_HA_OPTIONS_FILE": str(options_file),
            "EZ_HA_SKIP_TUN_SETUP": "1",
        }
    )
    proc = subprocess.run(
        ["bash", str(VPN_SETUP_SCRIPT_PATH)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "Invalid" in proc.stderr
    assert not (run_dir / "config_path").exists()
    assert not (run_dir / "auth.txt").exists()


def test_vpn_setup_rejects_symlink_escape_and_accepts_valid_ovpn(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    vpn_dir = config_dir / "expressvpn"
    run_dir = tmp_path / "run" / "openvpn"
    data_dir.mkdir(parents=True)
    vpn_dir.mkdir(parents=True)

    secret_file = config_dir / "secrets.yaml"
    secret_file.write_text("secret: value\n", encoding="utf-8")
    (vpn_dir / "escape.ovpn").symlink_to(secret_file)
    valid_ovpn = vpn_dir / "usa.ovpn"
    valid_ovpn.write_text("client\nremote 192.0.2.1 1194\n", encoding="utf-8")

    options_file = data_dir / "options.json"
    tricky_vpn_pass = "v\"p$n;`id`#'\\"

    def run_vpn(cfg_name: str) -> subprocess.CompletedProcess[str]:
        options_file.write_text(
            json.dumps(
                {
                    "expressvpn_enabled": True,
                    "expressvpn_username": "vpnuser",
                    "expressvpn_password": tricky_vpn_pass,
                    "expressvpn_config": cfg_name,
                }
            ),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update(
            {
                "EZ_HA_DATA_DIR": str(data_dir),
                "EZ_HA_CONFIG_DIR": str(config_dir),
                "EZ_HA_RUN_OPENVPN_DIR": str(run_dir),
                "EZ_HA_OPTIONS_FILE": str(options_file),
                "EZ_HA_SKIP_TUN_SETUP": "1",
            }
        )
        return subprocess.run(
            ["bash", str(VPN_SETUP_SCRIPT_PATH)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    escaped = run_vpn("escape.ovpn")
    assert escaped.returncode != 0
    assert "escapes" in escaped.stderr
    assert not (run_dir / "config_path").exists()

    ok = run_vpn("usa.ovpn")
    assert ok.returncode == 0, ok.stderr
    assert (run_dir / "config_path").read_text(encoding="utf-8").strip() == str(
        valid_ovpn.resolve()
    )
    assert stat.S_IMODE((run_dir / "auth.txt").stat().st_mode) == 0o600
    assert (run_dir / "auth.txt").read_text(
        encoding="utf-8"
    ) == f"vpnuser\n{tricky_vpn_pass}\n"


def test_ha_cli_areas_escapes_template_ids(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_load_config() -> tuple[str, str]:
        return ("http://ha.example:8123", "test-token")

    def fake_rest(
        base_url: str,
        token: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        raw: bool = False,
    ) -> Any:
        calls.append((method, path, payload))
        if len(calls) == 1:
            return "kid's_room\nevil') }}{{ 7*7 }}\n"
        return "kid's_room|Kid's Room\nevil') }}{{ 7*7 }}|Safe Area\n"

    monkeypatch.setattr(ha_cli, "load_config", fake_load_config)
    monkeypatch.setattr(ha_cli, "_rest", fake_rest)

    ha_cli.areas()
    captured = capsys.readouterr()

    assert len(calls) == 2
    second_payload = calls[1][2]
    assert second_payload is not None
    template_str = second_payload["template"]
    assert f"area_name({json.dumps('kid\'s_room')})" in template_str
    assert f"area_name({json.dumps('evil\') }}{{ 7*7 }}')})" in template_str
    assert "area_name('kid's_room')" not in template_str

    parsed = json.loads(captured.out)
    assert parsed == [
        {"id": "kid's_room", "name": "Kid's Room"},
        {"id": "evil') }}{{ 7*7 }}", "name": "Safe Area"},
    ]


def test_ha_cli_history_url_encodes_entity_id(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    requested_paths: list[str] = []

    def fake_load_config() -> tuple[str, str]:
        return ("http://ha.example:8123", "test-token")

    def fake_rest(
        base_url: str,
        token: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        raw: bool = False,
    ) -> Any:
        requested_paths.append(path)
        return [[{"state": "on", "last_changed": "2026-01-01T00:00:00+00:00"}]]

    monkeypatch.setattr(ha_cli, "load_config", fake_load_config)
    monkeypatch.setattr(ha_cli, "_rest", fake_rest)

    ha_cli.history("light.living_room&inject=1/../secret#frag", count=5, hours=1)
    captured = capsys.readouterr()

    assert len(requested_paths) == 1
    assert (
        "filter_entity_id=light.living_room%26inject%3D1%2F..%2Fsecret%23frag&minimal_response&no_attributes"
        in requested_paths[0]
    )
    assert json.loads(captured.out) == [
        {"state": "on", "changed": "2026-01-01T00:00:00+00:00"}
    ]
