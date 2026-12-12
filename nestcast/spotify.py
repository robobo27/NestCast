"""Spotify Web API client with OAuth 2.0 PKCE and persistent token storage."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

SPOTIFY_SCOPES = " ".join(
    [
        "streaming",
        "user-read-playback-state",
        "user-modify-playback-state",
        "user-read-currently-playing",
        "playlist-read-private",
        "playlist-read-collaborative",
        "user-library-read",
    ]
)


class SpotifyError(Exception):
    """Structured error raised by SpotifyClient."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _generate_code_verifier() -> str:
    return secrets.token_urlsafe(64)[:96]


def _generate_code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class SpotifyClient:
    """Async Spotify Web API client using PKCE OAuth and persisted refresh tokens."""

    def __init__(
        self,
        client_id: str,
        redirect_uri: str,
        token_path: str | Path,
        client_secret: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.redirect_uri = redirect_uri.strip()
        self.token_path = Path(token_path)
        self._external_client = http_client
        self._pending_verifiers: dict[str, str] = {}
        self._tokens: dict[str, Any] = self._load_tokens()

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id)

    @property
    def is_authenticated(self) -> bool:
        return bool(self._tokens.get("refresh_token") or self._tokens.get("access_token"))

    @property
    def has_streaming_scope(self) -> bool:
        scopes = str(self._tokens.get("scope", "")).split()
        return "streaming" in scopes

    def _load_tokens(self) -> dict[str, Any]:
        if not self.token_path.exists():
            return {}
        try:
            data = json.loads(self.token_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_tokens(self, tokens: dict[str, Any]) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.token_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(tokens, indent=2), encoding="utf-8")
        tmp_path.replace(self.token_path)
        self._tokens = tokens

    def disconnect(self) -> None:
        self._tokens = {}
        if self.token_path.exists():
            self.token_path.unlink()

    def create_auth_url(self) -> str:
        if not self.is_configured:
            raise SpotifyError(
                400,
                "NOT_CONFIGURED",
                "Spotify client_id is not set in config.yaml.",
            )
        state = secrets.token_urlsafe(24)
        verifier = _generate_code_verifier()
        challenge = _generate_code_challenge(verifier)
        self._pending_verifiers[state] = verifier

        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "state": state,
            "scope": SPOTIFY_SCOPES,
            "show_dialog": "false",
        }
        return f"{SPOTIFY_AUTH_URL}?{urlencode(params)}"

    async def _post_token(self, data: dict[str, str]) -> dict[str, Any]:
        async def _send(client: httpx.AsyncClient) -> httpx.Response:
            return await client.post(
                SPOTIFY_TOKEN_URL,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=15.0,
            )

        if self._external_client is not None:
            resp = await _send(self._external_client)
        else:
            async with httpx.AsyncClient() as client:
                resp = await _send(client)

        if resp.status_code >= 400:
            raise SpotifyError(
                resp.status_code,
                "TOKEN_ERROR",
                f"Spotify token request failed: {resp.text}",
            )

        payload = resp.json()
        now = int(time.time())
        merged = {
            "access_token": payload["access_token"],
            "token_type": payload.get("token_type", "Bearer"),
            "scope": payload.get("scope", self._tokens.get("scope", "")),
            "expires_at": now + int(payload.get("expires_in", 3600)),
            "refresh_token": payload.get("refresh_token")
            or self._tokens.get("refresh_token", ""),
        }
        self._save_tokens(merged)
        return merged

    async def exchange_code(self, code: str, state: str) -> dict[str, Any]:
        verifier = self._pending_verifiers.pop(state, None)
        if not verifier:
            raise SpotifyError(
                400,
                "INVALID_STATE",
                "Invalid or expired OAuth state parameter.",
            )
        form = {
            "client_id": self.client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
        }
        if self.client_secret:
            form["client_secret"] = self.client_secret
        return await self._post_token(form)

    async def refresh_access_token(self) -> str:
        refresh_token = self._tokens.get("refresh_token")
        if not refresh_token:
            raise SpotifyError(
                401,
                "NOT_AUTHENTICATED",
                "Spotify is not linked yet. Authorize from /setup.",
            )
        form = {
            "client_id": self.client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        if self.client_secret:
            form["client_secret"] = self.client_secret
        tokens = await self._post_token(form)
        return str(tokens["access_token"])

    async def get_valid_access_token(self) -> str:
        if not self.is_configured:
            raise SpotifyError(
                400,
                "NOT_CONFIGURED",
                "Spotify client_id is not configured.",
            )
        access_token = self._tokens.get("access_token")
        expires_at = int(self._tokens.get("expires_at", 0))
        if access_token and time.time() < (expires_at - 60):
            return str(access_token)
        return await self.refresh_access_token()

    async def _api_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        retry_on_401: bool = True,
    ) -> dict[str, Any] | None:
        token = await self.get_valid_access_token()
        url = f"{SPOTIFY_API_BASE}{path}"

        async def _send(client: httpx.AsyncClient, bearer: str) -> httpx.Response:
            return await client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers={"Authorization": f"Bearer {bearer}"},
                timeout=15.0,
            )

        if self._external_client is not None:
            resp = await _send(self._external_client, token)
            if resp.status_code == 401 and retry_on_401 and self._tokens.get("refresh_token"):
                token = await self.refresh_access_token()
                resp = await _send(self._external_client, token)
        else:
            async with httpx.AsyncClient() as client:
                resp = await _send(client, token)
                if resp.status_code == 401 and retry_on_401 and self._tokens.get("refresh_token"):
                    token = await self.refresh_access_token()
                    resp = await _send(client, token)

        if resp.status_code == 204 or not resp.content:
            return None

        if resp.status_code >= 400:
            code = "SPOTIFY_API_ERROR"
            message = resp.text
            try:
                err_obj = resp.json().get("error", {})
                reason = err_obj.get("reason", "")
                message = err_obj.get("message", message)
                if reason == "NO_ACTIVE_DEVICE" or resp.status_code == 404:
                    code = "NO_ACTIVE_DEVICE"
                elif reason == "PREMIUM_REQUIRED" or resp.status_code == 403:
                    code = "PREMIUM_REQUIRED"
                elif resp.status_code == 401:
                    code = "NOT_AUTHENTICATED"
            except ValueError:
                pass
            raise SpotifyError(resp.status_code, code, message)

        try:
            return resp.json()
        except ValueError:
            return None

    async def get_playback_state(self) -> dict[str, Any]:
        data = await self._api_request("GET", "/me/player")
        if data is None:
            return {"is_playing": False, "item": None, "device": None, "progress_ms": 0}
        return data

    async def get_devices(self) -> list[dict[str, Any]]:
        data = await self._api_request("GET", "/me/player/devices")
        if not data:
            return []
        return list(data.get("devices", []))

    async def get_playlists(self, limit: int = 20) -> list[dict[str, Any]]:
        data = await self._api_request("GET", "/me/playlists", params={"limit": limit})
        if not data:
            return []
        return list(data.get("items", []))

    async def play(
        self,
        *,
        device_id: str | None = None,
        context_uri: str | None = None,
        uris: list[str] | None = None,
    ) -> None:
        params = {"device_id": device_id} if device_id else None
        body: dict[str, Any] = {}
        if context_uri:
            body["context_uri"] = context_uri
        if uris:
            body["uris"] = uris
        await self._api_request(
            "PUT",
            "/me/player/play",
            params=params,
            json_body=body or None,
        )

    async def pause(self, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        await self._api_request("PUT", "/me/player/pause", params=params)

    async def next_track(self, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        await self._api_request("POST", "/me/player/next", params=params)

    async def previous_track(self, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        await self._api_request("POST", "/me/player/previous", params=params)

    async def seek(self, position_ms: int, device_id: str | None = None) -> None:
        params: dict[str, Any] = {"position_ms": max(0, int(position_ms))}
        if device_id:
            params["device_id"] = device_id
        await self._api_request("PUT", "/me/player/seek", params=params)

    async def set_volume(self, volume_percent: int, device_id: str | None = None) -> None:
        clamped = max(0, min(100, int(volume_percent)))
        params: dict[str, Any] = {"volume_percent": clamped}
        if device_id:
            params["device_id"] = device_id
        await self._api_request("PUT", "/me/player/volume", params=params)

    async def transfer_playback(self, device_id: str, play: bool = True) -> None:
        await self._api_request(
            "PUT",
            "/me/player",
            json_body={"device_ids": [device_id], "play": play},
        )
