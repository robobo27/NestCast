from __future__ import annotations

from pathlib import Path

from nestcast.config import AppConfig, load_config
from nestcast.network import resolve_ipv4_for_subnet, resolve_target_url


def test_load_config_defaults_when_missing(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "does_not_exist.yaml")
    assert isinstance(cfg, AppConfig)
    assert cfg.server.port == 8765
    assert cfg.nest_hub.device_name == "Kitchen Display"
    assert cfg.target.base_url == "http://desktop.local"
    assert cfg.spotify.redirect_uri == "http://127.0.0.1:8765/api/spotify/callback"


def test_load_config_from_yaml(tmp_path: Path) -> None:
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text(
        """
server:
  port: 9000
nest_hub:
  device_name: "Counter Hub"
  known_hosts:
    - "192.0.2.20"
  quiet_hours:
    enabled: true
    start: "22:30"
    end: "06:00"
target:
  base_url: "http://desktop.local:3000"
  default_path: "/recipes"
  use_proxy: true
  proxy_port: 9001
""",
        encoding="utf-8",
    )
    cfg = load_config(yaml_path)
    assert cfg.server.port == 9000
    assert cfg.nest_hub.device_name == "Counter Hub"
    assert cfg.nest_hub.known_hosts == ["192.0.2.20"]
    assert cfg.nest_hub.quiet_hours.enabled is True
    assert cfg.target.default_path == "/recipes"
    assert cfg.target.use_proxy is True
    assert cfg.target.proxy_port == 9001


def test_resolve_ipv4_for_subnet_prefers_matching_lan_over_wsl(monkeypatch) -> None:
    fake_getaddrinfo = [
        (2, 1, 6, "", ("172.16.0.1", 0)),
        (2, 1, 6, "", ("172.17.0.1", 0)),
        (2, 1, 6, "", ("192.0.2.10", 0)),
        (2, 1, 6, "", ("127.0.0.1", 0)),
    ]
    monkeypatch.setattr("socket.getaddrinfo", lambda *args, **kwargs: fake_getaddrinfo)

    resolved = resolve_ipv4_for_subnet("desktop.local", peer_ip="192.0.2.55")
    assert resolved == "192.0.2.10"


def test_resolve_target_url_direct_and_proxy(monkeypatch) -> None:
    monkeypatch.setattr(
        "nestcast.network.resolve_ipv4_for_subnet",
        lambda hostname, peer_ip=None: "192.0.2.10",
    )
    direct = resolve_target_url(
        "http://desktop.local:3000",
        peer_ip="192.0.2.55",
        use_proxy=False,
    )
    assert direct == "http://192.0.2.10:3000"

    proxied = resolve_target_url(
        "http://desktop.local:3000",
        peer_ip="192.0.2.55",
        use_proxy=True,
        proxy_port=8766,
        server_host_ip="192.0.2.10",
    )
    assert proxied == "http://192.0.2.10:8766"


def test_load_config_reads_spotify_env_overrides(tmp_path: Path, monkeypatch) -> None:
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text("spotify:\n  client_id: ''\n", encoding="utf-8")
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "env-client-id-123")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "env-secret-456")

    cfg = load_config(yaml_path)
    assert cfg.spotify.client_id == "env-client-id-123"
    assert cfg.spotify.client_secret == "env-secret-456"
