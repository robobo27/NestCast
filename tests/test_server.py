from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient

from nestcast.config import AppConfig, BookmarkConfig
from nestcast.proxy import create_proxy_app, strip_frame_blocking_csp
from nestcast.server import create_app
from nestcast.spotify import SpotifyClient


class _FakeSupervisor:
    def __init__(self) -> None:
        self.peer_ip = "192.0.2.55"
        self.paused = False
        self.sleeping = False
        self.heartbeats = 0
        self.cast_calls = 0
        self.stop_calls = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def record_heartbeat(self) -> None:
        self.heartbeats += 1

    def set_paused(self, paused: bool) -> None:
        self.paused = paused

    @property
    def is_sleeping(self) -> bool:
        return self.sleeping

    def set_sleeping(self, sleeping: bool) -> None:
        self.sleeping = sleeping

    def cast_now(self) -> bool:
        self.cast_calls += 1
        return True

    def stop_cast(self) -> bool:
        self.stop_calls += 1
        return True

    def get_status(self) -> dict:
        return {
            "device_name": "Kitchen Display",
            "enabled": True,
            "connected": True,
            "paused": self.paused,
            "peer_ip": self.peer_ip,
            "app_id": "84912283",
            "app_display_name": "DashCast",
            "is_idle_screen": False,
            "heartbeat_age_seconds": 5.0,
            "shell_url": "http://192.0.2.10:8765/",
            "last_error": None,
        }


class _FakeCastSpeakers:
    def __init__(self) -> None:
        self.woken: list[str] = []

    def list_speakers(
        self, *, include_display: bool = False, force_refresh: bool = False
    ) -> list[dict]:
        _ = (include_display, force_refresh)
        return [
            {
                "name": "Living Room Speaker",
                "model": "Nest Audio",
                "host": "192.0.2.30",
                "port": 8009,
                "cast_type": "audio",
                "is_group": False,
            },
            {
                "name": "Living Room Group",
                "model": "Google Cast Group",
                "host": "192.0.2.40",
                "port": 32166,
                "cast_type": "group",
                "is_group": True,
            },
        ]

    def wake_speaker(self, name: str, access_token: str) -> str | None:
        _ = access_token
        self.woken.append(name)
        return "cast-id-123"


