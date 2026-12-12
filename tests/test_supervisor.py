from __future__ import annotations

from datetime import datetime

from pychromecast.config import APP_BACKDROP, APP_DASHCAST

from nestcast.config import AppConfig
from nestcast.supervisor import CastAction, CastSupervisor, evaluate_cast_action, is_in_quiet_hours


def test_quiet_hours_same_day_and_overnight() -> None:
    assert is_in_quiet_hours(datetime(2026, 12, 10, 23, 30), "23:00", "06:30") is True
    assert is_in_quiet_hours(datetime(2026, 12, 11, 5, 15), "23:00", "06:30") is True
    assert is_in_quiet_hours(datetime(2026, 12, 11, 12, 0), "23:00", "06:30") is False
    assert is_in_quiet_hours(datetime(2026, 12, 11, 14, 0), "13:00", "15:00") is True
    assert is_in_quiet_hours(datetime(2026, 12, 11, 16, 0), "13:00", "15:00") is False


def test_evaluate_cast_action_disabled_paused_or_quiet() -> None:
    common = dict(
        is_idle_screen=True,
        app_id=APP_BACKDROP,
        app_display_name="Backdrop",
        seconds_since_heartbeat=None,
        heartbeat_timeout_seconds=180,
        idle_since=0.0,
        resume_delay_seconds=5,
        now=100.0,
    )
    assert evaluate_cast_action(enabled=False, paused=False, in_quiet_hours=False, **common) == CastAction.NOOP
    assert evaluate_cast_action(enabled=True, paused=True, in_quiet_hours=False, **common) == CastAction.NOOP
    assert evaluate_cast_action(enabled=True, paused=False, in_quiet_hours=True, **common) == CastAction.NOOP


def test_evaluate_cast_action_idle_grace_then_cast() -> None:
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=True,
            app_id=APP_BACKDROP,
            app_display_name="Backdrop",
            seconds_since_heartbeat=None,
            heartbeat_timeout_seconds=180,
            idle_since=None,
            resume_delay_seconds=5,
            now=100.0,
        )
        == CastAction.WAIT_GRACE
    )
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=True,
            app_id=APP_BACKDROP,
            app_display_name="Backdrop",
            seconds_since_heartbeat=None,
            heartbeat_timeout_seconds=180,
            idle_since=97.0,
            resume_delay_seconds=5,
            now=100.0,
        )
        == CastAction.WAIT_GRACE
    )
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=True,
            app_id=APP_BACKDROP,
            app_display_name="Backdrop",
            seconds_since_heartbeat=None,
            heartbeat_timeout_seconds=180,
            idle_since=90.0,
            resume_delay_seconds=5,
            now=100.0,
        )
        == CastAction.CAST
    )


def test_evaluate_cast_action_yields_to_spotify_and_youtube() -> None:
    # Even if pychromecast reports is_idle_screen=True (e.g. Nest Hub Max is_active_input=False),
    # active non-Backdrop apps must never be interrupted.
    for app_id, name in [("CAD366A1", "Spotify"), ("233637DE", "YouTube")]:
        assert (
            evaluate_cast_action(
                enabled=True,
                paused=False,
                in_quiet_hours=False,
                is_idle_screen=True,
                app_id=app_id,
                app_display_name=name,
                seconds_since_heartbeat=None,
                heartbeat_timeout_seconds=180,
                idle_since=None,
                resume_delay_seconds=60,
                now=100.0,
            )
            == CastAction.NOOP
        )


def test_evaluate_cast_action_waits_full_60s_resume_delay() -> None:
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=True,
            app_id=APP_BACKDROP,
            app_display_name="Backdrop",
            seconds_since_heartbeat=None,
            heartbeat_timeout_seconds=180,
            idle_since=41.0,
            resume_delay_seconds=60,
            now=100.0,
        )
        == CastAction.WAIT_GRACE
    )
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=True,
            app_id=APP_BACKDROP,
            app_display_name="Backdrop",
            seconds_since_heartbeat=None,
            heartbeat_timeout_seconds=180,
            idle_since=40.0,
            resume_delay_seconds=60,
            now=100.0,
        )
        == CastAction.CAST
    )


def test_evaluate_cast_action_dashcast_heartbeat_fresh_vs_stale() -> None:
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=False,
            app_id=APP_DASHCAST,
            app_display_name="DashCast",
            seconds_since_heartbeat=25.0,
            heartbeat_timeout_seconds=180,
            seconds_since_last_cast=60.0,
            idle_since=None,
            resume_delay_seconds=5,
            now=100.0,
        )
        == CastAction.NOOP
    )
    assert (
        evaluate_cast_action(
            enabled=True,
            paused=False,
            in_quiet_hours=False,
            is_idle_screen=False,
            app_id=APP_DASHCAST,
            app_display_name="DashCast",
            seconds_since_heartbeat=240.0,
            heartbeat_timeout_seconds=180,
            seconds_since_last_cast=300.0,
            idle_since=None,
            resume_delay_seconds=5,
            now=400.0,
        )
        == CastAction.CAST
    )


def test_cast_supervisor_get_status_does_not_deadlock() -> None:
    sup = CastSupervisor(AppConfig())
    sup.record_heartbeat()
    status = sup.get_status()
    assert status["device_name"] == "Kitchen Display"
    assert status["shell_url"].startswith("http://")
    assert status["heartbeat_age_seconds"] is not None
