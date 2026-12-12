"""Media-aware Google Nest Hub Cast supervisor built on pychromecast."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, time as dt_time
from enum import Enum
from typing import Any

import pychromecast
from pychromecast.config import APP_BACKDROP, APP_DASHCAST
from pychromecast.controllers.dashcast import DashCastController
from pychromecast.controllers.receiver import CastStatus, CastStatusListener

from .config import AppConfig
from .network import get_local_ip_for_peer

logger = logging.getLogger("uvicorn.error")


class CastAction(str, Enum):
    NOOP = "noop"
    WAIT_GRACE = "wait_grace"
    CAST = "cast"


def is_in_quiet_hours(now_dt: datetime, start_str: str, end_str: str) -> bool:
    """Return True if now_dt falls within start..end (supports overnight windows)."""
    start_parts = [int(p) for p in start_str.split(":", 1)]
    end_parts = [int(p) for p in end_str.split(":", 1)]
    start_t = dt_time(start_parts[0], start_parts[1])
    end_t = dt_time(end_parts[0], end_parts[1])
    current = now_dt.time()

    if start_t <= end_t:
        return start_t <= current < end_t
    return current >= start_t or current < end_t


def evaluate_cast_action(
    *,
    enabled: bool,
    paused: bool,
    in_quiet_hours: bool,
    is_idle_screen: bool,
    app_id: str | None,
    app_display_name: str | None,
    dashcast_app_id: str = APP_DASHCAST,
    backdrop_app_id: str = APP_BACKDROP,
    seconds_since_heartbeat: float | None,
    heartbeat_timeout_seconds: int,
    seconds_since_last_cast: float | None = None,
    idle_since: float | None,
    resume_delay_seconds: int,
    now: float,
) -> CastAction:
    """Pure decision logic determining whether to cast, wait, or yield."""
    if not enabled or paused or in_quiet_hours:
        return CastAction.NOOP

    # DashCast is currently running on the Nest Hub
    if app_id == dashcast_app_id:
        # Give a newly launched cast time to boot and send its first heartbeat
        if (
            seconds_since_last_cast is not None
            and seconds_since_last_cast < heartbeat_timeout_seconds
        ):
            if seconds_since_heartbeat is None or seconds_since_heartbeat <= heartbeat_timeout_seconds:
                return CastAction.NOOP

        if seconds_since_heartbeat is not None and seconds_since_heartbeat > heartbeat_timeout_seconds:
            return CastAction.CAST

        if seconds_since_heartbeat is None and (
            seconds_since_last_cast is None or seconds_since_last_cast >= heartbeat_timeout_seconds
        ):
            return CastAction.CAST

        return CastAction.NOOP

    # Any other active app (Spotify, YouTube, timers, Assistant UI, etc.) -> yield!
    # Check app_id explicitly before is_idle_screen because Nest Hub Max has no HDMI
    # input (is_active_input is False), which causes pychromecast's cast.is_idle to
    # report True even when Spotify/YouTube/etc. is actively running.
    if app_id not in (None, "", backdrop_app_id):
        _ = app_display_name  # kept explicit for readability / logging
        return CastAction.NOOP

    # Nest Hub is idle / showing Backdrop / no app running
    if is_idle_screen or app_id in (None, "", backdrop_app_id):
        if idle_since is None:
            return CastAction.WAIT_GRACE
        if (now - idle_since) >= resume_delay_seconds:
            return CastAction.CAST
        return CastAction.WAIT_GRACE

    return CastAction.NOOP


class _SupervisorStatusListener(CastStatusListener):
    def __init__(self, supervisor: CastSupervisor) -> None:
        self._supervisor = supervisor

    def new_cast_status(self, status: CastStatus) -> None:
        self._supervisor._on_cast_status(status)


class CastSupervisor:
    """Background supervisor keeping desktop.local cast without interrupting media."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._cast: pychromecast.Chromecast | None = None
        self._browser: Any = None
        self._dashcast: DashCastController | None = None

        self._connected = False
        self._paused = False
        self._sleeping = False
        self._peer_ip: str | None = None
        self._app_id: str | None = None
        self._app_display_name: str | None = None
        self._is_idle_screen = True
        self._idle_since: float | None = None
        self._last_heartbeat_at: float | None = None
        self._last_cast_at: float | None = None
        self._last_error: str | None = None

    @staticmethod
    def discover_devices(
        timeout: int = 6, known_hosts: list[str] | None = None
    ) -> list[dict[str, Any]]:
        casts, browser = pychromecast.get_chromecasts(
            timeout=timeout,
            known_hosts=known_hosts or None,
        )
        try:
            devices: list[dict[str, Any]] = []
            for cast in casts:
                info = cast.cast_info
                devices.append(
                    {
                        "friendly_name": info.friendly_name,
                        "model_name": info.model_name,
                        "host": info.host,
                        "port": info.port,
                        "cast_type": info.cast_type,
                    }
                )
            return devices
        finally:
            pychromecast.discovery.stop_discovery(browser)

    @staticmethod
    def cast_url_once(
        device_name: str,
        url: str,
        timeout: int = 8,
        known_hosts: list[str] | None = None,
    ) -> int:
        casts, browser = pychromecast.get_listed_chromecasts(
            friendly_names=[device_name],
            discovery_timeout=timeout,
            known_hosts=known_hosts or None,
        )
        try:
            if not casts:
                logger.error("Device '%s' not found.", device_name)
                return 1
            cast = casts[0]
            cast.wait(timeout=10)
            dash = DashCastController()
            cast.register_handler(dash)
            dash.load_url(url, force=True)
            time.sleep(1.5)
            cast.disconnect(timeout=5)
            return 0
        finally:
            pychromecast.discovery.stop_discovery(browser)

    @property
    def peer_ip(self) -> str | None:
        with self._lock:
            return self._peer_ip

    def get_shell_url(self) -> str:
        host_ip = self.config.server.public_host or get_local_ip_for_peer(self.peer_ip)
        return f"http://{host_ip}:{self.config.server.port}/"

    def record_heartbeat(self) -> None:
        with self._lock:
            self._last_heartbeat_at = time.monotonic()

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused

    @property
    def is_sleeping(self) -> bool:
        with self._lock:
            return self._sleeping

    def set_sleeping(self, sleeping: bool) -> None:
        with self._lock:
            self._sleeping = sleeping

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="nestcast-supervisor",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._cleanup_cast()

    def _cleanup_cast(self) -> None:
        with self._lock:
            cast = self._cast
            browser = self._browser
            self._cast = None
            self._browser = None
            self._dashcast = None
            self._connected = False
        if cast is not None:
            try:
                cast.disconnect(timeout=3)
            except Exception:
                pass
        if browser is not None:
            try:
                pychromecast.discovery.stop_discovery(browser)
            except Exception:
                pass

    def _connect(self) -> bool:
        self._cleanup_cast()
        name = self.config.nest_hub.device_name
        try:
            casts, browser = pychromecast.get_listed_chromecasts(
                friendly_names=[name],
                discovery_timeout=6,
                known_hosts=self.config.nest_hub.known_hosts or None,
            )
        except Exception as exc:
            with self._lock:
                self._last_error = f"Discovery error: {exc}"
            return False

        if not casts:
            try:
                pychromecast.discovery.stop_discovery(browser)
            except Exception:
                pass
            with self._lock:
                self._last_error = f"Device '{name}' not found on LAN"
            return False

        cast = casts[0]
        try:
            cast.wait(timeout=10)
            dash = DashCastController()
            cast.register_handler(dash)
            cast.register_status_listener(_SupervisorStatusListener(self))
        except Exception as exc:
            try:
                cast.disconnect(timeout=2)
            except Exception:
                pass
            try:
                pychromecast.discovery.stop_discovery(browser)
            except Exception:
                pass
            with self._lock:
                self._last_error = f"Connection error: {exc}"
            return False

        with self._lock:
            self._cast = cast
            self._browser = browser
            self._dashcast = dash
            self._connected = True
            self._peer_ip = cast.cast_info.host
            self._last_error = None
            if cast.status is not None:
                self._update_status_locked(cast.status, self._is_hub_idle(cast.status))
        return True

    @staticmethod
    def _is_hub_idle(status: CastStatus | None) -> bool:
        return status is None or status.app_id in (None, "", APP_BACKDROP)

    def _on_cast_status(self, status: CastStatus) -> None:
        with self._lock:
            self._update_status_locked(status, self._is_hub_idle(status))

    def _update_status_locked(self, status: CastStatus, is_idle: bool) -> None:
        prev_app = self._app_id
        self._app_id = status.app_id
        self._app_display_name = status.display_name
        self._is_idle_screen = is_idle
        if prev_app != status.app_id:
            logger.info(
                "Nest Hub status: app_id=%s display_name=%s idle=%s",
                status.app_id,
                status.display_name,
                is_idle,
            )
        if is_idle:
            if self._idle_since is None:
                self._idle_since = time.monotonic()
        else:
            self._idle_since = None

    def cast_now(self) -> bool:
        with self._lock:
            cast = self._cast
            dash = self._dashcast
            current_app = self._app_id
        if cast is None or dash is None:
            if not self._connect():
                return False
            with self._lock:
                cast = self._cast
                dash = self._dashcast
                current_app = self._app_id
                if cast is None or dash is None:
                    return False

        shell_url = self.get_shell_url()
        try:
            if current_app == APP_DASHCAST:
                cast.quit_app(timeout=5)
                time.sleep(1.5)
            dash.load_url(shell_url, force=True)
            with self._lock:
                self._last_cast_at = time.monotonic()
                self._last_error = None
            logger.info("Cast %s to '%s'", shell_url, self.config.nest_hub.device_name)
            return True
        except Exception as exc:
            with self._lock:
                self._last_error = f"Cast failed: {exc}"
            self._cleanup_cast()
            return False

    def stop_cast(self) -> bool:
        with self._lock:
            cast = self._cast
        if cast is None:
            return False
        try:
            cast.quit_app(timeout=5)
            return True
        except Exception as exc:
            with self._lock:
                self._last_error = f"Stop cast failed: {exc}"
            return False

    def _tick(self) -> None:
        with self._lock:
            cast = self._cast
        if cast is None:
            if not self._connect():
                return

        now = time.monotonic()
        qh = self.config.nest_hub.quiet_hours
        in_quiet = qh.enabled and is_in_quiet_hours(datetime.now(), qh.start, qh.end)

        with self._lock:
            if self._cast is not None and self._cast.status is not None:
                self._update_status_locked(
                    self._cast.status, self._is_hub_idle(self._cast.status)
                )

            hb_age = (now - self._last_heartbeat_at) if self._last_heartbeat_at else None
            cast_age = (now - self._last_cast_at) if self._last_cast_at else None
            action = evaluate_cast_action(
                enabled=self.config.nest_hub.enabled,
                paused=self._paused,
                in_quiet_hours=in_quiet,
                is_idle_screen=self._is_idle_screen,
                app_id=self._app_id,
                app_display_name=self._app_display_name,
                seconds_since_heartbeat=hb_age,
                heartbeat_timeout_seconds=self.config.nest_hub.heartbeat_timeout_seconds,
                seconds_since_last_cast=cast_age,
                idle_since=self._idle_since,
                resume_delay_seconds=self.config.nest_hub.resume_delay_seconds,
                now=now,
            )

        if action == CastAction.CAST:
            self.cast_now()

    def _run_loop(self) -> None:
        poll = max(3, self.config.nest_hub.poll_interval_seconds)
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as exc:
                logger.exception("Supervisor tick error: %s", exc)
            self._stop_event.wait(poll)

    def get_status(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            hb_age = (
                round(now - self._last_heartbeat_at, 1)
                if self._last_heartbeat_at is not None
                else None
            )
            peer_ip = self._peer_ip
            status = {
                "device_name": self.config.nest_hub.device_name,
                "enabled": self.config.nest_hub.enabled,
                "connected": self._connected,
                "paused": self._paused,
                "sleeping": self._sleeping,
                "peer_ip": peer_ip,
                "app_id": self._app_id,
                "app_display_name": self._app_display_name,
                "is_idle_screen": self._is_idle_screen,
                "heartbeat_age_seconds": hb_age,
                "last_error": self._last_error,
            }
        host_ip = self.config.server.public_host or get_local_ip_for_peer(peer_ip)
        status["shell_url"] = f"http://{host_ip}:{self.config.server.port}/"
        return status
