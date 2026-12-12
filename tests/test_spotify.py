from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from nestcast.spotify import SpotifyClient, SpotifyError


def test_pkce_auth_url_uses_127_0_0_1_and_s256(tmp_path: Path) -> None:
    client = SpotifyClient(
        client_id="test-client-id",
        redirect_uri="http://127.0.0.1:8765/api/spotify/callback",
        token_path=tmp_path / "tokens.json",
    )
    url = client.create_auth_url()
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.spotify.com"
    assert qs["client_id"] == ["test-client-id"]
    assert qs["redirect_uri"] == ["http://127.0.0.1:8765/api/spotify/callback"]
    assert qs["code_challenge_method"] == ["S256"]
    assert len(qs["code_challenge"][0]) >= 43
    assert qs["state"][0] in client._pending_verifiers


@pytest.mark.asyncio
async def test_exchange_code_and_token_persistence(tmp_path: Path) -> None:
    token_path = tmp_path / "data" / "tokens.json"

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://accounts.spotify.com/api/token"
        return httpx.Response(
            200,
            json={
                "access_token": "acc-123",
                "refresh_token": "ref-456",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": "user-read-playback-state",
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = SpotifyClient(
            client_id="cid",
            redirect_uri="http://127.0.0.1:8765/api/spotify/callback",
            token_path=token_path,
            http_client=http_client,
        )
        auth_url = client.create_auth_url()
        state = parse_qs(urlparse(auth_url).query)["state"][0]
        tokens = await client.exchange_code("code-xyz", state)
        assert tokens["access_token"] == "acc-123"
        assert tokens["refresh_token"] == "ref-456"
        assert token_path.exists()
        saved = json.loads(token_path.read_text(encoding="utf-8"))
        assert saved["refresh_token"] == "ref-456"


@pytest.mark.asyncio
async def test_playback_204_and_error_mapping(tmp_path: Path) -> None:
    token_path = tmp_path / "tokens.json"
    token_path.write_text(
        json.dumps(
            {
                "access_token": "valid-token",
                "refresh_token": "ref-1",
                "expires_at": int(time.time()) + 3600,
            }
        ),
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/player":
            return httpx.Response(204)
        if request.url.path == "/v1/me/player/play":
            return httpx.Response(
                404,
                json={"error": {"status": 404, "reason": "NO_ACTIVE_DEVICE", "message": "No active device"}},
            )
        if request.url.path == "/v1/me/player/pause":
            return httpx.Response(
                403,
                json={"error": {"status": 403, "reason": "PREMIUM_REQUIRED", "message": "Premium required"}},
            )
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = SpotifyClient(
            client_id="cid",
            redirect_uri="http://127.0.0.1:8765/api/spotify/callback",
            token_path=token_path,
            http_client=http_client,
        )
        state = await client.get_playback_state()
        assert state["is_playing"] is False
        assert state["item"] is None

        with pytest.raises(SpotifyError) as exc_404:
            await client.play()
        assert exc_404.value.code == "NO_ACTIVE_DEVICE"

        with pytest.raises(SpotifyError) as exc_403:
            await client.pause()
        assert exc_403.value.code == "PREMIUM_REQUIRED"
