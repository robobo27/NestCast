"""Discover Google Cast speakers/groups and wake them for Spotify Connect."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import pychromecast
from pychromecast.controllers import BaseController

from .config import AppConfig

APP_SPOTIFY = "CC32E753"
SPOTIFY_CAST_NAMESPACE = "urn:x-cast:com.spotify.chromecast.secure.v1"

logger = logging.getLogger("uvicorn.error")


class CastWakeError(Exception):
    """Raised when launching or authenticating Spotify on a Cast speaker fails."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class SpotifyCastController(BaseController):
    """Cast controller speaking urn:x-cast:com.spotify.chromecast.secure.v1."""

    def __init__(self) -> None:
        super().__init__(SPOTIFY_CAST_NAMESPACE, APP_SPOTIFY)
        self._launch_event = threading.Event()
        self._info_event = threading.Event()
        self._user_event = threading.Event()
        self.info_payload: dict[str, Any] = {}
        self.user_response: dict[str, Any] = {}
        self.user_error: dict[str, Any] = {}

    def receive_message(self, _message: Any, data: dict[str, Any]) -> bool:
        msg_type = data.get("type")
        payload = data.get("payload") or {}
        if msg_type == "getInfoResponse":
            self.info_payload = payload
            self._info_event.set()
            return True
        if msg_type == "addUserResponse":
            self.user_response = payload
            self._user_event.set()
            return True
        if msg_type == "addUserError":
            self.user_error = payload
            self._user_event.set()
            return True
        return False

    def wake_with_token(
        self,
        access_token: str,
        *,
        is_group: bool = False,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        """Launch CC32E753, query getInfo, and link the user's access token."""
        self._launch_event.clear()
        self._info_event.clear()
        self._user_event.clear()
        self.info_payload = {}
        self.user_response = {}
        self.user_error = {}

        self.launch(callback_function=lambda *_args: self._launch_event.set())
        if not self._launch_event.wait(timeout=timeout):
            raise CastWakeError(504, "Timed out launching Spotify on the Cast speaker.")

        self.send_message(
            {
                "type": "getInfo",
                "payload": {
                    "remoteName": "NestCast",
                    "deviceID": str(self._cast_uuid()) if hasattr(self, "_cast_uuid") else "",
                    "deviceAPI_isGroup": is_group,
                },
            }
        )
        if not self._info_event.wait(timeout=timeout):
            raise CastWakeError(504, "Timed out waiting for Spotify getInfoResponse from speaker.")

        self.send_message(
            {
                "type": "addUser",
                "payload": {
                    "blob": access_token,
                    "tokenType": "accesstoken",
                },
            }
        )
        if not self._user_event.wait(timeout=timeout):
            raise CastWakeError(
                504,
                "Timed out waiting for Spotify login acknowledgement from speaker.",
            )

        if self.user_error:
            err_str = self.user_error.get("statusString") or "ERROR-LOGIN-FAILED"
            err_code = self.user_error.get("status")
            raise CastWakeError(
                409,
                f"Speaker rejected Spotify login ({err_code}: {err_str}). "
                "Re-authorize at /setup to grant streaming access, or start Spotify on this speaker once from the Spotify app.",
            )

        return self.info_payload


class CastSpeakerManager:
    """Discovers Google Cast speakers & groups and wakes them for Spotify Connect."""

    def __init__(self, config: AppConfig, cache_ttl_seconds: int = 60) -> None:
        self.config = config
        self.cache_ttl_seconds = cache_ttl_seconds
        self._lock = threading.Lock()
        self._cached_at: float = 0.0
        self._cached_speakers: list[dict[str, Any]] = []

    def list_speakers(
        self,
        *,
        include_display: bool = False,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            if (
                not force_refresh
                and self._cached_speakers
                and (now - self._cached_at) < self.cache_ttl_seconds
            ):
                speakers = list(self._cached_speakers)
            else:
                speakers = None

        if speakers is None:
            known = self.config.nest_hub.known_hosts or None
            casts, browser = pychromecast.get_chromecasts(timeout=5, known_hosts=known)
            try:
                discovered: list[dict[str, Any]] = []
                for cast in casts:
                    info = cast.cast_info
                    discovered.append(
                        {
                            "name": info.friendly_name,
                            "model": info.model_name,
                            "host": info.host,
                            "port": info.port,
                            "cast_type": info.cast_type,
                            "is_group": info.cast_type == "group",
                        }
                    )
                discovered.sort(key=lambda s: (s["is_group"], s["name"].lower()))
                with self._lock:
                    self._cached_speakers = discovered
                    self._cached_at = time.monotonic()
                speakers = list(discovered)
            finally:
                pychromecast.discovery.stop_discovery(browser)

        display_name = self.config.nest_hub.device_name.strip().lower()
        if include_display:
            return speakers
        return [s for s in speakers if s["name"].strip().lower() != display_name]

    def wake_speaker(self, name: str, access_token: str) -> str | None:
        """Launch Spotify on a Cast speaker or speaker group and return its deviceID."""
        known = self.config.nest_hub.known_hosts or None
        casts, browser = pychromecast.get_listed_chromecasts(
            friendly_names=[name],
            discovery_timeout=6,
            known_hosts=known,
        )
        cast = casts[0] if casts else None
        try:
            if cast is None:
                raise CastWakeError(404, f"Google speaker '{name}' was not found on the network.")

            cast.wait(timeout=8)
            ctrl = SpotifyCastController()
            cast.register_handler(ctrl)
            is_group = cast.cast_info.cast_type == "group"
            info = ctrl.wake_with_token(access_token, is_group=is_group)
            device_id = info.get("deviceID")
            logger.info("Woke Spotify on Cast target '%s' (deviceID=%s)", name, device_id)
            return str(device_id) if device_id else None
        finally:
            if cast is not None:
                try:
                    cast.disconnect(timeout=3)
                except Exception:
                    pass
            try:
                pychromecast.discovery.stop_discovery(browser)
            except Exception:
                pass
