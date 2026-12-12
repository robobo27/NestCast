"""FastAPI backend serving the NestCast shell, setup page, and Spotify/Cast APIs."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .cast_speakers import CastSpeakerManager, CastWakeError
from .config import AppConfig
from .network import get_local_ip_for_peer, resolve_target_url
from .spotify import SpotifyClient, SpotifyError
from .supervisor import CastSupervisor

logger = logging.getLogger("uvicorn.error")

STATIC_DIR = Path(__file__).resolve().parent / "static"


class PlayRequest(BaseModel):
    device_id: str | None = None
    cast_name: str | None = None
    context_uri: str | None = None
    uris: list[str] | None = None


class DeviceActionRequest(BaseModel):
    device_id: str | None = None


class SeekRequest(BaseModel):
    position_ms: int
    device_id: str | None = None


class VolumeRequest(BaseModel):
    volume_percent: int
    device_id: str | None = None


class TransferRequest(BaseModel):
    device_id: str | None = None
    cast_name: str | None = None
    play: bool = True


def _raise_spotify_http(exc: SpotifyError) -> None:
    message = exc.message
    if exc.code == "NO_ACTIVE_DEVICE":
        message = (
            "No active Spotify device yet. Say \"Hey Google, play Spotify on your speaker\" "
            "(or tap a speaker in the Spotify app once) to wake it, then tap an awake device below."
        )
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": message},
    )


def create_app(
    config: AppConfig,
    *,
    enable_supervisor: bool = True,
    spotify_client: SpotifyClient | None = None,
    supervisor: CastSupervisor | None = None,
    cast_speakers: CastSpeakerManager | None = None,
) -> FastAPI:
    sup = supervisor or CastSupervisor(config)
    cs = cast_speakers or CastSpeakerManager(config)
    sp = spotify_client or SpotifyClient(
        client_id=config.spotify.client_id,
        client_secret=config.spotify.client_secret,
        redirect_uri=config.spotify.redirect_uri,
        token_path=config.spotify.token_path,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_supervisor:
            sup.start()
        try:
            yield
        finally:
            if enable_supervisor:
                sup.stop()

    app = FastAPI(title="NestCast", lifespan=lifespan)
    app.state.config = config
    app.state.supervisor = sup
    app.state.spotify = sp

    @app.middleware("http")
    async def no_cache_shell_assets(request: Request, call_next):
        response = await call_next(request)
        if request.url.path in {"/", "/setup"} or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "shell.html")

    @app.get("/setup", include_in_schema=False)
    async def setup_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "setup.html")

    @app.get("/hub", include_in_schema=False)
    async def hub_passthrough() -> HTMLResponse:
        peer_ip = sup.peer_ip
        server_host_ip = config.server.public_host or get_local_ip_for_peer(peer_ip)
        hub_target = resolve_target_url(
            config.target.hub_url,
            peer_ip=peer_ip,
            use_proxy=False,
            server_host_ip=server_host_ip,
        )
        async with httpx.AsyncClient(follow_redirects=True, timeout=10.0) as client:
            resp = await client.get(f"{hub_target}/")
        html = resp.text
        upstream_port = urlparse(config.target.base_url).port
        if config.target.use_proxy and upstream_port:
            proxy_port = str(config.target.proxy_port)
            html = html.replace(f'data-port="{upstream_port}"', f'data-port="{proxy_port}"')
            html = html.replace(f"data-port='{upstream_port}'", f"data-port='{proxy_port}'")
        return HTMLResponse(
            content=html,
            status_code=resp.status_code,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/client-config")
    async def client_config() -> dict[str, Any]:
        peer_ip = sup.peer_ip
        server_host_ip = config.server.public_host or get_local_ip_for_peer(peer_ip)
        target_url = resolve_target_url(
            config.target.base_url,
            peer_ip=peer_ip,
            use_proxy=config.target.use_proxy,
            proxy_port=config.target.proxy_port,
            server_host_ip=server_host_ip,
        )
        bookmarks_payload: list[dict[str, Any]] = []
        for bm in config.target.bookmarks:
            item = bm.model_dump()
            if bm.url and not bm.url.startswith("/"):
                item["url"] = resolve_target_url(
                    bm.url,
                    peer_ip=peer_ip,
                    use_proxy=False,
                    server_host_ip=server_host_ip,
                )
            bookmarks_payload.append(item)

        return {
            "target_url": target_url,
            "default_path": config.target.default_path,
            "bookmarks": bookmarks_payload,
            "sleeping": sup.is_sleeping,
            "keepalive": config.keepalive.model_dump(),
            "spotify": {
                "configured": sp.is_configured,
                "authenticated": sp.is_authenticated,
                "poll_interval_seconds": config.spotify.poll_interval_seconds,
            },
        }

    @app.post("/api/heartbeat")
    async def heartbeat() -> dict[str, bool]:
        sup.record_heartbeat()
        return {"ok": True}

    @app.post("/api/debug-log")
    async def debug_log(payload: dict[str, Any] = Body(...)) -> dict[str, bool]:
        logger.info("CLIENT_DEBUG: %s", payload)
        return {"ok": True}

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return {
            "supervisor_enabled": enable_supervisor,
            "nest_hub": sup.get_status(),
            "spotify": {
                "configured": sp.is_configured,
                "authenticated": sp.is_authenticated,
            },
        }

    @app.post("/api/cast/start")
    async def cast_start() -> dict[str, bool]:
        ok = sup.cast_now()
        return {"ok": ok}

    @app.post("/api/cast/stop")
    async def cast_stop() -> dict[str, bool]:
        ok = sup.stop_cast()
        return {"ok": ok}

    @app.post("/api/cast/pause")
    async def cast_pause() -> dict[str, bool]:
        sup.set_paused(True)
        return {"ok": True, "paused": True}

    @app.post("/api/cast/resume")
    async def cast_resume() -> dict[str, bool]:
        sup.set_paused(False)
        return {"ok": True, "paused": False}

    @app.post("/api/sleep")
    async def sleep_display() -> dict[str, bool]:
        sup.set_sleeping(True)
        return {"ok": True, "sleeping": True}

    @app.post("/api/wake")
    async def wake_display() -> dict[str, bool]:
        sup.set_sleeping(False)
        return {"ok": True, "sleeping": False}

    # --- Spotify Endpoints ---
    @app.get("/api/spotify/status")
    async def spotify_status() -> dict[str, Any]:
        return {
            "configured": sp.is_configured,
            "authenticated": sp.is_authenticated,
            "has_streaming_scope": sp.has_streaming_scope,
            "redirect_uri": sp.redirect_uri,
        }

    @app.get("/api/spotify/auth-url")
    async def spotify_auth_url() -> dict[str, str]:
        try:
            return {"url": sp.create_auth_url()}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.get("/api/spotify/callback")
    async def spotify_callback(
        code: str | None = Query(default=None),
        state: str | None = Query(default=None),
        error: str | None = Query(default=None),
    ) -> RedirectResponse:
        if error:
            raise HTTPException(status_code=400, detail=f"Spotify OAuth error: {error}")
        if not code or not state:
            raise HTTPException(status_code=400, detail="Missing code or state parameter")
        try:
            await sp.exchange_code(code, state)
        except SpotifyError as exc:
            _raise_spotify_http(exc)
        return RedirectResponse(url="/setup?spotify=connected", status_code=302)

    @app.post("/api/spotify/disconnect")
    async def spotify_disconnect() -> dict[str, bool]:
        sp.disconnect()
        return {"ok": True}

    @app.get("/api/spotify/playback")
    async def spotify_playback() -> dict[str, Any]:
        try:
            return await sp.get_playback_state()
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    async def _resolve_or_wake_device(
        device_id: str | None, cast_name: str | None
    ) -> str | None:
        if device_id:
            return device_id
        if not cast_name:
            return None

        target_lower = cast_name.strip().lower()
        existing = await sp.get_devices()
        for dev in existing:
            if str(dev.get("name", "")).strip().lower() == target_lower and dev.get("id"):
                return str(dev["id"])

        raise HTTPException(
            status_code=409,
            detail={
                "code": "CAST_SPEAKER_ASLEEP",
                "message": (
                    f"'{cast_name}' is asleep and not visible to Spotify's API yet. "
                    f"Say \"Hey Google, play Spotify on {cast_name}\" or pick it once in the Spotify app to wake it."
                ),
            },
        )

    @app.get("/api/spotify/devices")
    async def spotify_devices(refresh: bool = False) -> dict[str, Any]:
        try:
            sp_devices = await sp.get_devices()
        except SpotifyError as exc:
            _raise_spotify_http(exc)

        try:
            speakers = await asyncio.to_thread(cs.list_speakers, force_refresh=refresh)
        except Exception as exc:
            logger.warning("Cast speaker discovery failed: %s", exc)
            speakers = []

        merged: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        speaker_meta = {s["name"].strip().lower(): s for s in speakers}

        for dev in sp_devices:
            name_key = str(dev.get("name", "")).strip().lower()
            seen_names.add(name_key)
            meta = speaker_meta.get(name_key)
            entry = dict(dev)
            entry["is_cast"] = meta is not None
            entry["is_group"] = bool(meta["is_group"]) if meta else False
            entry["needs_wake"] = False
            entry["cast_name"] = meta["name"] if meta else dev.get("name")
            merged.append(entry)

        for spk in speakers:
            name_key = spk["name"].strip().lower()
            if name_key in seen_names:
                continue
            merged.append(
                {
                    "id": None,
                    "name": spk["name"],
                    "cast_name": spk["name"],
                    "type": "CastGroup" if spk["is_group"] else "CastAudio",
                    "model": spk.get("model"),
                    "is_active": False,
                    "is_cast": True,
                    "is_group": spk["is_group"],
                    "needs_wake": True,
                }
            )

        return {"devices": merged}

    @app.get("/api/spotify/playlists")
    async def spotify_playlists(limit: int = 20) -> dict[str, Any]:
        try:
            return {"playlists": await sp.get_playlists(limit=limit)}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/play")
    async def spotify_play(body: PlayRequest | None = None) -> dict[str, Any]:
        req = body or PlayRequest()
        try:
            resolved_id = await _resolve_or_wake_device(req.device_id, req.cast_name)
            await sp.play(
                device_id=resolved_id,
                context_uri=req.context_uri,
                uris=req.uris,
            )
            return {"ok": True, "device_id": resolved_id}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/pause")
    async def spotify_pause(body: DeviceActionRequest | None = None) -> dict[str, bool]:
        req = body or DeviceActionRequest()
        try:
            await sp.pause(device_id=req.device_id)
            return {"ok": True}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/next")
    async def spotify_next(body: DeviceActionRequest | None = None) -> dict[str, bool]:
        req = body or DeviceActionRequest()
        try:
            await sp.next_track(device_id=req.device_id)
            return {"ok": True}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/previous")
    async def spotify_previous(body: DeviceActionRequest | None = None) -> dict[str, bool]:
        req = body or DeviceActionRequest()
        try:
            await sp.previous_track(device_id=req.device_id)
            return {"ok": True}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/seek")
    async def spotify_seek(body: SeekRequest) -> dict[str, bool]:
        try:
            await sp.seek(body.position_ms, device_id=body.device_id)
            return {"ok": True}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/volume")
    async def spotify_volume(body: VolumeRequest) -> dict[str, bool]:
        try:
            await sp.set_volume(body.volume_percent, device_id=body.device_id)
            return {"ok": True}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    @app.post("/api/spotify/transfer")
    async def spotify_transfer(body: TransferRequest) -> dict[str, Any]:
        try:
            resolved_id = await _resolve_or_wake_device(body.device_id, body.cast_name)
            if not resolved_id:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "MISSING_DEVICE", "message": "Provide device_id or cast_name."},
                )
            await sp.transfer_playback(resolved_id, play=body.play)
            return {"ok": True, "device_id": resolved_id}
        except SpotifyError as exc:
            _raise_spotify_http(exc)

    return app