def test_server_routes_and_cast_controls(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "nestcast.network.resolve_ipv4_for_subnet",
        lambda hostname, peer_ip=None: "192.0.2.10",
    )
    monkeypatch.setattr(
        "nestcast.server.get_local_ip_for_peer",
        lambda peer_ip=None: "192.0.2.10",
    )

    cfg = AppConfig()
    cfg.spotify.client_id = "cid"
    cfg.spotify.token_path = str(tmp_path / "tokens.json")
    cfg.target.bookmarks = [
        BookmarkConfig(label="Recipes", path="/"),
        BookmarkConfig(label="Home Hub", url="http://desktop.local/"),
    ]

    token_file = Path(cfg.spotify.token_path)
    token_file.write_text(
        json.dumps(
            {
                "access_token": "tok",
                "refresh_token": "ref",
                "expires_at": int(time.time()) + 3600,
            }
        ),
        encoding="utf-8",
    )

    def sp_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/player":
            return httpx.Response(
                200,
                json={
                    "is_playing": True,
                    "progress_ms": 12000,
                    "item": {
                        "name": "Cooking Track",
                        "duration_ms": 180000,
                        "artists": [{"name": "Artist One"}],
                        "album": {"images": [{"url": "https://example.com/art.jpg"}]},
                    },
                    "device": {"id": "dev-1", "name": "Desk PC", "volume_percent": 65, "is_active": True},
                },
            )
        if request.url.path == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": [{"id": "dev-1", "name": "Desk PC", "is_active": True}]})
        if request.url.path == "/v1/me/playlists":
            return httpx.Response(200, json={"items": [{"name": "Dinner Mix", "uri": "spotify:playlist:1"}]})
        return httpx.Response(204)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(sp_handler))
    sp = SpotifyClient(
        client_id=cfg.spotify.client_id,
        redirect_uri=cfg.spotify.redirect_uri,
        token_path=cfg.spotify.token_path,
        http_client=http_client,
    )
    sup = _FakeSupervisor()
    cs = _FakeCastSpeakers()
    app = create_app(
        cfg,
        enable_supervisor=False,
        spotify_client=sp,
        supervisor=sup,  # type: ignore[arg-type]
        cast_speakers=cs,  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert r_root.headers.get("cache-control") == "no-store"
        assert client.get("/setup").status_code == 200
        assert client.post("/api/debug-log", json={"event": "test"}).json() == {"ok": True}

        cc = client.get("/api/client-config")
        assert cc.status_code == 200
        cc_json = cc.json()
        assert cc_json["target_url"] == "http://192.0.2.10"
        assert cc_json["bookmarks"][1]["url"] == "http://192.0.2.10"
        assert cc_json["sleeping"] is False
        assert cc_json["spotify"]["authenticated"] is True

        assert client.post("/api/sleep").json() == {"ok": True, "sleeping": True}
        assert sup.is_sleeping is True
        assert client.get("/api/client-config").json()["sleeping"] is True
        assert client.post("/api/wake").json() == {"ok": True, "sleeping": False}
        assert sup.is_sleeping is False

        assert client.post("/api/heartbeat").json() == {"ok": True}
        assert sup.heartbeats == 1

        assert client.post("/api/cast/start").json() == {"ok": True}
        assert sup.cast_calls == 1
        assert client.post("/api/cast/pause").json()["paused"] is True
        assert sup.paused is True
        assert client.post("/api/cast/resume").json()["paused"] is False
        assert sup.paused is False

        pb = client.get("/api/spotify/playback")
        assert pb.status_code == 200
        assert pb.json()["item"]["name"] == "Cooking Track"
        assert client.post("/api/spotify/pause").status_code == 200
        assert client.post("/api/spotify/play", json={}).status_code == 200
        assert client.post("/api/spotify/next").status_code == 200
        assert client.post("/api/spotify/volume", json={"volume_percent": 40}).status_code == 200


def test_proxy_strips_frame_blocking_headers(monkeypatch) -> None:
    cleaned = strip_frame_blocking_csp("default-src 'self'; frame-ancestors 'none'; img-src *")
    assert "frame-ancestors" not in cleaned
    assert "default-src 'self'" in cleaned
    assert "img-src *" in cleaned

    upstream = FastAPI()

    @upstream.get("/recipes")
    def recipes() -> Response:
        resp = JSONResponse({"ok": True})
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'self'"
        return resp

    transport = httpx.ASGITransport(app=upstream)
    orig_async_client = httpx.AsyncClient

    class _PatchedClient(orig_async_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("nestcast.proxy.httpx.AsyncClient", _PatchedClient)

    proxy_app = create_proxy_app("http://desktop.local")
    with TestClient(proxy_app) as client:
        r = client.get("/recipes")
        assert r.status_code == 200
        assert r.json() == {"ok": True}
        assert "x-frame-options" not in {k.lower() for k in r.headers.keys()}
        assert "frame-ancestors" not in r.headers.get("content-security-policy", "").lower()


def test_hub_passthrough_rewrites_proxied_port_and_keeps_relative_bookmark(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "nestcast.network.resolve_ipv4_for_subnet",
        lambda hostname, peer_ip=None: "192.0.2.10",
    )
    monkeypatch.setattr(
        "nestcast.server.get_local_ip_for_peer",
        lambda peer_ip=None: "192.0.2.10",
    )

    upstream = FastAPI()

    @upstream.get("/")
    def hub_root() -> Response:
        return Response(
            content=(
                '<a class="card" data-port="3080" href="#">Rooms</a>'
                '<a class="card" data-port="3090" href="#">Recipes</a>'
            ),
            media_type="text/html",
        )

    transport = httpx.ASGITransport(app=upstream)
    orig_async_client = httpx.AsyncClient

    class _PatchedClient(orig_async_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("nestcast.server.httpx.AsyncClient", _PatchedClient)

    cfg = AppConfig()
    cfg.target.base_url = "http://desktop.local:3090"
    cfg.target.use_proxy = True
    cfg.target.proxy_port = 8766
    cfg.target.bookmarks = [
        BookmarkConfig(label="Recipes", path="/"),
        BookmarkConfig(label="Home Hub", url="/hub"),
    ]
    cfg.spotify.token_path = str(tmp_path / "tokens.json")

    sup = _FakeSupervisor()
    app = create_app(cfg, enable_supervisor=False, supervisor=sup)  # type: ignore[arg-type]
    with TestClient(app) as client:
        cc = client.get("/api/client-config").json()
        assert cc["bookmarks"][1]["url"] == "/hub"

        hub_resp = client.get("/hub")
        assert hub_resp.status_code == 200
        assert 'data-port="8766"' in hub_resp.text
        assert 'data-port="3090"' not in hub_resp.text
        assert 'data-port="3080"' in hub_resp.text


def test_unified_cast_devices_and_wake_on_transfer(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.spotify.client_id = "cid"
    cfg.spotify.token_path = str(tmp_path / "tokens.json")
    Path(cfg.spotify.token_path).write_text(
        json.dumps(
            {
                "access_token": "tok",
                "refresh_token": "ref",
                "scope": "streaming user-modify-playback-state",
                "expires_at": int(time.time()) + 3600,
            }
        ),
        encoding="utf-8",
    )

    cs = _FakeCastSpeakers()
    active_devices: list[dict] = []

    def sp_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": active_devices})
        if request.url.path == "/v1/me/player":
            return httpx.Response(204)
        if request.url.path == "/v1/me/player/play":
            return httpx.Response(204)
        return httpx.Response(204)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(sp_handler))
    sp = SpotifyClient(
        client_id=cfg.spotify.client_id,
        redirect_uri=cfg.spotify.redirect_uri,
        token_path=cfg.spotify.token_path,
        http_client=http_client,
    )
    app = create_app(
        cfg,
        enable_supervisor=False,
        spotify_client=sp,
        supervisor=_FakeSupervisor(),  # type: ignore[arg-type]
        cast_speakers=cs,  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        st = client.get("/api/spotify/status").json()
        assert st["has_streaming_scope"] is True

        devs = client.get("/api/spotify/devices").json()["devices"]
        names = [d["name"] for d in devs]
        assert "Living Room Speaker" in names
        assert "Living Room Group" in names
        grp = next(d for d in devs if d["name"] == "Living Room Group")
        assert grp["is_group"] is True
        assert grp["needs_wake"] is True

        # Asleep Cast speaker returns clear 409 instruction instead of error 202
        asleep_resp = client.post(
            "/api/spotify/transfer",
            json={"cast_name": "Living Room Group", "play": True},
        )
        assert asleep_resp.status_code == 409
        assert asleep_resp.json()["detail"]["code"] == "CAST_SPEAKER_ASLEEP"

        # Once awake in Spotify Connect, transfer & play resolve it by name
        active_devices.append(
            {
                "id": "cast-id-123",
                "name": "Living Room Group",
                "type": "Speaker",
                "is_active": False,
            }
        )
        tr = client.post(
            "/api/spotify/transfer",
            json={"cast_name": "Living Room Group", "play": True},
        )
        assert tr.status_code == 200
        assert tr.json()["device_id"] == "cast-id-123"

        pl = client.post(
            "/api/spotify/play",
            json={"cast_name": "Living Room Group", "context_uri": "spotify:playlist:1"},
        )
        assert pl.status_code == 200
        assert pl.json()["device_id"] == "cast-id-123"
